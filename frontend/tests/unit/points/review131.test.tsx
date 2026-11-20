/**
 * The corrections after the Phase 4 review (BOARD.md rulings 131(b), (c), (d) and 132(b); T6.24) in
 * the Points panel: the drag sentence, the dropped automatic re-plan, plans marked started, the
 * dialogs that close under their own confirm button, error messages that go with their cause, the
 * wordings and the scrolling list. Timers are fake.
 */
import { act, fireEvent, render, screen, within } from '@testing-library/react';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { ApiError, type ApiClient } from '../../../src/api/client.ts';
import type {
  Event,
  MotionState,
  Plan,
  RobotDescriptor,
  RobotState,
} from '../../../src/api/types.ts';
import { ApiProvider, LiveStoreProvider } from '../../../src/live/hooks.ts';
import type { ControlView } from '../../../src/live/store.ts';
import { HINT_OTHER_TAB } from '../../../src/panels/control/text.ts';
import { HINT_STOP_LATCHED, stateWords } from '../../../src/panels/jog/text.ts';
import { PointsPanel } from '../../../src/panels/points/PointsPanel.tsx';
import {
  CONFIRM_CONTROL_LOST,
  CONFIRM_EXPIRED,
  DRAG_ALREADY_ON,
  DRAG_TOGGLE_ON_OTHER_STATE,
  dragOtherStateWords,
  HINT_DRAG_STATE,
  HINT_NOT_AT_REST,
} from '../../../src/panels/points/text.ts';
import type { PointView } from '../../../src/panels/points/types.ts';
import { FakeLiveStore } from '../live/fakeStore.ts';
import { bootstrap, robotDescriptor, robotState } from '../live/fixtures.ts';

type Cap = RobotDescriptor['capabilities'][number];
const cap = (name: Cap['name'], phase: number): Cap => ({
  name,
  phase,
  implemented: true,
  unlocked: true,
  available: true,
  reason: null,
  message: '',
});

function robotWith(limitsConfigured = true): RobotDescriptor {
  const base = robotDescriptor('cr3', 6);
  return {
    ...base,
    joints: base.joints.map((j) => ({ ...j, limits_configured: limitsConfigured })),
    capabilities: [
      cap('monitor', 1),
      cap('power', 2),
      cap('jog', 3),
      cap('step', 3),
      cap('points', 4),
      cap('goto', 4),
      cap('drag', 4),
    ],
  };
}

const LOCK_MINE = { available: true, holder_client_id: 'c1', holder_label: 'This', since_ms: 1 };
const HOLD: ControlView = { lock: LOCK_MINE, youHold: true, code: null, message: '' };
const OTHER: ControlView = {
  lock: { available: true, holder_client_id: null, holder_label: 'Bench PC', since_ms: 1 },
  youHold: false,
  code: null,
  message: '',
};
const LATCHED = { latched: true, phase: null, cause: 'operator' } as const;

function stateOf(
  state: RobotState['state'] = 'enabled_idle',
  control: Partial<RobotState['control']> = {},
  extra: Partial<RobotState> = {},
): RobotState {
  const base = robotState('cr3', 6);
  return {
    ...base,
    state,
    control: { ...base.control, lock: LOCK_MINE, session_enabled: true, ...control },
    ...extra,
  };
}

/** The state with the feedback's drag flag and freshness set, or without feedback (`null`). */
function withFeedback(
  state: RobotState,
  patch: { fresh: boolean; drag: boolean } | null,
): RobotState {
  const f = state.feedback;
  if (f === null) throw new Error('the fixture state has feedback');
  if (patch === null) return { ...state, feedback: null };
  return {
    ...state,
    feedback: { ...f, fresh: patch.fresh, flags: { ...f.flags, drag: patch.drag } },
  };
}

const point = (id: string, name: string): PointView => ({
  point_id: id,
  robot_id: 'cr3',
  name,
  revision: 1,
  joints_deg: [11, 22, 33, 44, 55, 66],
  pose: [1, 2, 3, 4, 5, 6],
  user_index: 0,
  tool_index: 0,
  user_frame: [0, 0, 0, 0, 0, 0],
  tool_frame: [0, 0, 0, 0, 0, 0],
  created_utc: '2026-11-19T10:00:00Z',
  updated_utc: '2026-11-19T10:00:00Z',
  frames_match: true,
  inside_limits: true,
});
const HERE = point('p1', 'Here');
const AWAY = point('p2', 'Away');

const plan = (extra: Partial<Plan> = {}): Plan => ({
  plan_id: 'plan1',
  robot_id: 'cr3',
  kind: 'goto_joint',
  request: { kind: 'goto_point', point_id: 'p2', path: 'joint' },
  status: 'ready',
  run_mode: 'hold',
  progress: 1,
  expires_in_s: 60,
  summary: {
    samples: 100,
    duration_s: 4.2,
    tool_travel_mm: 312.5,
    tool_speed_mm_s: 80,
    joint_travel_deg: [1, 30.25, 2, 3, 4, 5],
    start_joints_deg: [10, 20, 30, 40, 50, 60],
    end_joints_deg: [11, 22, 33, 44, 55, 66],
    end_pose: [1, 2, 3, 4, 5, 6],
  },
  refusal: null,
  void_reason: null,
  ...extra,
});

interface Recorded {
  method: string;
  path: string;
  body: unknown;
}
type Handler = (body: unknown) => unknown;

