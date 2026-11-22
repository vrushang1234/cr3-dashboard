/**
 * The jog panel against a fake live store and a recording API: every rule of `M5` 8 that can be
 * checked without a server. Timers are fake; heartbeats are counted, never timed by guesswork.
 */
import { act, fireEvent, render, screen } from '@testing-library/react';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { ApiError, type ApiClient } from '../../../src/api/client.ts';
import type { MotionState, Plan, RobotDescriptor, RobotState } from '../../../src/api/types.ts';
import { App } from '../../../src/app/App.tsx';
import { ApiProvider, LiveStoreProvider } from '../../../src/live/hooks.ts';
import type { ControlView } from '../../../src/live/store.ts';
import { JogPanel } from '../../../src/panels/jog/JogPanel.tsx';
import { FakeLiveStore } from '../live/fakeStore.ts';
import { bootstrap, robotDescriptor, robotState } from '../live/fixtures.ts';

type Cap = RobotDescriptor['capabilities'][number];
const ok = (name: Cap['name'], phase: number, extra: Partial<Cap> = {}): Cap => ({
  name,
  phase,
  implemented: true,
  unlocked: true,
  available: true,
  reason: null,
  message: '',
  ...extra,
});

function robotWith(
  caps: Partial<Record<'jog' | 'step', Partial<Cap>>> = {},
  configured = true,
): RobotDescriptor {
  const base = robotDescriptor('cr3', 6);
  return {
    ...base,
    joints: base.joints.map((j) => ({ ...j, limits_configured: configured })),
    capabilities: [
      ...base.capabilities.filter((c) => c.name === 'monitor' || c.name === 'record'),
      ok('power', 2),
      ok('jog', 3, caps.jog),
      ok('step', 3, caps.step),
    ],
  };
}

const LOCK_MINE = { available: true, holder_client_id: 'c1', holder_label: 'This', since_ms: 1 };
const HOLD: ControlView = { lock: LOCK_MINE, youHold: true, code: null, message: '' };
const FREE: ControlView = {
  lock: { available: true, holder_client_id: null, holder_label: null, since_ms: null },
  youHold: false,
  code: null,
  message: '',
};
const OTHER: ControlView = {
  lock: { available: true, holder_client_id: null, holder_label: 'Bench PC', since_ms: 1 },
  youHold: false,
  code: null,
  message: '',
};
const SETTING_UP: ControlView = { lock: LOCK_MINE, youHold: false, code: null, message: '' };

function stateOf(
  state: RobotState['state'] = 'enabled_idle',
  control: Partial<RobotState['control']> = {},
): RobotState {
  const base = robotState('cr3', 6);
  return {
    ...base,
    state,
    control: { ...base.control, lock: LOCK_MINE, session_enabled: true, ...control },
  };
}

const MOTION_INFO = {
  kind: 'joint_jog' as const,
  motion_id: 'm1',
  owner_client_id: 'c1',
  status: 'running' as const,
};

interface Recorded {
  method: string;
  path: string;
  body: unknown;
}

type Handler = (body: unknown) => unknown;

function recordingApi(handlers: Record<string, Handler> = {}): ApiClient & { sent: Recorded[] } {
  const sent: Recorded[] = [];
  const call = <T,>(method: string, path: string, body?: unknown): Promise<T> => {
    const handler = handlers[`${method} ${path}`];
    if (handler === undefined) return Promise.reject(new Error(`no handler for ${method} ${path}`));
    try {
      return Promise.resolve(handler(body) as T);
    } catch (error) {
      return Promise.reject(error instanceof Error ? error : new Error(String(error)));
    }
  };
  return {
    clientId: 'c1',
    buildId: 'b',
    token: 't',
    sent,
    get: <T,>(path: string) => call<T>('GET', path),
    send: <T,>(method: string, path: string, body?: unknown) => {
      sent.push({ method, path, body });
      return call<T>(method, path, body);
    },
  };
}

function mount(
  options: {
    robot?: RobotDescriptor;
    state?: RobotState;
    view?: ControlView | null;
    handlers?: Record<string, Handler>;
    heartbeat?: { interval: number; timeout: number };
  } = {},
): {
  store: FakeLiveStore;
  api: ReturnType<typeof recordingApi>;
  robot: RobotDescriptor;
  unmount: () => void;
} {
  const robot = options.robot ?? robotWith();
  const boot = bootstrap([robot]);
  if (options.heartbeat !== undefined) {
    boot.control = {
      ...boot.control,
      heartbeat_interval_ms: options.heartbeat.interval,
      heartbeat_timeout_ms: options.heartbeat.timeout,
    };
  }
  const store = new FakeLiveStore(boot);
  store.pushState(options.state ?? stateOf());
  const view = options.view === undefined ? HOLD : options.view;
  if (view !== null) store.setControl('cr3', view);
  const api = recordingApi(options.handlers);
  const rendered = render(
    <ApiProvider api={api}>
      <LiveStoreProvider store={store}>
        <JogPanel robot={robot} />
      </LiveStoreProvider>
    </ApiProvider>,
  );
  settle();
  return { store, api, robot, unmount: rendered.unmount };
}

function settle(ms = 50): void {
  act(() => {
    vi.advanceTimersByTime(ms);
  });
}

