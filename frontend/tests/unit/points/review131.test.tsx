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
import { PointsPanel } from '../../../src/panels/points/PointsPanel.tsx';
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
    // The toggle follows the state, not the sentence.
    expect(btn('drag-toggle').getAttribute('data-on')).toBe(String(state === 'drag'));
    expect(btn('drag-toggle').textContent).toBe(
      state === 'drag' ? 'Turn drag mode off' : 'Turn drag mode on',
    );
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

describe('dialogs close under their own confirm button (R4C-N5, ruling 132(b))', () => {
  const dragHandlers = (expires: number): Record<string, Handler> => ({
    [`POST ${CONFIRMATIONS}`]: () => ({
      action: 'drag_start',
      expires_in_s: expires,
      message: 'Turn on drag mode?',
      token: 'tok1',
    }),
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

  const CLOSERS: [string, (store: FakeLiveStore) => void][] = [
    [
      'Stop is latched',
      (s) => {
        s.pushState(stateOf('stop_latched', { stop: LATCHED }));
      },
    ],
    [
      'the state no longer allows the action',
      (s) => {
        s.pushState(stateOf('error'));
      },
    ],
    [
      'the arm is no longer at rest',
      (s) => {
        s.pushState(stateOf('enabled_idle', { at_rest: false }));
      },
    ],
    [
      'control is lost',
      (s) => {
        s.setControl('cr3', OTHER);
      },
    ],
  ];

  it.each(CLOSERS)(
    'the drag dialog closes when %s, and nothing is sent after',
    async (_l, close) => {
      const { store, api } = await dragDialog();
      const confirmButton = dialogButton('Turn on drag mode');
      pressDown(confirmButton); // the press is already under way
      act(() => {
        close(store);
      });
      await flush(300);
      expect(q('confirm-drag')).toBeNull();
      fireEvent.pointerUp(confirmButton, { pointerId: 1, isPrimary: true, button: 0 });
      fireEvent.click(confirmButton);
      await flush(100);
      expect(api.sent.map((s) => s.path)).toEqual([CONFIRMATIONS]);
    },
  );

  it('the drag dialog closes at the server expires_in_s (5 s), not at 30 s', async () => {
    const { api } = await dragDialog(5);
    await flush(4800);
    expect(q('confirm-drag')).not.toBeNull();
    await flush(400);
    expect(q('confirm-drag')).toBeNull();
    await flush(30_000);
    expect(api.sent.map((s) => s.path)).toEqual([CONFIRMATIONS]);
  });

  it('the drag dialog stays open at 20 s when the server said 30 s', async () => {
    await dragDialog(30);
    await flush(20_000);
    expect(q('confirm-drag')).not.toBeNull();
    await flush(10_500);
    expect(q('confirm-drag')).toBeNull();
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

  for (const [dialog, testId, open] of OPENERS) {
    const closers = CLOSERS.filter(([label]) => {
      if (label === 'the state no longer allows the action') return false;
      if (label === 'the arm is no longer at rest')
        return dialog === 'save' || dialog === 're-teach';
      return true;
    });
    it.each(closers)(
      `the ${dialog} dialog closes when %s, and nothing is sent after`,
      async (_l, close) => {
        const { store, api } = await mount({ handlers: dragHandlers(30) });
        open();
        expect(q(testId)).not.toBeNull();
        const confirmButton = dialogButton(LABELS[dialog] ?? '');
        pressDown(confirmButton);
        act(() => {
          close(store);
        });
        await flush(300);
        expect(q(testId)).toBeNull();
        expect(q('confirm-dialog')).toBeNull();
        fireEvent.pointerUp(confirmButton, { pointerId: 1, isPrimary: true, button: 0 });
        fireEvent.click(confirmButton);
        await flush(100);
        expect(api.sent).toEqual([]);
      },
    );
  }

  it('the save dialog also closes when the arm is merely at rest no more, with the name kept', async () => {
    const { store } = await mount({ handlers: dragHandlers(30) });
    fireEvent.change(btn('point-name'), { target: { value: 'New' } });
    fireEvent.click(btn('point-save'));
    act(() => {
      store.pushState(stateOf('streaming', { at_rest: false }));
    });
    await flush(300);
    expect(q('confirm-point-save')).toBeNull();
    expect((btn('point-name') as unknown as HTMLInputElement).value).toBe('New');
  });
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
