import { Profiler, createRef, useState, type ReactElement } from 'react';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { act, fireEvent, render, screen } from '@testing-library/react';
import { LivePlot, type LivePlotHandle } from '../../src/plot/LivePlot.tsx';
import { AppShell } from '../../src/shell/AppShell.tsx';
import { StopButton } from '../../src/shell/StopButton.tsx';
import { ConfirmDialog } from '../../src/components/ConfirmDialog.tsx';
import { HoldButton } from '../../src/components/HoldButton.tsx';
import { BitGrid, Meter, NumericReadout, StatusPill } from '../../src/components/display.tsx';
import { ArmViewer3D } from '../../src/arm/ArmViewer3D.tsx';
import { niceAxis, decimalsForStep } from '../../src/plot/ticks.ts';
import { formatFixed } from '../../src/lib/format.ts';
import { resolveMeshUrl } from '../../src/arm/robotAssets.ts';
import type { HoldStopReason } from '../../src/hold/holdToRun.ts';

const SIX = ['J1', 'J2', 'J3', 'J4', 'J5', 'J6'].map((id) => ({ id, label: id }));

describe('LivePlot', () => {
  it('takes samples through its handle without re-rendering React', () => {
    const ref = createRef<LivePlotHandle>();
    let renders = 0;
    render(
      <Profiler id="plot" onRender={() => (renders += 1)}>
        <LivePlot ref={ref} title="Angles" series={SIX} unit="deg" windowS={60} maxRateHz={125} />
      </Profiler>,
    );
    const before = renders;
    const t = new Float64Array(125);
    const v = SIX.map(() => new Float64Array(125));
    act(() => {
      for (let s = 0; s < 80; s++) {
        for (let i = 0; i < 125; i++) t[i] = s + i / 125;
        ref.current?.appendBatch(t, v);
      }
    });
    expect(renders).toBe(before);
    const stats = ref.current?.stats();
    // 80 s at 125 Hz exceeds the 60 s window: buffers stay at capacity.
    expect(stats?.samples).toEqual(SIX.map(() => stats?.capacity));
    expect(stats?.capacity).toBeGreaterThanOrEqual(60 * 125);
  });

  it('has a legend with toggles for two or more series, none for one', () => {
    const { unmount } = render(<LivePlot title="Angles" series={SIX} unit="deg" />);
    const j3 = screen.getByRole('button', { name: 'J3' });
    expect(j3.getAttribute('aria-pressed')).toBe('true');
    fireEvent.click(j3);
    expect(j3.getAttribute('aria-pressed')).toBe('false');
    unmount();
    render(<LivePlot title="Speed" series={[{ id: 's', label: 'Speed' }]} unit="%" />);
    expect(screen.queryByRole('list', { name: /series/ })).toBeNull();
  });

  it('offers a table view of the visible window', () => {
    const ref = createRef<LivePlotHandle>();
    render(<LivePlot ref={ref} title="Two" series={SIX.slice(0, 2)} unit="deg" decimals={1} />);
    act(() => {
      ref.current?.appendBatch(
        [100, 100.5, 101],
        [
          [1, 2, 3],
          [4, 5, 6],
        ],
      );
      ref.current?.append(0, 30, 99); // older than the newest: dropped, never reordered
    });
    fireEvent.click(screen.getByRole('button', { name: 'Table view' }));
    const rows = screen.getAllByRole('row');
    expect(rows).toHaveLength(4); // header + 3
    expect(rows[3]?.textContent).toContain('3.0');
    expect(rows[3]?.textContent).toContain('6.0');
    expect(ref.current?.stats().dropped).toEqual([1, 0]);
  });

  it('refuses more series than the validated palette has', () => {
    vi.spyOn(console, 'error').mockImplementation(() => undefined);
    const seven = [...SIX, { id: 'x', label: 'X' }];
    expect(() => render(<LivePlot title="x" series={seven} unit="" />)).toThrow(RangeError);
  });
});