const pointer = (type: string, init: PointerEventInit = {}): PointerEvent =>
  new PointerEvent(type, {
    pointerId: 1,
    isPrimary: true,
    pointerType: 'mouse',
    bubbles: true,
    clientX: 10,
    clientY: 10,
    ...init,
  });

const btn = (id: string): HTMLButtonElement => screen.getByTestId<HTMLButtonElement>(id);

/** A real mouse click: pointer press, then the click it produces. */
function clickStep(testId: string): void {
  const button = screen.getByTestId(testId);
  fireEvent.pointerDown(button, { pointerId: 1, isPrimary: true, button: 0, buttons: 1 });
  fireEvent.pointerUp(button, { pointerId: 1, isPrimary: true, button: 0, buttons: 0 });
  fireEvent.click(button);
}

function press(testId: string): HTMLButtonElement {
  const button = btn(testId);
  fireEvent.pointerDown(button, {
    pointerId: 1,
    isPrimary: true,
    button: 0,
    buttons: 1,
    pointerType: 'mouse',
    clientX: 10,
    clientY: 10,
  });
  return button;
}

function setVisibility(state: DocumentVisibilityState): void {
  Object.defineProperty(document, 'visibilityState', { configurable: true, get: () => state });
  Object.defineProperty(document, 'hidden', { configurable: true, get: () => state === 'hidden' });
}

const kinds = (store: FakeLiveStore): string[] =>
  store.motionCalls.map((c) => c.split(' ').slice(0, 1).join(''));
const stops = (store: FakeLiveStore): string[] =>
  store.motionCalls.filter((c) => c.startsWith('motion_stop'));

beforeEach(() => {
  vi.useFakeTimers({
    toFake: ['setTimeout', 'clearTimeout', 'setInterval', 'clearInterval', 'Date', 'performance'],
  });
  setVisibility('visible');
});
afterEach(() => {
  vi.useRealTimers();
});

describe('elements', () => {
  it('has every test id the task lists', () => {
    mount({ robot: robotWith({}, false) });
    const ids = ['panel-jog', 'step-frame', 'step-size-linear', 'step-size-angular'];
    for (let j = 1; j <= 6; j += 1) {
      ids.push(`jog-j${String(j)}-minus`, `jog-j${String(j)}-plus`);
      ids.push(`limits-j${String(j)}-lower`, `limits-j${String(j)}-upper`);
    }
    for (const axis of ['x', 'y', 'z', 'rx', 'ry', 'rz']) {
      ids.push(`step-${axis}-minus`, `step-${axis}-plus`);
    }
    ids.push('plan-status', 'motion-status', 'limits-save', 'limits-note');
    for (const id of ids) expect(screen.queryByTestId(id), id).not.toBeNull();
    expect(screen.getByTestId('limits-note').textContent).toBe(
      'Takes effect when the dashboard is restarted.',
    );
  });

  it('is not shown by the page when neither jog nor step is implemented', () => {
    const none = robotWith({
      jog: { implemented: false, available: false },
      step: { implemented: false, available: false },
    });
    const store = new FakeLiveStore(bootstrap([none]));
    store.pushState(stateOf());
    store.setControl('cr3', HOLD);
    render(
      <ApiProvider api={recordingApi()}>
        <LiveStoreProvider store={store}>
          <App />
        </LiveStoreProvider>
      </ApiProvider>,
    );
    expect(screen.queryByTestId('panel-jog')).toBeNull();
  });

  it('is shown by the page with jog implemented', () => {
    const store = new FakeLiveStore(bootstrap([robotWith()]));
    store.pushState(stateOf());
    store.setControl('cr3', HOLD);
    render(
      <ApiProvider api={recordingApi()}>
        <LiveStoreProvider store={store}>
          <App />
        </LiveStoreProvider>
      </ApiProvider>,
    );
    expect(screen.queryByTestId('panel-jog')).not.toBeNull();
  });

  it('never calls the dashboard Stop a safety function', () => {
    mount();
    expect(screen.getByTestId('panel-jog').textContent).not.toMatch(/safety/i);
  });
});

