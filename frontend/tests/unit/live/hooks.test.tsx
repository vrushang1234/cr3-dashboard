import { act, render } from '@testing-library/react';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import type { ReactElement } from 'react';
import { LiveStoreProvider, useRobot } from '../../../src/live/hooks.ts';
import { FakeLiveStore } from './fakeStore.ts';
import { robotState } from './fixtures.ts';

beforeEach(() => {
  vi.useFakeTimers();
});
afterEach(() => {
  vi.useRealTimers();
});

describe('useRobot', () => {
  it('renders once for a 30 Hz stream when the selected field never changes', () => {
    const store = new FakeLiveStore();
    let renders = 0;
    function Probe(): ReactElement {
      renders += 1;
      const name = useRobot('cr3', (s) => s?.state ?? null);
      return <span data-testid="v">{name}</span>;
    }
    render(
      <LiveStoreProvider store={store}>
        <Probe />
      </LiveStoreProvider>,
    );
    act(() => {
      store.pushState(robotState());
    });
    const afterFirst = renders;
    for (let i = 0; i < 90; i++) {
      act(() => {
        store.pushState(robotState('cr3', 6, { seq: i + 2 }));
        vi.advanceTimersByTime(33);
      });
    }
    expect(renders).toBe(afterFirst);
  });

  it('re-renders on a change and no faster than maxHz', () => {
    const store = new FakeLiveStore();
    let renders = 0;
    function Probe(): ReactElement {
      renders += 1;
      const seq = useRobot('cr3', (s) => s?.seq ?? 0, 10);
      return <span data-testid="v">{seq}</span>;
    }
    const { getByTestId } = render(
      <LiveStoreProvider store={store}>
        <Probe />
      </LiveStoreProvider>,
    );
    const base = renders;
    for (let i = 1; i <= 90; i++) {
      act(() => {
        store.pushState(robotState('cr3', 6, { seq: i }));
        vi.advanceTimersByTime(33); // about 30 Hz for 3 s
      });
    }
    const rendered = renders - base;
    expect(rendered).toBeGreaterThan(15);
    expect(rendered).toBeLessThanOrEqual(31); // 10 Hz over about 3 s
    act(() => {
      vi.advanceTimersByTime(200);
    });
    expect(getByTestId('v').textContent).toBe('90');
  });

  it('compares arrays element by element', () => {
    const store = new FakeLiveStore();
    let renders = 0;
    function Probe(): ReactElement {
      renders += 1;
      const angles = useRobot('cr3', (s) => s?.feedback?.joints_deg.slice() ?? []);
      return <span>{angles.length}</span>;
    }
    render(
      <LiveStoreProvider store={store}>
        <Probe />
      </LiveStoreProvider>,
    );
    act(() => {
      store.pushState(robotState());
    });
    const base = renders;
    for (let i = 0; i < 10; i++) {
      act(() => {
        store.pushState(robotState('cr3', 6, { seq: i + 5 }));
        vi.advanceTimersByTime(200);
      });
    }
    expect(renders).toBe(base);
  });
});