function recordingApi(handlers: Record<string, Handler>): ApiClient & { sent: Recorded[] } {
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

const POINTS = '/robots/cr3/points';
const PLANS = '/robots/cr3/plans';
const CONFIRMATIONS = '/robots/cr3/confirmations';

interface MountOptions {
  robot?: RobotDescriptor;
  state?: RobotState;
  view?: ControlView | null;
  points?: PointView[];
  handlers?: Record<string, Handler>;
  heartbeat?: { interval: number; timeout: number };
}

async function flush(ms = 0): Promise<void> {
  await act(async () => {
    await vi.advanceTimersByTimeAsync(ms);
  });
}

async function mount(options: MountOptions = {}): Promise<{
  store: FakeLiveStore;
  api: ReturnType<typeof recordingApi>;
  unmount: () => void;
}> {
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
  const api = recordingApi({
    [`GET ${POINTS}`]: () => options.points ?? [HERE, AWAY],
    ...options.handlers,
  });
  const rendered = render(
    <ApiProvider api={api}>
      <LiveStoreProvider store={store}>
        <PointsPanel robot={robot} />
      </LiveStoreProvider>
    </ApiProvider>,
  );
  await flush();
  return { store, api, unmount: rendered.unmount };
}

async function withReadyPlan(
  options: MountOptions = {},
): Promise<Awaited<ReturnType<typeof mount>>> {
  const mounted = await mount({
    ...options,
    handlers: {
      [`POST ${PLANS}`]: () => plan(),
      [`DELETE ${PLANS}/plan1`]: () => undefined,
      ...options.handlers,
    },
  });
  fireEvent.click(within(row('p2')).getByTestId('point-plan-joint'));
  await flush();
  return mounted;
}

const btn = (id: string): HTMLButtonElement => screen.getByTestId<HTMLButtonElement>(id);
const q = (id: string): HTMLElement | null => screen.queryByTestId(id);
const dialogButton = (name: string): HTMLButtonElement =>
  within(screen.getByTestId('confirm-dialog')).getByRole<HTMLButtonElement>('button', { name });
const row = (id: string): HTMLElement => {
  const found = screen
    .getAllByTestId('point-item')
    .find((r) => r.getAttribute('data-point-id') === id);
  if (found === undefined) throw new Error(`no row ${id}`);
  return found;
};

function mouseClick(element: HTMLElement): void {
  fireEvent.pointerDown(element, { pointerId: 1, isPrimary: true, button: 0, buttons: 1 });
  fireEvent.pointerUp(element, { pointerId: 1, isPrimary: true, button: 0, buttons: 0 });
  fireEvent.click(element);
}
const pressDown = (element: HTMLElement): void => {
  fireEvent.pointerDown(element, { pointerId: 1, isPrimary: true, button: 0, buttons: 1 });
};

function pressHold(testId: string): void {
  fireEvent.pointerDown(btn(testId), {
    pointerId: 1,
    isPrimary: true,
    button: 0,
    buttons: 1,
    pointerType: 'mouse',
    clientX: 10,
    clientY: 10,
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

function motionState(extra: Partial<MotionState>): MotionState {
  return {
    type: 'motion_state',
    robot_id: 'cr3',
    motion_id: 'm1',
    status: 'started',
    code: null,
    end_reason: null,
    message: '',
    details: null,
    ...extra,
  };
}
let seq = 500;
function event(kind: 'point' | 'plan', data: Record<string, unknown>): Event {
  seq += 1;
  return {
    seq,
    t_ms: seq,
    utc: '2026-11-19T10:00:00Z',
    robot_id: 'cr3',
    level: 'info',
    kind,
    message: kind,
    data,
  } as unknown as Event;
}
function pushEvents(store: FakeLiveStore, ...more: Event[]): void {
  act(() => {
    store.setEvents([...store.events, ...more]);
  });
}

function setVisibility(state: DocumentVisibilityState): void {
  Object.defineProperty(document, 'visibilityState', { configurable: true, get: () => state });
  Object.defineProperty(document, 'hidden', { configurable: true, get: () => state === 'hidden' });
}
beforeEach(() => {
  vi.useFakeTimers({
    toFake: ['setTimeout', 'clearTimeout', 'setInterval', 'clearInterval', 'Date', 'performance'],
  });
  setVisibility('visible');
});
afterEach(() => {
  vi.useRealTimers();
});

const SUFFIX = ' The mouse or touch operates this control. Keys do not.';

describe('the drag sentence (ruling 131(b))', () => {
  const STATES: [RobotState['state'], Partial<RobotState['control']>][] = [
    ['stop_latched', { stop: LATCHED }],
    ['error', {}],
    ['external_control', {}],
    ['disabled', { session_enabled: false }],
    ['disconnected', {}],
    ['drag', {}],
  ];
  const FEEDBACK: [string, { fresh: boolean; drag: boolean } | null, string][] = [
    ['the flag on and fresh', { fresh: true, drag: true }, 'Drag mode is on.'],
    ['the flag off and fresh', { fresh: true, drag: false }, 'Drag mode is off.'],
    [
      'the flag off and not fresh',
      { fresh: false, drag: false },
      'Drag mode: unknown (no fresh data).',
    ],
    ['no feedback', null, 'Drag mode: unknown (no fresh data).'],
  ];
  const cases = STATES.flatMap(([state, control]) =>
    FEEDBACK.map(([label, patch, words]) => ({ state, control, label, patch, words })),
  );

  it.each(cases)('$state with $label says "$words"', async ({ state, control, patch, words }) => {
    await mount({ state: withFeedback(stateOf(state, control), patch) });
    expect(screen.getByTestId('drag-state').textContent).toBe(`${words}${SUFFIX}`);
    // `data-on` follows the state, not the sentence.
    expect(btn('drag-toggle').getAttribute('data-on')).toBe(String(state === 'drag'));
    // The label: off in `drag`; "Drag mode is on" (disabled) when the flag is on in another state
    // (ruling 136(e)); otherwise the offer.
    const flagOn = patch?.drag === true;
    if (state === 'drag') expect(btn('drag-toggle').textContent).toBe('Turn drag mode off');
    else if (flagOn) {
      expect(btn('drag-toggle').textContent).toBe(DRAG_TOGGLE_ON_OTHER_STATE);
      expect(btn('drag-toggle').textContent).toBe('Drag mode is on');
      expect(btn('drag-toggle').disabled).toBe(true);
    } else expect(btn('drag-toggle').textContent).toBe('Turn drag mode on');
  });

  it('says the flag is on even when the feedback is not fresh', async () => {
    // Ruling 131(b): "on whenever the flag is on"; "unknown" is for a flag not known to be off.
    await mount({
      state: withFeedback(stateOf('stop_latched', { stop: LATCHED }), { fresh: false, drag: true }),
    });
    expect(screen.getByTestId('drag-state').textContent).toBe(`Drag mode is on.${SUFFIX}`);
  });

  it('follows a change of the flag under a latched Stop', async () => {
    const latched = stateOf('stop_latched', { stop: LATCHED });
    const { store } = await mount({ state: withFeedback(latched, { fresh: true, drag: true }) });
    expect(screen.getByTestId('drag-state').textContent).toContain('Drag mode is on.');
    act(() => {
      store.pushState(withFeedback(latched, { fresh: true, drag: false }));
    });
    await flush(300);
    expect(screen.getByTestId('drag-state').textContent).toContain('Drag mode is off.');
    act(() => {
      store.pushState(withFeedback(latched, null));
    });
    await flush(300);
    expect(screen.getByTestId('drag-state').textContent).toContain('unknown (no fresh data)');
  });
});

describe('no automatic re-plan after a state that ended the go-to some other way (R4C-N3)', () => {
  const planPosts = (api: { sent: Recorded[] }): number =>
    api.sent.filter((s) => s.method === 'POST' && s.path === PLANS).length;

  /** A short release while the arm is not at rest, so the automatic request waits. */
  async function releasedShort(): Promise<Awaited<ReturnType<typeof mount>>> {
    const mounted = await withReadyPlan();
    pressHold('goto-run');
    act(() => {
      mounted.store.pushState(stateOf('streaming', { at_rest: false }));
    });
    await flush(300);
    act(() => {
      window.dispatchEvent(pointer('pointerup', { buttons: 0 }));
      mounted.store.pushMotionState(motionState({ status: 'ended', end_reason: 'released' }));
    });
    await flush(50);
    expect(planPosts(mounted.api)).toBe(1);
    return mounted;
  }

  it('control: without such a state it asks once, and the button reads Hold to continue', async () => {
    const { store, api } = await releasedShort();
    act(() => {
      store.pushState(stateOf());
    });
    await flush(300);
    expect(planPosts(api)).toBe(2);
    expect(btn('goto-run').textContent).toContain('Hold to continue');
  });

  it.each([
    ['stop_latched', { stop: LATCHED }],
    ['error', {}],
    ['disabled', { session_enabled: false }],
    ['disconnected', {}],
    ['drag', {}],
    ['external_control', {}],
    ['paused', {}],
    ['powered_off', {}],
  ] as const)('%s, then enabled_idle: asks for nothing', async (state, control) => {
    const { store, api } = await releasedShort();
    act(() => {
      store.pushState(stateOf(state, control));
    });
    await flush(300);
    act(() => {
      store.pushState(stateOf());
    });
    await flush(1000);
    expect(planPosts(api)).toBe(1);
    expect(btn('goto-run').textContent).not.toContain('Hold to continue');
    expect(store.motionCalls.filter((c) => c.startsWith('motion_start'))).toHaveLength(1);
    await flush(5000);
    expect(planPosts(api)).toBe(1);
  });
});

describe('the automatic re-plan is kept through the motion it waits for (ruling 138(c))', () => {
  it.each(['streaming', 'queue_move'] as const)(
    'after %s the re-plan is asked once, when the state is enabled_idle again',
    async (state) => {
      const mounted = await withReadyPlan();
      pressHold('goto-run');
      act(() => {
        mounted.store.pushState(stateOf('streaming', { at_rest: false }));
      });
      await flush(300);
      act(() => {
        window.dispatchEvent(pointer('pointerup', { buttons: 0 }));
        mounted.store.pushMotionState(motionState({ status: 'ended', end_reason: 'released' }));
      });
      await flush(50);
      act(() => {
        mounted.store.pushState(stateOf(state, { at_rest: false }));
      });
      await flush(1000);
      const posts = (): number =>
        mounted.api.sent.filter((r) => r.method === 'POST' && r.path === PLANS).length;
      expect(posts()).toBe(1);
      act(() => {
        mounted.store.pushState(stateOf());
      });
      await flush(300);
      expect(posts()).toBe(2);
      await flush(5000);
      expect(posts()).toBe(2);
      expect(btn('goto-run').textContent).toContain('Hold to continue');
    },
  );
});

describe('a plan is marked started only when the start was sent (R4C-N4)', () => {
  it('when the start sends nothing, a later replacement still deletes the plan', async () => {
    const { store, api } = await withReadyPlan();
    store.motionSendable = false;
    pressHold('goto-run');
    act(() => {
      window.dispatchEvent(pointer('pointerup', { buttons: 0 }));
    });
    await flush(300);
    expect(store.motionCalls).toEqual([]);
    fireEvent.click(within(row('p2')).getByTestId('point-plan-linear'));
    await flush();
    expect(api.sent.filter((s) => s.method === 'DELETE')).toEqual([
      { method: 'DELETE', path: `${PLANS}/plan1`, body: undefined },
    ]);
  });

  it('when the start was sent, the replacement does not delete the used plan', async () => {
    const { api } = await withReadyPlan();
    pressHold('goto-run');
    act(() => {
      window.dispatchEvent(pointer('pointerup', { buttons: 0 }));
    });
    await flush(300);
    fireEvent.click(within(row('p2')).getByTestId('point-plan-linear'));
    await flush();
    expect(api.sent.filter((s) => s.method === 'DELETE')).toEqual([]);
  });
});

describe('a dialog whose action is no longer possible stays (ruling 136(d), 138(c))', () => {
  let tokens = 0;
  const dragHandlers = (expires: number): Record<string, Handler> => ({
    [`POST ${CONFIRMATIONS}`]: () => {
      tokens += 1;
      return {
        action: 'drag_start',
        expires_in_s: expires,
        message: 'Turn on drag mode?',
        token: `tok${String(tokens)}`,
      };
    },
    'POST /robots/cr3/drag/start': () => ({ operation_id: 'o1' }),
    [`POST ${POINTS}`]: () => point('p9', 'New'),
    [`PATCH ${POINTS}/p2`]: () => AWAY,
    [`DELETE ${POINTS}/p2`]: () => undefined,
  });

  async function dragDialog(expires = 30): Promise<Awaited<ReturnType<typeof mount>>> {
    const mounted = await mount({ handlers: dragHandlers(expires) });
    mouseClick(btn('drag-toggle'));
    await flush();
    expect(q('confirm-drag')).not.toBeNull();
    return mounted;
  }

  /** The dialog is still there, with its backdrop, and its confirm button says why it is off. */
  function expectStays(testId: string, reason: string, confirmName: string): void {
    expect(q('confirm-dialog')).not.toBeNull();
    expect(q(testId)).not.toBeNull();
    expect(document.querySelector('.confirm-dialog__backdrop')).not.toBeNull();
    expect(dialogButton(confirmName).disabled).toBe(true);
    const alert = within(screen.getByTestId('confirm-dialog')).getByTestId('confirm-unavailable');
    expect(alert.getAttribute('role')).toBe('alert');
    expect(alert.textContent).toBe(reason);
    expect(dialogButton('Cancel').disabled).toBe(false);
  }
  function expectEnabled(confirmName: string): void {
    expect(q('confirm-unavailable')).toBeNull();
    expect(dialogButton(confirmName).disabled).toBe(false);
  }
  const restore = (s: FakeLiveStore): void => {
    s.pushState(stateOf());
    s.setControl('cr3', HOLD);
  };

  it('the words of the product are the words of the ruling', () => {
    expect(CONFIRM_EXPIRED).toBe('The confirmation has expired. Cancel and ask again.');
    expect(DRAG_ALREADY_ON).toBe('Drag mode is already on.');
    expect(CONFIRM_CONTROL_LOST).toBe('This tab no longer holds control.');
    expect(HINT_STOP_LATCHED).toBe('Stop is set. Clear Stop before moving the arm.');
  });

  const DRAG_REASONS: [string, (s: FakeLiveStore) => void, string][] = [
    [
      'Stop is latched',
      (s) => {
        s.pushState(stateOf('stop_latched', { stop: LATCHED }));
      },
      HINT_STOP_LATCHED,
    ],
    [
      'the state no longer allows drag mode',
      (s) => {
        s.pushState(stateOf('error'));
      },
      `The robot is ${stateWords('error')}. ${HINT_DRAG_STATE}`,
    ],
    [
      'the arm is no longer at rest',
      (s) => {
        s.pushState(stateOf('enabled_idle', { at_rest: false }));
      },
      HINT_NOT_AT_REST,
    ],
    [
      'control is lost',
      (s) => {
        s.setControl('cr3', OTHER);
      },
      HINT_OTHER_TAB,
    ],
    [
      'drag mode is already on (the state)',
      (s) => {
        s.pushState(stateOf('drag'));
      },
      DRAG_ALREADY_ON,
    ],
    [
      'drag mode is already on (the flag, under a latched Stop)',
      (s) => {
        s.pushState(
          withFeedback(stateOf('stop_latched', { stop: LATCHED }), { fresh: true, drag: true }),
        );
      },
      DRAG_ALREADY_ON,
    ],
  ];

  it.each(DRAG_REASONS)(
    'the drag dialog stays when %s: the confirm is off, nothing is sent, Cancel closes',
    async (_l, trigger, reason) => {
      const { store, api } = await dragDialog();
      const confirmButton = dialogButton('Turn on drag mode');
      pressDown(confirmButton); // the press is already under way
      act(() => {
        trigger(store);
      });
      await flush(300);
      expectStays('confirm-drag', reason, 'Turn on drag mode');
      fireEvent.pointerUp(confirmButton, { pointerId: 1, isPrimary: true, button: 0 });
      fireEvent.click(confirmButton);
      mouseClick(dialogButton('Turn on drag mode'));
      await flush(100);
      expect(api.sent.map((s) => s.path)).toEqual([CONFIRMATIONS]);
      expectStays('confirm-drag', reason, 'Turn on drag mode');
      fireEvent.click(dialogButton('Cancel'));
      await flush();
      expect(q('confirm-dialog')).toBeNull();
      expect(api.sent.map((s) => s.path)).toEqual([CONFIRMATIONS]);
    },
  );

  it.each(DRAG_REASONS)(
    'the drag dialog: when %s goes away again the confirm works at once (token not expired)',
    async (_l, trigger) => {
      const { store, api } = await dragDialog();
      act(() => {
        trigger(store);
      });
      await flush(300);
      expect(dialogButton('Turn on drag mode').disabled).toBe(true);
      act(() => {
        restore(store);
      });
      await flush(300);
      expectEnabled('Turn on drag mode');
      mouseClick(dialogButton('Turn on drag mode'));
      await flush();
      expect(api.sent.filter((s) => s.path === '/robots/cr3/drag/start')).toEqual([
        {
          method: 'POST',
          path: '/robots/cr3/drag/start',
          body: { confirm_token: `tok${String(tokens)}` },
        },
      ]);
      expect(q('confirm-dialog')).toBeNull();
    },
  );

  it('Escape closes a dialog that stays, and sends nothing', async () => {
    const { store, api } = await dragDialog();
    act(() => {
      store.pushState(stateOf('stop_latched', { stop: LATCHED }));
    });
    await flush(300);
    expect(q('confirm-dialog')).not.toBeNull();
    fireEvent.keyDown(window, { key: 'Escape' });
    await flush();
    expect(q('confirm-dialog')).toBeNull();
    expect(api.sent.map((s) => s.path)).toEqual([CONFIRMATIONS]);
  });

  it('a key on the disabled confirm button sends nothing either', async () => {
    const { store, api } = await dragDialog();
    act(() => {
      store.pushState(stateOf('stop_latched', { stop: LATCHED }));
    });
    await flush(300);
    const confirmButton = dialogButton('Turn on drag mode');
    fireEvent.keyDown(confirmButton, { key: 'Enter' });
    fireEvent.keyDown(confirmButton, { key: ' ' });
    fireEvent.click(confirmButton);
    await flush(100);
    expect(api.sent.map((s) => s.path)).toEqual([CONFIRMATIONS]);
  });

  it('the drag dialog at the server expires_in_s (5 s): it stays, says expired, sends nothing', async () => {
    const { api } = await dragDialog(5);
    await flush(4800);
    expectEnabled('Turn on drag mode');
    await flush(400);
    expectStays('confirm-drag', CONFIRM_EXPIRED, 'Turn on drag mode');
    mouseClick(dialogButton('Turn on drag mode'));
    await flush(30_000);
    expectStays('confirm-drag', CONFIRM_EXPIRED, 'Turn on drag mode');
    expect(api.sent.map((s) => s.path)).toEqual([CONFIRMATIONS]);
  });

  it('a press under way at the moment of expiry sends nothing', async () => {
    const { api } = await dragDialog(5);
    await flush(4900);
    const confirmButton = dialogButton('Turn on drag mode');
    pressDown(confirmButton);
    await flush(300);
    fireEvent.pointerUp(confirmButton, { pointerId: 1, isPrimary: true, button: 0 });
    fireEvent.click(confirmButton);
    await flush(100);
    expect(api.sent.map((s) => s.path)).toEqual([CONFIRMATIONS]);
  });

  it('expiry is not undone when the other reason goes away: the confirm stays off', async () => {
    const { store, api } = await dragDialog(5);
    act(() => {
      store.pushState(stateOf('stop_latched', { stop: LATCHED }));
    });
    await flush(5500);
    // Both reasons stand: the dialog names the expiry (the one that cannot go away).
    expectStays('confirm-drag', CONFIRM_EXPIRED, 'Turn on drag mode');
    act(() => {
      restore(store);
    });
    await flush(300);
    expectStays('confirm-drag', CONFIRM_EXPIRED, 'Turn on drag mode');
    mouseClick(dialogButton('Turn on drag mode'));
    await flush(100);
    expect(api.sent.map((s) => s.path)).toEqual([CONFIRMATIONS]);
  });

  it('the drag dialog stays enabled at 20 s when the server said 30 s, expires at 30', async () => {
    await dragDialog(30);
    await flush(20_000);
    expectEnabled('Turn on drag mode');
    await flush(10_500);
    expectStays('confirm-drag', CONFIRM_EXPIRED, 'Turn on drag mode');
  });

  it('a new confirmation asked after Cancel works and has its own count', async () => {
    const { api } = await dragDialog(5);
    await flush(5100);
    fireEvent.click(dialogButton('Cancel'));
    await flush();
    expect(q('confirm-dialog')).toBeNull();
    mouseClick(btn('drag-toggle'));
    await flush();
    expectEnabled('Turn on drag mode');
    await flush(4000);
    expectEnabled('Turn on drag mode');
    mouseClick(dialogButton('Turn on drag mode'));
    await flush();
    expect(api.sent.filter((s) => s.path === '/robots/cr3/drag/start')).toHaveLength(1);
    expect(q('confirm-dialog')).toBeNull();
  });

  /** The four dialogs without a token, opened. */
  const OPENERS: [string, string, () => void][] = [
    [
      'save',
      'confirm-point-save',
      () => {
        fireEvent.change(btn('point-name'), { target: { value: 'New' } });
        fireEvent.click(btn('point-save'));
      },
    ],
    [
      'rename',
      'confirm-point-rename',
      () => {
        fireEvent.click(within(row('p2')).getByTestId('point-rename'));
        fireEvent.change(screen.getByTestId('point-rename-input'), { target: { value: 'Other' } });
      },
    ],
    [
      're-teach',
      'confirm-point-reteach',
      () => {
        fireEvent.click(within(row('p2')).getByTestId('point-reteach'));
      },
    ],
    [
      'delete',
      'confirm-point-delete',
      () => {
        fireEvent.click(within(row('p2')).getByTestId('point-delete'));
      },
    ],
  ];
  const LABELS: Record<string, string> = {
    save: 'Save point',
    rename: 'Rename',
    're-teach': 'Re-teach',
    delete: 'Delete point',
  };
  const PLAIN_REASONS: [string, (s: FakeLiveStore) => void, string][] = [
    [
      'Stop is latched',
      (s) => {
        s.pushState(stateOf('stop_latched', { stop: LATCHED }));
      },
      HINT_STOP_LATCHED,
    ],
    [
      'control is lost',
      (s) => {
        s.setControl('cr3', OTHER);
      },
      HINT_OTHER_TAB,
    ],
  ];

  for (const [dialog, testId, open] of OPENERS) {
    const label = LABELS[dialog] ?? '';
    it.each(PLAIN_REASONS)(
      `the ${dialog} dialog stays when %s: the confirm is off, nothing is sent, Cancel closes`,
      async (_l, trigger, reason) => {
        const { store, api } = await mount({ handlers: dragHandlers(30) });
        open();
        expect(q(testId)).not.toBeNull();
        const confirmButton = dialogButton(label);
        pressDown(confirmButton);
        act(() => {
          trigger(store);
        });
        await flush(300);
        expectStays(testId, reason, label);
        fireEvent.pointerUp(confirmButton, { pointerId: 1, isPrimary: true, button: 0 });
        fireEvent.click(confirmButton);
        mouseClick(dialogButton(label));
        await flush(100);
        expect(api.sent).toEqual([]);
        expectStays(testId, reason, label);
        fireEvent.click(dialogButton('Cancel'));
        await flush();
        expect(q('confirm-dialog')).toBeNull();
        expect(api.sent).toEqual([]);
      },
    );

    it(`the ${dialog} dialog: Stop cleared again enables the confirm, and it sends`, async () => {
      const { store, api } = await mount({ handlers: dragHandlers(30) });
      open();
      act(() => {
        store.pushState(stateOf('stop_latched', { stop: LATCHED }));
      });
      await flush(300);
      expect(dialogButton(label).disabled).toBe(true);
      act(() => {
        restore(store);
      });
      await flush(300);
      expectEnabled(label);
      mouseClick(dialogButton(label));
      await flush();
      expect(api.sent).toHaveLength(1);
      expect(q('confirm-dialog')).toBeNull();
    });
  }

  // Ruling 136(d): the save and re-teach dialogs no longer judge "at rest"; the server decides.
  it.each([
    ['save', 'POST', POINTS],
    ['re-teach', 'PATCH', `${POINTS}/p2`],
  ] as const)(
    'the %s dialog with the arm not at rest stays enabled, sends, and shows the refusal',
    async (dialog, method, path) => {
      const refusal = 'The arm is not at rest (the server).';
      const { store, api } = await mount({
        handlers: {
          [`${method} ${path}`]: () => {
            throw new ApiError(409, {
              code: 'state_refused',
              message: refusal,
              robot_id: 'cr3',
              details: {},
            });
          },
        },
      });
      const [, testId, open] = OPENERS.find(([n]) => n === dialog) ?? [];
      open?.();
      expect(q(testId ?? '')).not.toBeNull();
      act(() => {
        store.pushState(stateOf('enabled_idle', { at_rest: false }));
      });
      await flush(300);
      expect(q(testId ?? '')).not.toBeNull();
      expectEnabled(LABELS[dialog] ?? '');
      mouseClick(dialogButton(LABELS[dialog] ?? ''));
      await flush();
      expect(api.sent.map((s) => `${s.method} ${s.path}`)).toEqual([`${method} ${path}`]);
      expect(screen.getByTestId('point-error').textContent).toBe(refusal);
    },
  );
});

describe('error messages go with their cause (R4C-N6)', () => {
  const refuse =
    (message: string): Handler =>
    () => {
      throw new ApiError(409, { code: 'state_refused', message, robot_id: 'cr3', details: {} });
    };

  it('drag-error goes when the state changes, not when time passes', async () => {
    const { store } = await mount({
      handlers: { [`POST ${CONFIRMATIONS}`]: refuse('Refused A.') },
    });
    mouseClick(btn('drag-toggle'));
    await flush();
    expect(screen.getByTestId('drag-error').textContent).toBe('Refused A.');
    await flush(120_000);
    expect(screen.getByTestId('drag-error').textContent).toBe('Refused A.');
    // The same state again (a new packet) is not a change.
    act(() => {
      store.pushState(stateOf());
    });
    await flush(1000);
    expect(q('drag-error')).not.toBeNull();
    act(() => {
      store.pushState(stateOf('error'));
    });
    await flush(300);
    expect(q('drag-error')).toBeNull();
  });

  it('drag-error goes when drag mode itself changes', async () => {
    const { store } = await mount({
      handlers: { [`POST ${CONFIRMATIONS}`]: refuse('Refused B.') },
    });
    mouseClick(btn('drag-toggle'));
    await flush();
    expect(q('drag-error')).not.toBeNull();
    act(() => {
      store.pushState(withFeedback(stateOf(), { fresh: true, drag: true }));
    });
    await flush(300);
    expect(q('drag-error')).toBeNull();
  });

  it('point-error goes when the list is read again, not when time passes', async () => {
    const { store } = await mount({ handlers: { [`POST ${POINTS}`]: refuse('Not saved.') } });
    fireEvent.change(btn('point-name'), { target: { value: 'Dup' } });
    fireEvent.click(btn('point-save'));
    fireEvent.click(dialogButton('Save point'));
    await flush();
    expect(screen.getByTestId('point-error').textContent).toBe('Not saved.');
    await flush(120_000);
    expect(q('point-error')).not.toBeNull();
    pushEvents(store, event('point', { what: 'saved', point_id: 'p2', name: 'Away', revision: 2 }));
    await flush(50);
    expect(q('point-error')).toBeNull();
  });
});

describe('the wordings of ruling 132(b), where they are shown', () => {
  it('joint limits not configured, in the Points panel', async () => {
    await mount({ robot: robotWith(false) });
    const hints = screen.getAllByTestId('points-hint').map((e) => e.textContent);
    expect(hints).toContain(
      'Joint limits are not configured. Enter them in the Joint limits section of the Jog and steps panel and restart the dashboard.',
    );
    expect(screen.getByTestId('drag-hint').textContent).toBe(
      'Joint limits are not configured. Enter them in the Joint limits section of the Jog and steps panel and restart the dashboard.',
    );
  });

  it('a heartbeat timeout that is not longer than the interval, under the go-to', async () => {
    await withReadyPlan({ heartbeat: { interval: 100, timeout: 100 } });
    expect(screen.getByTestId('goto-hint').textContent).toBe(
      'The server reports a heartbeat timeout that is not longer than the heartbeat interval. Going to a point is unavailable.',
    );
    expect(btn('goto-run')).toHaveProperty('disabled', true);
  });

  it('a void plan reads "The plan is no longer valid: {reason}. Ask for a new one." on the card', async () => {
    const { store } = await withReadyPlan();
    pushEvents(store, event('plan', { plan: plan({ status: 'void', void_reason: 'arm_moved' }) }));
    await flush(50);
    expect(screen.getByTestId('goto-refusal').textContent).toBe(
      'The plan is no longer valid: the arm moved after this path was checked. Ask for a new one.',
    );
  });
});

describe('the list of points (ruling 131(c))', () => {
  const FIFTY = Array.from({ length: 50 }, (_, i) => point(`q${String(i)}`, `Point ${String(i)}`));

  it('with 50 points the list element has the scrolling class and takes the keyboard', async () => {
    await mount({ points: FIFTY });
    const list = screen.getByTestId('point-list');
    expect(list.classList.contains('points-list')).toBe(true);
    expect(list.getAttribute('tabindex')).toBe('0');
    expect(screen.getAllByTestId('point-item')).toHaveLength(50);
    // The go-to and drag sections are after the list in the same panel, not inside it.
    expect(list.contains(screen.getByTestId('goto-section'))).toBe(false);
    expect(list.contains(screen.getByTestId('drag-section'))).toBe(false);
  });

  it('marks the planned row with data-planned, and only that one', async () => {
    await mount({
      points: FIFTY,
      handlers: {
        [`POST ${PLANS}`]: () =>
          plan({ request: { kind: 'goto_point', point_id: 'q49', path: 'joint' } }),
      },
    });
    expect(document.querySelectorAll('[data-planned="true"]')).toHaveLength(0);
    fireEvent.click(within(row('q49')).getByTestId('point-plan-joint'));
    await flush();
    const planned = document.querySelectorAll('[data-planned="true"]');
    expect(planned).toHaveLength(1);
    expect(planned[0]?.getAttribute('data-point-id')).toBe('q49');
  });
});

describe('the drag alert (ruling 136(e), 138(c))', () => {
  const FLAG_STATES: [RobotState['state'], string, Partial<RobotState['control']>][] = [
    ['stop_latched', 'stop latched', { stop: LATCHED }],
    ['error', 'error', {}],
    ['disabled', 'disabled', { session_enabled: false }],
    ['disconnected', 'disconnected', {}],
    ['external_control', 'external control', {}],
  ];
  const ALERT = (words: string): string =>
    `Drag mode is on while the robot is ${words}: keep a hand on the arm. If it does not turn off, use the physical E-stop.`;
  const ON = { fresh: true, drag: true };

  it.each(FLAG_STATES)(
    '%s with the flag on: the alert, the toggle off and labelled, no ordinary hint',
    async (state, words, control) => {
      await mount({
        state: withFeedback(stateOf(state, control, { reason: 'external_motion' }), ON),
      });
      expect(screen.getByTestId('drag-other-state').textContent).toBe(ALERT(words));
      expect(dragOtherStateWords(words)).toBe(ALERT(words));
      expect(screen.getByTestId('drag-other-state').getAttribute('role')).toBe('alert');
      const toggle = btn('drag-toggle');
      expect(toggle.disabled).toBe(true);
      expect(toggle.textContent).toBe('Drag mode is on');
      expect(toggle.getAttribute('aria-pressed')).toBe('true');
      expect(toggle.getAttribute('data-on')).toBe('false'); // follows the state
      expect(q('drag-hint')).toBeNull(); // the state's ordinary hint is not shown
      expect(q('drag-note')).toBeNull();
      expect(screen.getByTestId('drag-state').textContent).toContain('Drag mode is on.');
    },
  );

  it.each(FLAG_STATES)(
    '%s with the flag on and stale data: the alert still',
    async (state, words, control) => {
      const { store } = await mount({
        state: withFeedback(stateOf(state, control, { reason: 'external_motion' }), {
          fresh: false,
          drag: true,
        }),
      });
      expect(screen.getByTestId('drag-other-state').textContent).toBe(ALERT(words));
      expect(screen.getByTestId('drag-state').textContent).toContain('Drag mode is on.');
      act(() => {
        store.setStale('cr3', true);
      });
      await flush(300);
      expect(screen.getByTestId('drag-other-state').textContent).toBe(ALERT(words));
      expect(screen.getByTestId('drag-state').textContent).toContain('Drag mode is on.');
      expect(btn('drag-toggle').textContent).toBe('Drag mode is on');
    },
  );

  it.each(FLAG_STATES)(
    '%s with the flag off: no alert, the offer, the hint',
    async (state, _w, control) => {
      await mount({
        state: withFeedback(stateOf(state, control, { reason: 'external_motion' }), {
          fresh: true,
          drag: false,
        }),
      });
      expect(q('drag-other-state')).toBeNull();
      expect(btn('drag-toggle').textContent).toBe('Turn drag mode on');
      expect(btn('drag-toggle').getAttribute('aria-pressed')).toBe('false');
      expect(q('drag-hint')).not.toBeNull();
    },
  );

  it('in drag: no alert, the ordinary note, the toggle offers to turn it off', async () => {
    await mount({ state: withFeedback(stateOf('drag'), ON) });
    expect(q('drag-other-state')).toBeNull();
    expect(q('drag-note')).not.toBeNull();
    expect(btn('drag-toggle').textContent).toBe('Turn drag mode off');
    expect(btn('drag-toggle').disabled).toBe(false);
  });

  it.each(['drag_started_elsewhere', 'drag_started_during_session'])(
    'drag started elsewhere (%s): its own sentence, no alert',
    async (reason) => {
      await mount({ state: withFeedback(stateOf('external_control', {}, { reason }), ON) });
      expect(q('drag-foreign')).not.toBeNull();
      expect(q('drag-other-state')).toBeNull();
      expect(screen.getByTestId('drag-state').textContent).toContain('Drag mode is on.');
    },
  );

  it('the alert goes when the flag goes, and comes back with it', async () => {
    const latched = stateOf('stop_latched', { stop: LATCHED });
    const { store } = await mount({ state: withFeedback(latched, ON) });
    expect(q('drag-other-state')).not.toBeNull();
    act(() => {
      store.pushState(withFeedback(latched, { fresh: true, drag: false }));
    });
    await flush(300);
    expect(q('drag-other-state')).toBeNull();
    act(() => {
      store.pushState(withFeedback(latched, ON));
    });
    await flush(300);
    expect(q('drag-other-state')).not.toBeNull();
  });

  it('"Drag mode is off." needs fresh feedback AND current page data', async () => {
    const idle = withFeedback(stateOf(), { fresh: true, drag: false });
    const { store } = await mount({ state: idle });
    expect(screen.getByTestId('drag-state').textContent).toBe(`Drag mode is off.${SUFFIX}`);
    // The connection is lost after a fresh "off": the feedback flag still says off, the page is stale.
    act(() => {
      store.setStale('cr3', true);
    });
    await flush(300);
    expect(screen.getByTestId('drag-state').textContent).toBe(
      `Drag mode: unknown (no fresh data).${SUFFIX}`,
    );
    act(() => {
      store.setStale('cr3', false);
    });
    await flush(300);
    expect(screen.getByTestId('drag-state').textContent).toBe(`Drag mode is off.${SUFFIX}`);
  });
});

describe('the list of points is read again only for a real change of a frame (ruling 138(c))', () => {
  const FRAME_TOL = 0.001;
  const withFrames = (
    user: number[],
    tool: number[] = [0, 0, 0, 0, 0, 0],
    userIndex = 0,
  ): RobotState => {
    const base = stateOf();
    const f = base.feedback;
    if (f === null) throw new Error('feedback');
    return {
      ...base,
      feedback: { ...f, user_index: userIndex, user_frame: user, tool_frame: tool },
    };
  };

  async function mountCounting(first: RobotState): Promise<{
    store: FakeLiveStore;
    reads: () => number;
  }> {
    let n = 0;
    const mounted = await mount({
      state: first,
      handlers: {
        [`GET ${POINTS}`]: () => {
          n += 1;
          return [HERE, AWAY];
        },
        [`POST ${POINTS}`]: () => {
          throw new ApiError(409, {
            code: 'state_refused',
            message: 'Not saved.',
            robot_id: 'cr3',
            details: {},
          });
        },
      },
    });
    return { store: mounted.store, reads: () => n };
  }
  const r6 = (v: number): number => Math.round(v * 1e6) / 1e6;

  it('values that jitter within 0.001 of the last read never read again', async () => {
    const { store, reads } = await mountCounting(withFrames([10, 20, 30, 0, 0, 0]));
    expect(reads()).toBe(1);
    for (const d of [0.0004, -0.0004, 0.0009, -0.0009, 0.0002, 0]) {
      act(() => {
        store.pushState(withFrames([10 + d, 20 - d, 30 + d, d, -d, d]));
      });
      await flush(300);
    }
    expect(reads()).toBe(1);
  });

  it('a walk of small steps reads exactly when the distance from the last READ definition exceeds 0.001', async () => {
    const start = [100, 200, 300, 10, 20, 30];
    const { store, reads } = await mountCounting(withFrames(start));
    let seed = 12345;
    const rand = (): number => {
      seed = (seed * 1103515245 + 12345) % 2147483648;
      return seed / 2147483648;
    };
    let lastRead = start.map(r6);
    let value = [...start];
    let expected = 1;
    for (let i = 0; i < 120; i += 1) {
      value = value.map((v) => r6(v + (rand() - 0.5) * 0.0006));
      if (value.some((v, k) => Math.abs(v - (lastRead[k] ?? 0)) > FRAME_TOL)) {
        expected += 1;
        lastRead = [...value];
      }
      act(() => {
        store.pushState(withFrames([...value]));
      });
      await flush(300);
      expect(reads(), `step ${String(i)}`).toBe(expected);
    }
    // The walk really crossed the tolerance, so the test could fail.
    expect(expected).toBeGreaterThan(3);
  });

  it('the same walk on the tool frame', async () => {
    const { store, reads } = await mountCounting(
      withFrames([0, 0, 0, 0, 0, 0], [1, 2, 3, 4, 5, 6]),
    );
    let tool = [1, 2, 3, 4, 5, 6];
    let lastRead = [...tool];
    let expected = 1;
    for (let i = 0; i < 40; i += 1) {
      tool = tool.map((v) => r6(v + 0.0003));
      if (tool.some((v, k) => Math.abs(v - (lastRead[k] ?? 0)) > FRAME_TOL)) {
        expected += 1;
        lastRead = [...tool];
      }
      act(() => {
        store.pushState(withFrames([0, 0, 0, 0, 0, 0], [...tool]));
      });
      await flush(300);
      expect(reads(), `step ${String(i)}`).toBe(expected);
    }
    expect(expected).toBeGreaterThan(3);
  });

  it('a change of a frame index reads once', async () => {
    const { store, reads } = await mountCounting(withFrames([1, 1, 1, 1, 1, 1]));
    act(() => {
      store.pushState(withFrames([1, 1, 1, 1, 1, 1], undefined, 1));
    });
    await flush(300);
    expect(reads()).toBe(2);
    act(() => {
      store.pushState(withFrames([1, 1, 1, 1, 1, 1], undefined, 1));
    });
    await flush(300);
    expect(reads()).toBe(2);
  });

  it('point-error is not cleared by jitter, and is by a real change', async () => {
    const { store, reads } = await mountCounting(withFrames([5, 5, 5, 5, 5, 5]));
    fireEvent.change(btn('point-name'), { target: { value: 'Dup' } });
    fireEvent.click(btn('point-save'));
    fireEvent.click(dialogButton('Save point'));
    await flush();
    expect(screen.getByTestId('point-error').textContent).toBe('Not saved.');
    for (const d of [0.0003, -0.0005, 0.0008, 0.0001]) {
      act(() => {
        store.pushState(withFrames([5 + d, 5, 5, 5, 5, 5 - d]));
      });
      await flush(300);
      expect(screen.getByTestId('point-error').textContent).toBe('Not saved.');
    }
    expect(reads()).toBe(1);
    act(() => {
      store.pushState(withFrames([5.01, 5, 5, 5, 5, 5]));
    });
    await flush(300);
    expect(reads()).toBe(2);
    expect(q('point-error')).toBeNull();
  });
});