describe('joint jog', () => {
  it('sends one motion_start at the press, heartbeats while held, one motion_stop at release', () => {
    const { store } = mount();
    press('jog-j3-plus');
    expect(store.motionStarts).toHaveLength(1);
    expect(store.motionStarts[0]).toMatchObject({
      robotId: 'cr3',
      motion: { kind: 'joint_jog', joint: 3, direction: 1 },
    });
    settle(1000);
    expect(store.motionCalls.filter((c) => c.startsWith('motion_heartbeat'))).toHaveLength(10);
    act(() => {
      window.dispatchEvent(pointer('pointerup', { buttons: 0 }));
    });
    expect(stops(store)).toEqual(['motion_stop m1 pointerup']);
    const total = store.motionCalls.length;
    settle(2000);
    expect(store.motionCalls).toHaveLength(total); // heartbeats stopped within one interval
    expect(kinds(store).filter((k) => k === 'motion_start')).toHaveLength(1);
  });

  it('uses the negative direction for a minus button', () => {
    const { store } = mount();
    press('jog-j6-minus');
    expect(store.motionStarts[0]?.motion).toEqual({ kind: 'joint_jog', joint: 6, direction: -1 });
  });

  const reasons: [string, () => void][] = [
    ['pointerup', () => window.dispatchEvent(pointer('pointerup', { buttons: 0 }))],
    ['pointercancel', () => window.dispatchEvent(pointer('pointercancel', { buttons: 0 }))],
    [
      'left-window',
      () => window.dispatchEvent(pointer('pointermove', { buttons: 1, clientX: -3 })),
    ],
    ['blur', () => window.dispatchEvent(new FocusEvent('blur'))],
    [
      'hidden',
      () => {
        setVisibility('hidden');
        document.dispatchEvent(new Event('visibilitychange'));
      },
    ],
    ['pagehide', () => window.dispatchEvent(new Event('pagehide'))],
    [
      'contextmenu',
      () =>
        screen
          .getByTestId('jog-j1-plus')
          .dispatchEvent(new MouseEvent('contextmenu', { bubbles: true })),
    ],
  ];
  it.each(reasons)('release by %s sends exactly one motion_stop with that reason', (reason, go) => {
    const { store } = mount();
    press('jog-j1-plus');
    settle(250);
    act(go);
    expect(stops(store)).toEqual([`motion_stop m1 ${reason}`]);
    act(() => {
      window.dispatchEvent(pointer('pointerup'));
      window.dispatchEvent(new FocusEvent('blur'));
    });
    const total = store.motionCalls.length;
    settle(1000);
    expect(store.motionCalls).toHaveLength(total);
    expect(stops(store)).toHaveLength(1);
  });

  it('stops with the reason "unmount" when the panel goes away', () => {
    const { store, unmount } = mount();
    press('jog-j1-plus');
    act(() => {
      unmount();
    });
    expect(stops(store)).toEqual(['motion_stop m1 unmount']);
  });

  it('stops when the control becomes disabled (Stop latched): reason "disabled"', () => {
    const { store } = mount();
    press('jog-j1-plus');
    settle(150);
    act(() => {
      store.pushState(
        stateOf('stop_latched', { stop: { latched: true, phase: null, cause: null } }),
      );
    });
    settle(50);
    expect(stops(store)).toEqual(['motion_stop m1 disabled']);
  });

  it('a heartbeat that cannot be sent ends the press', () => {
    const { store } = mount();
    press('jog-j1-plus');
    settle(100);
    store.motionSendable = false;
    settle(100);
    expect(stops(store)).toEqual(['motion_stop m1 aborted']);
    expect(screen.getByTestId('jog-j1-plus').getAttribute('data-running')).toBe('false');
  });

  it('a press that cannot start a motion sends nothing and never starts later', () => {
    const { store } = mount();
    store.motionSendable = false;
    press('jog-j1-plus');
    settle(1000);
    store.motionSendable = true;
    settle(1000);
    expect(store.motionCalls).toEqual([]);
  });

  it.each([
    ['refused', 'late'],
    ['ended', null],
  ] as const)('a %s motion_state aborts the held button', (status, code) => {
    const { store } = mount();
    press('jog-j2-plus');
    settle(150);
    act(() => {
      store.pushMotionState({
        type: 'motion_state',
        robot_id: 'cr3',
        motion_id: 'm1',
        status,
        code,
        end_reason: status === 'ended' ? 'fault' : null,
        message: 'because',
        details: null,
      } satisfies MotionState);
    });
    expect(screen.getByTestId('jog-j2-plus').getAttribute('data-running')).toBe('false');
    expect(stops(store)).toHaveLength(1);
    const total = store.motionCalls.length;
    settle(1000);
    expect(store.motionCalls).toHaveLength(total);
    expect(screen.getByTestId('motion-status').getAttribute('data-status')).toBe(status);
  });

  it('a motion_state for another motion does not abort the press', () => {
    const { store } = mount();
    press('jog-j2-plus');
    act(() => {
      store.pushMotionState({
        type: 'motion_state',
        robot_id: 'cr3',
        motion_id: 'other',
        status: 'ended',
        code: null,
        end_reason: 'released',
        message: '',
        details: null,
      });
    });
    expect(screen.getByTestId('jog-j2-plus').getAttribute('data-running')).toBe('true');
  });

  it('keeps running through its own motion and the state it causes; other buttons are off', () => {
    const { store } = mount();
    press('jog-j1-plus');
    settle(100);
    act(() => {
      store.pushState(stateOf('streaming', { motion: MOTION_INFO }));
    });
    settle(100);
    expect(screen.getByTestId('jog-j1-plus').getAttribute('data-running')).toBe('true');
    expect(btn('jog-j1-plus').disabled).toBe(false);
    expect(btn('jog-j1-minus').disabled).toBe(true);
    expect(btn('jog-j2-plus').disabled).toBe(true);
    expect(stops(store)).toEqual([]);
  });

  it('no key starts or keeps a motion', () => {
    const { store } = mount();
    const button = screen.getByTestId('jog-j1-plus');
    button.focus();
    for (const key of ['Enter', ' ', 'ArrowRight', 'j']) {
      fireEvent.keyDown(button, { key });
      fireEvent.keyUp(button, { key });
    }
    fireEvent.click(button);
    settle(500);
    expect(store.motionCalls).toEqual([]);
    // and a key during a mouse hold neither adds a start nor stops it
    press('jog-j1-plus');
    fireEvent.keyDown(button, { key: 'Enter' });
    fireEvent.keyUp(button, { key: 'Enter' });
    expect(store.motionStarts).toHaveLength(1);
    expect(button.getAttribute('data-running')).toBe('true');
  });
});

