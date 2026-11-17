import { act, fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import type { ReactElement } from 'react';
import { afterEach, describe, expect, it, vi } from 'vitest';
import type { RecordingInfo } from '../../../src/api/types.ts';
import { App } from '../../../src/app/App.tsx';
import { ApiProvider, LiveStoreProvider } from '../../../src/live/hooks.ts';
import { FakeLiveStore } from '../live/fakeStore.ts';
import { bootstrap, fakeApi, noticeEvent, robotDescriptor, robotState } from '../live/fixtures.ts';

type Handlers = Record<string, () => unknown>;

function mount(
  store: FakeLiveStore,
  handlers: Handlers = {},
): { api: ReturnType<typeof fakeApi>; ui: ReturnType<typeof render> } {
  const api = fakeApi({
    '/robots/cr3/recordings': () => ({ active: null, items: [] }),
    '/selftest': () => ({
      running: false,
      test_id: null,
      elapsed_s: null,
      duration_s: null,
      latest: null,
    }),
    ...handlers,
  });
  const tree: ReactElement = (
    <ApiProvider api={api}>
      <LiveStoreProvider store={store}>
        <App />
      </LiveStoreProvider>
    </ApiProvider>
  );
  return { api, ui: render(tree) };
}

const byId = (id: string): HTMLElement => screen.getByTestId(id);

afterEach(() => {
  vi.useRealTimers();
});

describe('shell, boot and refusal', () => {
  it('shows the boot screen until live', () => {
    const store = new FakeLiveStore(null);
    store.connection = { ...store.connection, phase: 'booting' };
    mount(store);
    expect(byId('app').dataset.phase).toBe('booting');
    expect(byId('boot').textContent).toContain('Connecting to the dashboard server.');
  });

  it.each([
    ['server_unreachable', false],
    ['server_restarted', true],
    ['build_mismatch', true],
    ['schema_mismatch', true],
  ] as const)('shows the refusal page for %s', (kind, reload) => {
    const store = new FakeLiveStore(null);
    store.connection = { ...store.connection, phase: 'refused', refusal: { kind } };
    mount(store);
    expect(byId('refusal').dataset.kind).toBe(kind);
    expect(screen.queryByTestId('refusal-reload') !== null).toBe(reload);
    expect(screen.queryByTestId('topbar-state')).toBeNull();
  });

  it('shows the connection banner while reconnecting', () => {
    const store = new FakeLiveStore();
    store.pushState(robotState());
    store.connection = { ...store.connection, phase: 'reconnecting', telemetry: 'closed' };
    mount(store);
    expect(byId('banner-connection').textContent).toContain('Reconnecting');
    expect(byId('topbar-server').dataset.state).toBe('closed');
  });

  it('shows the top bar, the Stop region without a button, and no controls for Phase 2', () => {
    const store = new FakeLiveStore();
    store.pushState(robotState());
    mount(store);
    expect(byId('topbar-state').dataset.state).toBe('disabled');
    expect(byId('topbar-mode').textContent).toContain('5 ENABLED');
    expect(byId('topbar-speed-ratio').textContent).toContain('25%');
    expect(byId('topbar-control').textContent).toContain('Monitoring only');
    expect(byId('topbar-sim')).toBeTruthy();
    expect(byId('theme-toggle')).toBeTruthy();
    const stop = byId('stop-region');
    expect(stop.textContent).toContain('physical E-stop');
    expect(stop.querySelector('button')).toBeNull();
    expect(screen.queryByText(/enable robot|power on/i)).toBeNull();
  });

  it('shows the robot banner for a disconnected robot', () => {
    const store = new FakeLiveStore();
    store.pushState(robotState('cr3', 6, { state: 'not_in_tcp_mode', message: 'Use DobotStudio' }));
    mount(store);
    expect(byId('banner-robot').textContent).toContain('Use DobotStudio');
    expect(byId('topbar-state').dataset.state).toBe('not_in_tcp_mode');
  });

  it('lays itself out from the bootstrap: two robots, four joints, no 3D model', () => {
    const robots = [
      robotDescriptor('a', 4, { ui_model: null, simulated: false }),
      robotDescriptor('b', 4, { ui_model: null, simulated: false }),
    ];
    const store = new FakeLiveStore(bootstrap(robots));
    store.pushState(robotState('a', 4));
    mount(store);
    expect(byId('robot-select')).toBeTruthy();
    for (const n of [1, 2, 3, 4]) expect(byId(`joint-${String(n)}-angle`)).toBeTruthy();
    expect(screen.queryByTestId('joint-5-angle')).toBeNull();
    expect(screen.queryByTestId('panel-viewer')).toBeNull();
    expect(screen.queryByTestId('panel-simulator')).toBeNull();
    expect(screen.queryByTestId('topbar-sim')).toBeNull();
    expect(byId('panel-plots')).toBeTruthy();
  });

  it('has no robot selector for one robot', () => {
    const store = new FakeLiveStore();
    store.pushState(robotState());
    mount(store);
    expect(screen.queryByTestId('robot-select')).toBeNull();
    expect(byId('panel-simulator').textContent).toContain('simulated robot only');
  });
});

describe('status panel', () => {
  it('shows every value with its data attributes', () => {
    const store = new FakeLiveStore();
    store.pushState(
      robotState('cr3', 6, {
        alarms: {
          items: [
            {
              source: 'servo',
              joint: 3,
              id: 10,
              known: true,
              level: 2,
              description: 'Overload',
              cause: 'c',
              solution: 's',
              limit_joint: null,
              limit_side: null,
            },
            {
              source: 'controller',
              joint: null,
              id: 66,
              known: true,
              level: 2,
              description: 'Limit',
              cause: 'c',
              solution: 's',
              limit_joint: 2,
              limit_side: 'positive',
            },
          ],
          age_ms: 1,
          flag_mismatch: false,
        },
      }),
    );
    mount(store);
    expect(byId('joint-2-angle').dataset.value).toBe('20');
    expect(byId('joint-2-angle').dataset.stale).toBe('false');
    expect(byId('joint-2-angle').textContent).toContain('20.00');
    expect(byId('joint-1-temperature').textContent).toContain('30.0');
    expect(byId('joint-1-travel').textContent).toBeTruthy();
    expect(screen.getAllByText('limits not set').length).toBe(6);
    expect(byId('tcp-x').dataset.value).toBe('100');
    expect(byId('tcp-rz').dataset.value).toBe('30');
    expect(byId('frames').textContent).toBe('user 0, tool 0');
    expect(byId('flag-enabled').dataset.on).toBe('true');
    expect(byId('flag-error').dataset.on).toBe('false');
    expect(byId('di-grid').dataset.mask).toBe('0000000000000005');
    expect(byId('do-grid').dataset.mask).toBe('0000000000000000');
    expect(byId('alarm-list').dataset.count).toBe('2');
    expect(byId('alarm-servo-10').textContent).toContain('J3');
    expect(byId('alarm-controller-66').textContent).toContain('J2, positive side');
    expect(byId('link-dashboard').dataset.state).toBe('up');
    expect(byId('link-feedback').dataset.state).toBe('up');
    expect(byId('health').dataset.backlogEvents).toBe('0');
  });

  it('draws feedback values stale but keeps their numbers, and leaves server data alone', () => {
    const store = new FakeLiveStore();
    store.pushState(robotState());
    store.setStale('cr3', true);
    mount(store);
    expect(byId('joint-1-angle').dataset.stale).toBe('true');
    expect(byId('joint-1-angle').dataset.value).toBe('10');
    expect(byId('topbar-mode').dataset.stale).toBe('true');
  });

  it('shows "No alarms." and refreshes alarms with one POST', () => {
    const store = new FakeLiveStore();
    store.pushState(robotState());
    const { api } = mount(store, { 'POST /robots/cr3/alarms/refresh': () => ({ accepted: true }) });
    expect(byId('alarm-list').textContent).toContain('No alarms.');
    fireEvent.click(byId('alarm-refresh'));
    expect(api.sends).toEqual(['POST /robots/cr3/alarms/refresh']);
  });

  it('re-renders on a new state after the throttle period', () => {
    vi.useFakeTimers();
    const store = new FakeLiveStore();
    store.pushState(robotState());
    mount(store);
    act(() => {
      store.pushState(
        robotState('cr3', 6, {
          feedback: robotState().feedback && {
            ...(robotState().feedback as NonNullable<ReturnType<typeof robotState>['feedback']>),
            tcp_pose: [1, 2, 3, 4, 5, 6],
          },
        }),
      );
      vi.advanceTimersByTime(300);
    });
    expect(byId('tcp-x').dataset.value).toBe('1');
  });
});

describe('viewer and plots panels', () => {
  it('shows the viewer with a stale badge and a model check status', () => {
    const store = new FakeLiveStore();
    store.pushState(robotState());
    store.setStale('cr3', true);
    mount(store);
    expect(byId('panel-viewer')).toBeTruthy();
    expect(byId('viewer-stale')).toBeTruthy();
    expect(byId('viewer-model-check').dataset.status).toBe('not_comparable');
  });

  it('reports visibility and wants plots while on screen', () => {
    const store = new FakeLiveStore();
    store.pushState(robotState());
    mount(store);
    expect(store.plotsWanted.get('plots:cr3')).toBe(true);
    expect(store.visibility).toEqual({ plotsVisible: true, viewerVisible: true });
  });

  it('counts samples and gaps from plot batches', async () => {
    const { plotMessage } = await import('../live/fixtures.ts');
    const store = new FakeLiveStore();
    store.pushState(robotState());
    mount(store);
    const plot = byId('plot-angle');
    expect(plot.dataset.samples).toBe('0');
    act(() => {
      store.pushPlot(plotMessage('cr3', 1, 12));
      store.pushPlot(plotMessage('cr3', 13, 12));
    });
    expect(plot.dataset.samples).toBe('24');
    expect(plot.dataset.gaps).toBe('0');
    act(() => {
      store.pushPlot(plotMessage('cr3', 100, 12)); // a break in first_packet_seq
      store.pushPlot(plotMessage('cr3', 112, 12, { gap_before: true }));
    });
    expect(plot.dataset.gaps).toBe('2');
    act(() => {
      store.setStale('cr3', true);
      store.pushPlot(plotMessage('cr3', 124, 12)); // dropped while stale
      store.setStale('cr3', false);
      store.pushPlot(plotMessage('cr3', 136, 12)); // return from stale
    });
    expect(plot.dataset.samples).toBe('60');
    expect(plot.dataset.gaps).toBe('3');
    expect(byId('plot-temperature').dataset.gaps).toBe('3');
  });
});

describe('record, log, diagnostics and self-test panels', () => {
  const info = (extra: Partial<RecordingInfo> = {}): RecordingInfo => ({
    name: 'rec1.csv',
    path: '/data/rec1.csv',
    robot_id: 'cr3',
    label: null,
    status: 'complete',
    stop_reason: 'operator',
    started_utc: '2026-01-01T00:00:00Z',
    stopped_utc: '2026-01-01T00:00:06Z',
    duration_s: 6,
    rows: 750,
    dropped_rows: 0,
    size_bytes: 2048,
    ...extra,
  });

  it('starts a recording exactly once and validates the label', async () => {
    const store = new FakeLiveStore();
    store.pushState(robotState());
    const { api } = mount(store, {
      'POST /robots/cr3/recordings': () => info({ status: 'recording' }),
    });
    expect(byId('record-status').dataset.status).toBe('idle');
    expect(byId('record-stop')).toHaveProperty('disabled', true);
    fireEvent.change(byId('record-label'), { target: { value: 'bad label!' } });
    expect(byId('record-start')).toHaveProperty('disabled', true);
    fireEvent.change(byId('record-label'), { target: { value: 'run_1' } });
    fireEvent.click(byId('record-start'));
    await waitFor(() => {
      expect(api.sends).toEqual(['POST /robots/cr3/recordings']);
    });
  });

  it('shows an active recording with its counters and critical dropped rows', () => {
    const store = new FakeLiveStore();
    store.pushState(
      robotState('cr3', 6, {
        recording: info({ status: 'recording', rows: 120, dropped_rows: 3, duration_s: 1 }),
      }),
    );
    mount(store);
    expect(byId('record-status').dataset.status).toBe('recording');
    expect(byId('record-rows').textContent).toBe('120');
    expect(byId('record-path').textContent).toBe('/data/rec1.csv');
    expect(byId('record-dropped').textContent).toContain('3');
    expect(byId('record-start')).toHaveProperty('disabled', true);
    expect(byId('record-stop')).toHaveProperty('disabled', false);
  });

  it('lists recordings and deletes one after confirmation', async () => {
    const store = new FakeLiveStore();
    store.pushState(robotState());
    const { api } = mount(store, {
      '/robots/cr3/recordings': () => ({ active: null, items: [info()] }),
      'DELETE /robots/cr3/recordings/rec1.csv': () => undefined,
    });
    const item = await screen.findByTestId('record-item');
    expect(item.dataset.name).toBe('rec1.csv');
    fireEvent.click(byId('record-delete'));
    expect(api.sends).toEqual([]);
    fireEvent.click(within(byId('confirm-dialog')).getByRole('button', { name: 'Delete' }));
    await waitFor(() => {
      expect(api.sends).toEqual(['DELETE /robots/cr3/recordings/rec1.csv']);
    });
  });

  it('shows log entries with attributes and filters them', () => {
    const store = new FakeLiveStore();
    store.pushState(robotState());
    store.events = [
      noticeEvent(1),
      noticeEvent(2, { level: 'warning' }),
      noticeEvent(3, { kind: 'exchange', level: 'info' } as never),
    ];
    mount(store);
    const entries = screen.getAllByTestId('log-entry');
    expect(entries.map((e) => e.dataset.seq)).toEqual(['1', '2', '3']);
    expect(entries[2]?.dataset.kind).toBe('exchange');
    expect(entries[1]?.dataset.level).toBe('warning');
    fireEvent.click(screen.getByLabelText('Warnings and errors'));
    expect(screen.getAllByTestId('log-entry').map((e) => e.dataset.seq)).toEqual(['2']);
    fireEvent.click(screen.getByLabelText('All'));
    fireEvent.click(screen.getByRole('switch', { name: /hide exchanges/i }));
    expect(screen.getAllByTestId('log-entry').map((e) => e.dataset.seq)).toEqual(['1', '2']);
  });

  it('saves diagnostics and shows the path', async () => {
    const store = new FakeLiveStore();
    store.pushState(robotState());
    const { api } = mount(store, {
      'POST /diagnostics': () => ({
        name: 'd.zip',
        path: '/data/d.zip',
        size_bytes: 1,
        created_utc: 'x',
      }),
    });
    fireEvent.change(byId('diagnostics-note'), { target: { value: 'hello' } });
    fireEvent.click(byId('diagnostics-save'));
    await waitFor(() => {
      expect(byId('diagnostics-path').textContent).toBe('/data/d.zip');
    });
    expect(api.sends).toEqual(['POST /diagnostics']);
    expect(document.body.textContent).toContain('Upload this file by hand.');
  });

  it('runs the self-test and shows a result', async () => {
    const store = new FakeLiveStore();
    store.pushState(robotState());
    const { api } = mount(store, {
      'POST /selftest': () => ({
        running: true,
        test_id: 't',
        elapsed_s: 0,
        duration_s: 60,
        latest: null,
      }),
      '/selftest': () => ({
        running: false,
        test_id: 't',
        elapsed_s: null,
        duration_s: null,
        latest: {
          test_id: 't',
          started_utc: 'x',
          duration_s: 60,
          verdict: 'pass',
          checks: [{ name: 'ping', value: 1, limit: 2, unit: 'ms', passed: true, robot_id: null }],
          conditions: [{ name: 'visible', met: false, detail: 'tab hidden' }],
          path: '/data/t.json',
        },
      }),
    });
    const result = await screen.findByTestId('selftest-result');
    expect(result.dataset.verdict).toBe('pass');
    expect(result.textContent).toContain('tab hidden');
    fireEvent.click(byId('selftest-run'));
    await waitFor(() => {
      expect(api.sends).toEqual(['POST /selftest']);
    });
    expect(byId('selftest-progress').textContent).toContain(
      'Keep this tab in front with the plots and the 3D view visible.',
    );
  });
});

describe('keys', () => {
  it('no key press sends a request or changes the page', () => {
    const store = new FakeLiveStore();
    store.pushState(robotState());
    const { api } = mount(store);
    const before = document.body.innerHTML;
    for (const key of ['a', 'Z', '1', ' ', 'Enter', 'Escape', 'ArrowUp', 'ArrowLeft', 's']) {
      fireEvent.keyDown(document.body, { key });
      fireEvent.keyUp(document.body, { key });
    }
    expect(api.sends).toEqual([]);
    expect(document.body.innerHTML).toBe(before);
  });
});