describe('AppShell, Stop and ConfirmDialog', () => {
  function Page(): ReactElement {
    const [open, setOpen] = useState(false);
    const [stops, setStops] = useState(0);
    const [reasons, setReasons] = useState<HoldStopReason[]>([]);
    return (
      <AppShell
        title="T"
        stop={<StopButton onStop={() => setStops((n) => n + 1)} />}
        controls={<button onClick={() => setOpen(true)}>open</button>}
      >
        <HoldButton
          onStart={() => undefined}
          onHeartbeat={() => undefined}
          onStop={(r) => setReasons((x) => [...x, r])}
        >
          hold
        </HoldButton>
        <output data-testid="stops">{stops}</output>
        <output data-testid="reasons">{reasons.join(',')}</output>
        <ConfirmDialog
          open={open}
          title="Enable?"
          confirmLabel="Enable"
          onConfirm={() => setOpen(false)}
          onCancel={() => setOpen(false)}
        >
          body
        </ConfirmDialog>
      </AppShell>
    );
  }

  beforeEach(() => {
    vi.useFakeTimers({ toFake: ['setTimeout', 'clearTimeout'] });
  });
  afterEach(() => {
    vi.useRealTimers();
  });

  it('a dialog stops a running hold, makes the page inert and leaves Stop working', () => {
    render(<Page />);
    const hold = screen.getByRole('button', { name: /hold/ });
    fireEvent.pointerDown(hold, {
      pointerId: 1,
      isPrimary: true,
      button: 0,
      buttons: 1,
      pointerType: 'mouse',
    });
    expect(hold.dataset.running).toBe('true');
    fireEvent.click(screen.getByRole('button', { name: 'open' }));
    expect(screen.getByTestId('reasons').textContent).toBe('aborted');
    expect(screen.getByRole('alertdialog')).toBeTruthy();
    expect(document.querySelector('main')?.hasAttribute('inert')).toBe(true);
    expect(document.querySelector('header')?.hasAttribute('inert')).toBe(true);
    const stop = screen.getByRole('button', { name: /^Stop/ });
    expect(stop.closest('[inert]')).toBeNull();
    fireEvent.pointerDown(stop, { button: 0 });
    fireEvent.click(stop, { detail: 1 });
    expect(screen.getByTestId('stops').textContent).toBe('1'); // once per press, not twice
    expect(document.activeElement?.textContent).toBe('Cancel');
    fireEvent.keyDown(window, { key: 'Escape' });
    expect(screen.queryByRole('alertdialog')).toBeNull();
    expect(document.querySelector('main')?.hasAttribute('inert')).toBe(false);
  });

  it('Stop fires from a keyboard click and ignores a secondary button', () => {
    const onStop = vi.fn();
    render(<StopButton onStop={onStop} />);
    const stop = screen.getByRole('button');
    fireEvent.pointerDown(stop, { button: 2 });
    expect(onStop).not.toHaveBeenCalled();
    fireEvent.click(stop, { detail: 0 });
    expect(onStop).toHaveBeenCalledTimes(1);
  });
});

describe('display components', () => {
  it('a status always carries an icon and a word', () => {
    const { container } = render(<StatusPill status="critical" label="Alarm" />);
    expect(container.querySelector('svg')).not.toBeNull();
    expect(container.textContent).toBe('Alarm');
  });

  it('a stale readout says so in words', () => {
    render(<NumericReadout label="X" value={-0.004} unit="mm" decimals={2} stale />);
    const g = screen.getByRole('group');
    expect(g.textContent).toContain('0.00');
    expect(g.textContent).not.toContain('−0.00');
    expect(g.textContent).toContain('stale');
    expect(g.getAttribute('aria-label')).toContain('stale');
  });

  it('a meter beyond its soft limit warns with icon and word', () => {
    render(
      <Meter label="J2" value={132} min={-135} max={135} softMin={-130} softMax={130} unit="°" />,
    );
    const m = screen.getByRole('meter');
    expect(m.dataset.status).toBe('warning');
    expect(m.textContent).toContain('Near limit');
    expect(m.querySelector('svg')).not.toBeNull();
  });

  it('a bit grid shows 64 labelled lamps from a 64-bit word', () => {
    render(<BitGrid title="DI" prefix="DI" bits={(1n << 63n) | 1n} />);
    const items = screen.getAllByRole('listitem');
    expect(items).toHaveLength(64);
    expect(items[0]?.getAttribute('aria-label')).toBe('DI1: on');
    expect(items[1]?.getAttribute('aria-label')).toBe('DI2: off');
    expect(items[63]?.getAttribute('aria-label')).toBe('DI64: on');
  });

  it('the 3D view explains itself when WebGL is unavailable', () => {
    render(<ArmViewer3D />); // jsdom has no WebGL
    expect(screen.getByRole('alert').textContent).toContain('3D view unavailable');
  });
});

describe('helpers', () => {
  it('nice axes start and end on ticks', () => {
    expect(niceAxis(-3.2, 97.1, 6).ticks).toEqual([-20, 0, 20, 40, 60, 80, 100]);
    expect(niceAxis(-3.2, 97.1, 5).ticks).toEqual([-50, 0, 50, 100]);
    expect(niceAxis(5, 5).ticks.length).toBeGreaterThan(1);
    expect(decimalsForStep(0.25)).toBe(1);
    expect(decimalsForStep(0.05)).toBe(2);
    expect(decimalsForStep(20)).toBe(0);
  });

  it('formats signed fixed decimals with a true minus', () => {
    expect(formatFixed(-12.345, 2)).toBe('−12.35');
    expect(formatFixed(3, 1)).toBe('3.0');
    expect(formatFixed(Number.NaN, 1)).toBe('—');
  });

  it('maps every package URI in the URDF to a bundled mesh, and nothing else', () => {
    for (const n of ['base_link', 'Link1', 'Link2', 'Link3', 'Link4', 'Link5', 'Link6']) {
      expect(resolveMeshUrl(`package://dobot_description/meshes/cr3/${n}.STL`)).toMatch(/\.STL/);
    }
    expect(() => resolveMeshUrl('package://other/meshes/cr3/Link1.STL')).toThrow();
    expect(() => resolveMeshUrl('package://dobot_description/meshes/cr3/../../x.STL')).toThrow();
    expect(() => resolveMeshUrl('package://dobot_description/meshes/cr3/Link9.STL')).toThrow();
  });
});