describe('controls are disabled, with the reason, whenever the server would refuse', () => {
  const cases: [string, Parameters<typeof mount>[0], RegExp][] = [
    ['nobody holds control', { view: FREE }, /take control/i],
    ['another tab holds control', { view: OTHER }, /another tab/i],
    ['control is still being set up', { view: SETTING_UP }, /being set up/i],
    ['no control state yet', { view: null }, /control/i],
    [
      'Stop is latched',
      { state: stateOf('stop_latched', { stop: { latched: true, phase: null, cause: null } }) },
      /Stop is set/,
    ],
    [
      'the arm was not enabled by this session',
      { state: stateOf('enabled_unclaimed', { session_enabled: false }) },
      /not enabled by this dashboard session/,
    ],
    [
      'joint limits are not configured',
      {
        robot: robotWith(
          {
            jog: { available: false, reason: 'limits_not_configured', message: 'Limits missing.' },
            step: { available: false, reason: 'limits_not_configured', message: 'Limits missing.' },
          },
          false,
        ),
      },
      /Limits missing/,
    ],
    [
      'the phase is locked',
      {
        robot: robotWith({
          jog: {
            available: false,
            unlocked: false,
            reason: 'phase_locked',
            message: 'Phase 3 is locked.',
          },
          step: {
            available: false,
            unlocked: false,
            reason: 'phase_locked',
            message: 'Phase 3 is locked.',
          },
        }),
      },
      /Phase 3 is locked/,
    ],
    ['the arm is disabled', { state: stateOf('disabled') }, /disabled/],
    ['the arm is paused', { state: stateOf('paused') }, /paused/],
    [
      'a motion is active',
      { state: stateOf('enabled_idle', { motion: MOTION_INFO }) },
      /motion is running/,
    ],
    [
      'an operation is active',
      {
        state: stateOf('enabled_idle', {
          operation: {
            operation_id: 'o',
            kind: 'disable',
            started_ms: 1,
            timeout_s: 5,
          },
        }),
      },
      /operation is in progress/,
    ],
  ];

  it.each(cases)('%s', (_name, options, hint) => {
    const { store } = mount(options);
    for (let j = 1; j <= 6; j += 1) {
      for (const d of ['minus', 'plus']) {
        const button = btn(`jog-j${String(j)}-${d}`);
        expect(button.disabled).toBe(true);
        press(`jog-j${String(j)}-${d}`);
      }
    }
    for (const axis of ['x', 'y', 'z', 'rx', 'ry', 'rz']) {
      for (const d of ['minus', 'plus']) {
        expect(btn(`step-${axis}-${d}`).disabled).toBe(true);
      }
    }
    expect(screen.getByTestId('jog-hint').textContent).toMatch(hint);
    expect(screen.getByTestId('step-hint').textContent).toMatch(hint);
    settle(500);
    expect(store.motionCalls).toEqual([]);
  });

  it('when the control socket is closed', () => {
    const { store } = mount();
    act(() => {
      store.setConnection({ control: 'closed' });
    });
    settle(50);
    expect(btn('jog-j1-plus').disabled).toBe(true);
    expect(screen.getByTestId('jog-hint').textContent).toMatch(/Not connected/);
  });

  it('a lost control connection ends a held press', () => {
    const { store } = mount();
    press('jog-j1-plus');
    settle(150);
    act(() => {
      store.setConnection({ control: 'closed' });
    });
    settle(50);
    expect(stops(store)).toEqual(['motion_stop m1 disabled']);
  });

  it('stale feedback disables everything', () => {
    const { store } = mount();
    act(() => {
      store.setStale('cr3', true);
    });
    settle(50);
    expect(btn('jog-j1-plus').disabled).toBe(true);
    expect(screen.getByTestId('jog-hint').textContent).toMatch(/fresh data/);
  });

  it('enables everything when all conditions hold', () => {
    mount();
    expect(btn('jog-j1-plus').disabled).toBe(false);
    expect(btn('step-x-plus').disabled).toBe(false);
    expect(screen.queryByTestId('jog-hint')).toBeNull();
  });
});

describe('steps', () => {
  const READY: Plan = {
    plan_id: 'p1',
    robot_id: 'cr3',
    kind: 'cartesian_step',
    request: { kind: 'cartesian_step', frame: 'base', axis: 'x', direction: 1, step: 1 },
    status: 'ready',
    run_mode: 'click',
    progress: 1,
    expires_in_s: 20,
    summary: {
      samples: 10,
      duration_s: 1.5,
      tool_travel_mm: 1,
      tool_speed_mm_s: 4.2,
      joint_travel_deg: [0, 0, 0, 0, 0, 0],
      start_joints_deg: [0, 0, 0, 0, 0, 0],
      end_joints_deg: [0, 0, 0, 0, 0, 0],
      end_pose: [0, 0, 0, 0, 0, 0],
    },
    refusal: null,
    void_reason: null,
  };

  it('defaults to Base and 1 mm / 1 deg, and sends the chosen frame, size and axis', async () => {
    const { store, api } = mount({ handlers: { 'POST /robots/cr3/plans': () => READY } });
    expect(screen.getByTestId('step-frame').getAttribute('data-value')).toBe('base');
    expect(screen.getByTestId('step-size-linear').getAttribute('data-value')).toBe('1');
    expect(screen.getByTestId('step-size-angular').getAttribute('data-value')).toBe('1');
    fireEvent.click(screen.getByLabelText('Gripper'));
    fireEvent.click(screen.getByLabelText('10 mm'));
    fireEvent.click(screen.getByLabelText('5 deg'));
    await act(async () => {
      clickStep('step-rz-minus');
      await vi.advanceTimersByTimeAsync(0);
    });
    await act(async () => {
      clickStep('step-y-plus');
      await vi.advanceTimersByTimeAsync(0);
    });
    expect(api.sent.map((r) => r.body)).toEqual([
      { kind: 'cartesian_step', frame: 'tool', axis: 'rz', direction: -1, step: 5 },
      { kind: 'cartesian_step', frame: 'tool', axis: 'y', direction: 1, step: 10 },
    ]);
    expect(store.motionStarts).toHaveLength(2);
  });

  it('starts a ready plan with exactly one motion_start and shows its result', async () => {
    const { store, api } = mount({ handlers: { 'POST /robots/cr3/plans': () => READY } });
    await act(async () => {
      clickStep('step-x-plus');
      await vi.advanceTimersByTimeAsync(0);
    });
    expect(api.sent).toHaveLength(1);
    expect(api.sent[0]).toMatchObject({ method: 'POST', path: '/robots/cr3/plans' });
    expect(store.motionCalls).toEqual(['motion_start m1 {"kind":"plan","plan_id":"p1"}']);
    const status = screen.getByTestId('plan-status');
    expect(status.getAttribute('data-status')).toBe('ready');
    expect(status.textContent).toMatch(/1\.5 s/);
    expect(status.textContent).toMatch(/4\.2 mm\/s/);
    await act(async () => {
      await vi.advanceTimersByTimeAsync(5000);
    });
    expect(store.motionCalls).toHaveLength(1); // never re-sent
  });

  it('waits for a plan that becomes ready within 2 s, then starts it once', async () => {
    let polls = 0;
    const { store, api } = mount({
      handlers: {
        'POST /robots/cr3/plans': () => ({ ...READY, status: 'planning', summary: null }),
        'GET /robots/cr3/plans/p1': () => {
          polls += 1;
          return polls < 4 ? { ...READY, status: 'planning', summary: null } : READY;
        },
      },
    });
    await act(async () => {
      clickStep('step-x-plus');
      await vi.advanceTimersByTimeAsync(0);
    });
    expect(screen.getByTestId('plan-status').getAttribute('data-status')).toBe('planning');
    // while planning no second click can send another plan
    expect(btn('step-x-plus').disabled).toBe(true);
    await act(async () => {
      await vi.advanceTimersByTimeAsync(600);
    });
    expect(store.motionStarts).toHaveLength(1);
    expect(api.sent.filter((r) => r.method === 'POST')).toHaveLength(1);
    expect(api.sent.filter((r) => r.method === 'DELETE')).toHaveLength(0);
  });

  it('deletes a plan that is not ready within 2 s and says to click again', async () => {
    const { store, api } = mount({
      handlers: {
        'POST /robots/cr3/plans': () => ({ ...READY, status: 'planning', summary: null }),
        'GET /robots/cr3/plans/p1': () => ({ ...READY, status: 'planning', summary: null }),
        'DELETE /robots/cr3/plans/p1': () => null,
      },
    });
    await act(async () => {
      clickStep('step-x-plus');
      await vi.advanceTimersByTimeAsync(2500);
    });
    expect(store.motionStarts).toEqual([]);
    expect(api.sent.map((r) => `${r.method} ${r.path}`)).toEqual([
      'POST /robots/cr3/plans',
      'DELETE /robots/cr3/plans/p1',
    ]);
    const status = screen.getByTestId('plan-status');
    expect(status.getAttribute('data-status')).toBe('not_ready');
    expect(status.textContent).toMatch(/click the step button again/i);
    expect(btn('step-x-plus').disabled).toBe(false);
  });

  it("a void step plan reads the server's sentence of every void plan (ruling 152(d))", async () => {
    const { store } = mount({
      handlers: {
        'POST /robots/cr3/plans': () => ({
          ...READY,
          status: 'void',
          summary: null,
          void_reason: 'arm_moved',
        }),
        'DELETE /robots/cr3/plans/p1': () => null,
      },
    });
    await act(async () => {
      clickStep('step-x-plus');
      await vi.advanceTimersByTimeAsync(0);
    });
    expect(store.motionStarts).toEqual([]);
    expect(screen.getByTestId('plan-status').textContent).toBe(
      'The plan is no longer valid: the arm moved after this path was checked. Ask for a new one.',
    );
  });

  it('shows a refused plan with its code and message, and starts nothing', async () => {
    const { store } = mount({
      handlers: {
        'POST /robots/cr3/plans': () => ({
          ...READY,
          status: 'refused',
          summary: null,
          refusal: {
            code: 'joint_limit',
            message: 'Joint 2 would pass its limit at sample 4.',
            sample_index: 4,
            joint: 2,
            pose: null,
          },
        }),
      },
    });
    await act(async () => {
      clickStep('step-x-plus');
      await vi.advanceTimersByTimeAsync(0);
    });
    const refusal = screen.getByTestId('plan-refusal');
    expect(refusal.getAttribute('data-code')).toBe('joint_limit');
    expect(refusal.textContent).toBe('Joint 2 would pass its limit at sample 4.');
    expect(store.motionStarts).toEqual([]);
  });

  it('shows the server code when the plan request itself is refused', async () => {
    const { store } = mount({
      handlers: {
        'POST /robots/cr3/plans': () => {
          throw new ApiError(409, {
            code: 'not_at_rest',
            message: 'The arm is moving.',
            robot_id: 'cr3',
            details: {},
          });
        },
      },
    });
    await act(async () => {
      clickStep('step-x-plus');
      await vi.advanceTimersByTimeAsync(0);
    });
    expect(screen.getByTestId('plan-refusal').getAttribute('data-code')).toBe('not_at_rest');
    expect(screen.getByTestId('plan-refusal').textContent).toBe('The arm is moving.');
    expect(store.motionStarts).toEqual([]);
  });

  it('does not start a ready plan when this tab lost control while it was planned', async () => {
    const { store, api } = mount({
      handlers: {
        'POST /robots/cr3/plans': () => ({ ...READY, status: 'planning', summary: null }),
        'GET /robots/cr3/plans/p1': () => READY,
        'DELETE /robots/cr3/plans/p1': () => null,
      },
    });
    await act(async () => {
      clickStep('step-x-plus');
      await vi.advanceTimersByTimeAsync(0);
    });
    act(() => {
      store.setControl('cr3', OTHER);
    });
    settle(50);
    await act(async () => {
      await vi.advanceTimersByTimeAsync(300);
    });
    expect(store.motionStarts).toEqual([]);
    expect(api.sent.map((r) => r.method)).toContain('DELETE');
  });

  it('a step does not start while a joint button is held', () => {
    const { store } = mount({ handlers: { 'POST /robots/cr3/plans': () => READY } });
    press('jog-j1-plus');
    settle(100);
    expect(btn('step-x-plus').disabled).toBe(true);
    expect(store.motionStarts).toHaveLength(1);
  });
});

describe('steps need a pointer press', () => {
  it('Enter, Space and a click with no pointer press send nothing', async () => {
    const { store, api } = mount();
    const button = screen.getByTestId('step-x-plus');
    button.focus();
    for (const key of ['Enter', ' ']) {
      fireEvent.keyDown(button, { key });
      fireEvent.keyUp(button, { key });
    }
    fireEvent.click(button);
    act(() => {
      button.click();
    });
    await act(async () => {
      await vi.advanceTimersByTimeAsync(500);
    });
    expect(api.sent).toEqual([]);
    expect(store.motionCalls).toEqual([]);
    expect(screen.getByTestId('mouse-only-note').textContent).toMatch(/mouse or touch/);
  });

  it('a pointer press sends exactly one plan request, and a later bare click none', async () => {
    const { api } = mount({
      handlers: {
        'POST /robots/cr3/plans': () => ({
          plan_id: 'p',
          status: 'refused',
          refusal: null,
          summary: null,
        }),
      },
    });
    await act(async () => {
      clickStep('step-x-plus');
      await vi.advanceTimersByTimeAsync(0);
    });
    expect(api.sent).toHaveLength(1);
    await act(async () => {
      fireEvent.click(screen.getByTestId('step-x-plus'));
      await vi.advanceTimersByTimeAsync(0);
    });
    expect(api.sent).toHaveLength(1);
  });
});

describe('motion status', () => {
  it('shows the last end reason in words', () => {
    const { store } = mount();
    expect(screen.getByTestId('motion-status').getAttribute('data-status')).toBe('none');
    act(() => {
      store.pushMotionState({
        type: 'motion_state',
        robot_id: 'cr3',
        motion_id: 'x',
        status: 'ended',
        code: null,
        end_reason: 'heartbeat_lost',
        message: '',
        details: null,
      });
    });
    const status = screen.getByTestId('motion-status');
    expect(status.getAttribute('data-status')).toBe('ended');
    expect(status.getAttribute('data-end-reason')).toBe('heartbeat_lost');
    expect(status.textContent).toMatch(/stopped hearing/);
  });
});

/** Type a pair into every joint's two fields (ruling 98: every field must be typed). */
function fillLimits(overrides: Record<number, [string, string]> = {}): void {
  for (let joint = 1; joint <= 6; joint += 1) {
    const [lower, upper] = overrides[joint] ?? ['-100', '100'];
    fireEvent.change(screen.getByTestId(`limits-j${String(joint)}-lower`), {
      target: { value: lower },
    });
    fireEvent.change(screen.getByTestId(`limits-j${String(joint)}-upper`), {
      target: { value: upper },
    });
  }
}

const input = (id: string): HTMLInputElement => screen.getByTestId<HTMLInputElement>(id);

async function clickAndSettle(testId: string): Promise<void> {
  await act(async () => {
    fireEvent.click(screen.getByTestId(testId));
    await vi.advanceTimersByTimeAsync(0);
  });
}

const SAVED = {
  'PUT /robots/cr3/config/joint-limits': () => ({
    saved: true,
    restart_required: true,
    backup_path: null,
  }),
};

describe('joint limits', () => {
  it('is hidden when configured until asked for, and shown when not configured', () => {
    mount();
    expect(screen.queryByTestId('limits-save')).toBeNull();
    fireEvent.click(screen.getByTestId('limits-toggle'));
    expect(screen.queryByTestId('limits-save')).not.toBeNull();
  });

  it('starts empty when no limits are configured and never shows the ceilings (ruling 98)', () => {
    mount({ robot: robotWith({}, false) });
    for (let joint = 1; joint <= 6; joint += 1) {
      for (const side of ['lower', 'upper']) {
        expect(input(`limits-j${String(joint)}-${side}`).value).toBe('');
      }
    }
    const allValues = Array.from(document.querySelectorAll('input')).map((i) => i.value);
    expect(allValues.join('')).not.toMatch(/360/);
    expect(document.body.textContent).not.toMatch(/-?360 deg/);
  });

  it('shows the configured limits when they are configured', () => {
    const configured = robotWith({}, true);
    mount({ robot: configured });
    fireEvent.click(screen.getByTestId('limits-toggle'));
    for (const joint of configured.joints) {
      expect(input(`limits-j${String(joint.index)}-lower`).value).toBe(
        String(joint.limit_lower_deg),
      );
      expect(input(`limits-j${String(joint.index)}-upper`).value).toBe(
        String(joint.limit_upper_deg),
      );
    }
  });

  it('needs every field typed: with one empty nothing is read back or sent', async () => {
    const { api } = mount({ robot: robotWith({}, false) });
    fillLimits();
    fireEvent.change(input('limits-j4-upper'), { target: { value: '' } });
    await clickAndSettle('limits-save');
    expect(api.sent).toEqual([]);
    expect(screen.queryByTestId('limits-confirm')).toBeNull();
    expect(screen.getByTestId('limits-problem').textContent).toMatch(/Enter a number/);
  });

  it('shows the twelve numbers back and sends nothing before the confirmation', async () => {
    const { api } = mount({ robot: robotWith({}, false), handlers: SAVED });
    fillLimits({ 2: ['-90', '95.5'], 6: ['-12', '34'] });
    await clickAndSettle('limits-save');
    expect(api.sent).toEqual([]);
    const readBack = screen.getByTestId('limits-confirm');
    const items = Array.from(readBack.querySelectorAll('li')).map((li) => li.textContent);
    expect(items).toHaveLength(6);
    expect(items[1]).toMatch(/-90 to 95\.5/);
    expect(items[5]).toMatch(/-12 to 34/);
    for (const [i, item] of items.entries()) {
      if (i !== 1 && i !== 5) expect(item).toMatch(/-100 to 100/);
    }
    expect(readBack.textContent).toMatch(/Confirm and save/);
    expect(screen.queryByTestId('limits-saved')).toBeNull();
  });

  it('saves six pairs with one PUT after "Confirm and save" and shows that a restart is needed', async () => {
    const { api } = mount({ robot: robotWith({}, false), handlers: SAVED });
    fillLimits({ 2: ['-90', '95.5'] });
    await clickAndSettle('limits-save');
    await clickAndSettle('limits-confirm-save');
    expect(api.sent).toHaveLength(1);
    expect(api.sent[0]?.method).toBe('PUT');
    expect(api.sent[0]?.path).toBe('/robots/cr3/config/joint-limits');
    const pairs = (api.sent[0]?.body as { joint_limits_deg: number[][] }).joint_limits_deg;
    expect(pairs).toHaveLength(6);
    expect(pairs[1]).toEqual([-90, 95.5]);
    expect(pairs[0]).toEqual([-100, 100]);
    expect(screen.getByTestId('limits-saved').textContent).toMatch(/restarted/);
    expect(screen.queryByTestId('limits-confirm')).toBeNull();
  });

  it('editing a field cancels the read-back, so the old numbers cannot be saved', async () => {
    const { api } = mount({ robot: robotWith({}, false), handlers: SAVED });
    fillLimits();
    await clickAndSettle('limits-save');
    expect(screen.queryByTestId('limits-confirm')).not.toBeNull();
    fireEvent.change(input('limits-j3-lower'), { target: { value: '-50' } });
    expect(screen.queryByTestId('limits-confirm')).toBeNull();
    expect(api.sent).toEqual([]);
    await clickAndSettle('limits-save');
    await clickAndSettle('limits-confirm-save');
    const pairs = (api.sent[0]?.body as { joint_limits_deg: number[][] }).joint_limits_deg;
    expect(pairs[2]).toEqual([-50, 100]);
  });

  it('Back leaves the read-back without sending', async () => {
    const { api } = mount({ robot: robotWith({}, false), handlers: SAVED });
    fillLimits();
    await clickAndSettle('limits-save');
    await clickAndSettle('limits-confirm-back');
    expect(screen.queryByTestId('limits-confirm')).toBeNull();
    expect(api.sent).toEqual([]);
  });

  it('refuses a bad pair without sending anything or reading anything back', async () => {
    const { api } = mount({ robot: robotWith({}, false) });
    fillLimits({ 1: ['50', '10'] });
    await clickAndSettle('limits-save');
    expect(api.sent).toEqual([]);
    expect(screen.queryByTestId('limits-confirm')).toBeNull();
    expect(screen.getByTestId('limits-problem').textContent).toMatch(/lower limit must be below/);
  });

  it('is disabled without control', () => {
    mount({ robot: robotWith({}, false), view: OTHER });
    expect(btn('limits-save').disabled).toBe(true);
    expect(screen.getByTestId('limits-hint').textContent).toMatch(/another tab/i);
  });

  it('shows a server refusal after the confirmation', async () => {
    const { api } = mount({
      robot: robotWith({}, false),
      handlers: {
        'PUT /robots/cr3/config/joint-limits': () => {
          throw new ApiError(422, {
            code: 'invalid_request',
            message: 'Joint 1 is outside its ceiling.',
            robot_id: 'cr3',
            details: {},
          });
        },
      },
    });
    fillLimits();
    await clickAndSettle('limits-save');
    await clickAndSettle('limits-confirm-save');
    expect(api.sent).toHaveLength(1);
    await act(async () => {
      await vi.advanceTimersByTimeAsync(0);
    });
    expect(screen.getByTestId('limits-problem').textContent).toMatch(/outside its ceiling/);
  });
});

describe('the control socket closing mid-jog (ruling 100, N1)', () => {
  it('clears the motion status: "Moving." can no longer be known to be true', () => {
    const { store } = mount();
    press('jog-j1-plus');
    settle(150);
    act(() => {
      store.pushMotionState({
        type: 'motion_state',
        robot_id: 'cr3',
        motion_id: 'm1',
        status: 'started',
        code: null,
        end_reason: null,
        message: '',
        details: null,
      });
    });
    expect(screen.getByTestId('motion-status').getAttribute('data-status')).toBe('started');
    act(() => {
      store.setConnection({ control: 'closed' });
    });
    settle(50);
    expect(screen.getByTestId('motion-status').getAttribute('data-status')).toBe('none');
  });
});

describe("the page's stall limit is the midpoint of the heartbeat interval and timeout (ruling 103(b))", () => {
  /** Hold J1+ and let `gapMs` of main-thread time pass unseen before the first beat is due. */
  function holdWithGap(gapMs: number, interval: number, timeout: number): FakeLiveStore {
    const { store } = mount({ heartbeat: { interval, timeout } });
    const real = performance.now.bind(performance);
    let extra = 0;
    vi.spyOn(performance, 'now').mockImplementation(() => real() + extra);
    press('jog-j1-plus');
    act(() => {
      extra += gapMs;
    });
    settle(interval);
    return store;
  }

  afterEach(() => {
    vi.restoreAllMocks();
  });

  it('is 200 ms at 100/300: a total of 190 ms between beats is a beat', () => {
    expect(stops(holdWithGap(90, 100, 300))).toEqual([]);
  });

  it('is 200 ms at 100/300: a total of 210 ms stops the jog with the reason "stalled"', () => {
    expect(stops(holdWithGap(110, 100, 300))).toEqual(['motion_stop m1 stalled']);
  });

  it('is 150 ms at 100/200: a total of 140 ms is a beat', () => {
    expect(stops(holdWithGap(40, 100, 200))).toEqual([]);
  });

  it('is 150 ms at 100/200: a total of 160 ms stops the jog (a fixed 250 ms would not)', () => {
    expect(stops(holdWithGap(60, 100, 200))).toEqual(['motion_stop m1 stalled']);
  });

  it.each([
    [100, 100],
    [50, 100],
  ])(
    'makes jog unavailable with the hint when the timeout (%i) is not above the interval (%i)',
    (timeout, interval) => {
      mount({ heartbeat: { interval, timeout } });
      expect(btn('jog-j1-plus').disabled).toBe(true);
      expect(btn('jog-j6-minus').disabled).toBe(true);
      expect(screen.getByTestId('jog-hint').textContent).toMatch(/heartbeat timeout/);
    },
  );

  it('throws nothing when the timeout is just above the interval', () => {
    expect(() => mount({ heartbeat: { interval: 100, timeout: 101 } })).not.toThrow();
    expect(btn('jog-j1-plus').disabled).toBe(false);
  });
});

describe('what is in force (ruling 71, F11 and F12)', () => {
  it('shows each joint its own jog speed at the Dashboard move speed', () => {
    mount({
      state: stateOf('enabled_idle', {
        speed_fraction: 0.5,
        jog_caps_deg_s: [14.9, 14.9, 18, 18, 18, 18],
      }),
    });
    expect(screen.getByTestId('jog-speed-j1').getAttribute('data-deg-s')).toBe('7.45');
    expect(screen.getByTestId('jog-speed-j1').textContent).toBe('7.5 deg/s');
    expect(screen.getByTestId('jog-speed-j3').getAttribute('data-deg-s')).toBe('9.00');
    expect(screen.getByTestId('jog-speed-basis').textContent).toMatch(/move speed 50 %/);
  });

  it('says so when the caps are not known yet', () => {
    mount({ state: stateOf('enabled_idle', { jog_caps_deg_s: null }) });
    expect(screen.getByTestId('jog-speed-j2').textContent).toBe('speed unknown');
  });

  it('shows the tool reach in use and which calibration is in force', () => {
    mount({ state: stateOf('enabled_idle', { tool_reach_mm: 150, calibration_applied: true }) });
    expect(screen.getByTestId('jog-tool-reach').getAttribute('data-value')).toBe('150');
    expect(screen.getByTestId('jog-tool-reach').textContent).toMatch(/150 mm/);
    expect(screen.getByTestId('jog-calibration').getAttribute('data-applied')).toBe('true');
    expect(screen.getByTestId('jog-calibration').textContent).toMatch(/applied/);
  });

  it('shows the provisional calibration as provisional', () => {
    mount({ state: stateOf('enabled_idle', { calibration_applied: false }) });
    expect(screen.getByTestId('jog-calibration').getAttribute('data-applied')).toBe('false');
    expect(screen.getByTestId('jog-calibration').textContent).toMatch(/provisional/);
  });
});
