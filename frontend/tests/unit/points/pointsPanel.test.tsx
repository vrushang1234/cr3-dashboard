/**
 * The Points panel against a fake live store and a recording API: every element and rule of
 * `M6` 10 that can be checked without a server. Timers are fake.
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
import { App } from '../../../src/app/App.tsx';
import { ApiProvider, LiveStoreProvider } from '../../../src/live/hooks.ts';
import type { ControlView } from '../../../src/live/store.ts';
import { PointsPanel } from '../../../src/panels/points/PointsPanel.tsx';
import type { PointView } from '../../../src/panels/points/types.ts';
import { FakeLiveStore } from '../live/fakeStore.ts';
import { bootstrap, feedback, robotDescriptor, robotState } from '../live/fixtures.ts';

type Cap = RobotDescriptor['capabilities'][number];
const cap = (name: Cap['name'], phase: number, extra: Partial<Cap> = {}): Cap => ({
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
  caps: Partial<Record<'points' | 'goto' | 'drag', Partial<Cap>>> = {},
  extra: Partial<RobotDescriptor> = {},
): RobotDescriptor {
  const base = robotDescriptor('cr3', 6);
  return {
    ...base,
    joints: base.joints.map((j) => ({ ...j, limits_configured: true })),
    capabilities: [
      cap('monitor', 1),
      cap('power', 2),
      cap('jog', 3),
      cap('step', 3),
      cap('points', 4, caps.points),
      cap('goto', 4, caps.goto),
      cap('drag', 4, caps.drag),
    ],
    ...extra,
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

const point = (id: string, name: string, extra: Partial<PointView> = {}): PointView => ({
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
  ...extra,
});

/** The arm is at 10, 20, ... 60 (the fixture's feedback); "Here" is exactly that. */
const HERE = point('p1', 'Here', { joints_deg: [10, 20, 30, 40, 50, 60] });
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

function recordingApi(
  handlers: Record<string, Handler>,
): ApiClient & { sent: Recorded[]; gets: string[] } {
  const sent: Recorded[] = [];
  const gets: string[] = [];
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
    gets,
    get: <T,>(path: string) => {
      gets.push(path);
      return call<T>('GET', path);
    },
    send: <T,>(method: string, path: string, body?: unknown) => {
      sent.push({ method, path, body });
      return call<T>(method, path, body);
    },
  };
}

const POINTS = '/robots/cr3/points';
const PLANS = '/robots/cr3/plans';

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

const btn = (id: string): HTMLButtonElement => screen.getByTestId<HTMLButtonElement>(id);
const dialogButton = (name: string): HTMLButtonElement =>
  within(screen.getByTestId('confirm-dialog')).getByRole<HTMLButtonElement>('button', { name });
const q = (id: string): HTMLElement | null => screen.queryByTestId(id);
const row = (id: string): HTMLElement => {
  const found = screen
    .getAllByTestId('point-item')
    .find((r) => r.getAttribute('data-point-id') === id);
  if (found === undefined) throw new Error(`no row ${id}`);
  return found;
};

/** A real mouse click: pointer press, then the click it produces. */
function mouseClick(element: HTMLElement): void {
  fireEvent.pointerDown(element, { pointerId: 1, isPrimary: true, button: 0, buttons: 1 });
  fireEvent.pointerUp(element, { pointerId: 1, isPrimary: true, button: 0, buttons: 0 });
  fireEvent.click(element);
}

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

const stops = (store: FakeLiveStore): string[] =>
  store.motionCalls.filter((c) => c.startsWith('motion_stop'));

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

let seq = 100;
function motionEnded(
  motionId: string,
  endReason: NonNullable<MotionState['end_reason']>,
  arrival: number | null = null,
  fault: string | null = null,
): Event {
  seq += 1;
  return {
    seq,
    t_ms: seq,
    utc: '2026-11-19T10:00:00Z',
    robot_id: 'cr3',
    level: 'info',
    kind: 'motion',
    message: 'motion ended',
    data: {
      motion_id: motionId,
      motion_kind: 'goto_joint',
      what: 'ended',
      end_reason: endReason,
      client_id: 'c1',
      stale_feedback: null,
      release_reason: null,
      arrival_error_deg: arrival,
      fault,
    },
  };
}
function pointEvent(what: 'saved' | 'updated' | 'deleted'): Event {
  seq += 1;
  return {
    seq,
    t_ms: seq,
    utc: '2026-11-19T10:00:00Z',
    robot_id: 'cr3',
    level: 'info',
    kind: 'point',
    message: `point ${what}`,
    data: { what, point_id: 'p2', name: 'Away', revision: 2 },
  };
}
function planEvent(p: Plan): Event {
  seq += 1;
  return {
    seq,
    t_ms: seq,
    utc: '2026-11-19T10:00:00Z',
    robot_id: 'cr3',
    level: 'info',
    kind: 'plan',
    message: 'plan',
    data: { plan: p },
  };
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

/** Mounts with a ready plan for `p2` on screen (check path, then the answer). */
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

describe('the page', () => {
  const pageWith = (robot: RobotDescriptor): FakeLiveStore => {
    const store = new FakeLiveStore(bootstrap([robot]));
    store.pushState(stateOf());
    store.setControl('cr3', HOLD);
    render(
      <ApiProvider api={recordingApi({ [`GET ${POINTS}`]: () => [] })}>
        <LiveStoreProvider store={store}>
          <App />
        </LiveStoreProvider>
      </ApiProvider>,
    );
    return store;
  };

  it('shows the panel when points is implemented', () => {
    pageWith(robotWith());
    expect(q('panel-points')).not.toBeNull();
  });

  it('shows nothing when points is not implemented', () => {
    pageWith(robotWith({ points: { implemented: false, available: false } }));
    expect(q('panel-points')).toBeNull();
  });
});

describe('elements and layout', () => {
  it('takes all 12 columns without an end effector', async () => {
    await mount();
    expect(btn('point-save').closest('section')?.className).toContain('span-12');
  });

  it('takes 8 columns when the robot has an end effector', async () => {
    const robot = robotWith(
      {},
      {
        end_effector: {
          kind: 'dh_ag145',
          name: 'gripper',
        } as unknown as RobotDescriptor['end_effector'],
      },
    );
    await mount({ robot });
    expect(btn('point-save').closest('section')?.className).toContain('span-8');
  });

  it('shows the goto and drag controls only when those capabilities are implemented', async () => {
    const robot = robotWith({
      goto: { implemented: false, available: false },
      drag: { implemented: false, available: false },
    });
    await mount({ robot });
    expect(q('goto-run')).toBeNull();
    expect(q('drag-toggle')).toBeNull();
    expect(q('point-plan-joint')).toBeNull();
  });

  it('never calls anything a safety function', async () => {
    await mount();
    expect(screen.getByTestId('panel-points').textContent).not.toMatch(/safety/i);
  });
});

describe('the list', () => {
  it('is loaded at start, with the stored values and the revision', async () => {
    const { api } = await mount();
    expect(api.gets).toEqual([POINTS]);
    const rows = screen.getAllByTestId('point-item');
    expect(rows).toHaveLength(2);
    expect(rows[1]?.getAttribute('data-revision')).toBe('1');
    expect(within(row('p2')).getByTestId('point-item-joints').textContent).toContain(
      '11.00, 22.00, 33.00, 44.00, 55.00, 66.00',
    );
  });

  it('is loaded again after every point event of the robot, and only then', async () => {
    const { store, api } = await mount();
    await flush(1000);
    expect(api.gets).toHaveLength(1);
    pushEvents(store, pointEvent('saved'));
    await flush();
    expect(api.gets).toHaveLength(2);
    pushEvents(store, pointEvent('deleted'));
    await flush();
    expect(api.gets).toHaveLength(3);
  });

  it('marks the point the arm is at, within 0.1 deg, on fresh data only', async () => {
    const { store } = await mount();
    expect(within(row('p1')).queryByTestId('point-here')).not.toBeNull();
    expect(within(row('p2')).queryByTestId('point-here')).toBeNull();
    act(() => {
      store.pushState(
        stateOf(
          'enabled_idle',
          {},
          { feedback: feedback(6, { joints_deg: [10.09, 20, 30, 40, 50, 60] }) },
        ),
      );
    });
    await flush(300);
    expect(within(row('p1')).queryByTestId('point-here')).not.toBeNull();
    act(() => {
      store.pushState(
        stateOf(
          'enabled_idle',
          {},
          { feedback: feedback(6, { joints_deg: [10.2, 20, 30, 40, 50, 60] }) },
        ),
      );
    });
    await flush(300);
    expect(within(row('p1')).queryByTestId('point-here')).toBeNull();
    act(() => {
      store.pushState(stateOf('enabled_idle', {}, { feedback: feedback(6, { fresh: false }) }));
    });
    await flush(300);
    expect(within(row('p1')).queryByTestId('point-here')).toBeNull();
  });

  it('flags frames that differ and points outside the limits, and disables the path checks', async () => {
    await mount({
      points: [
        point('p3', 'Frames', { frames_match: false }),
        point('p4', 'Limits', { inside_limits: false }),
        point('p5', 'Unknown', { frames_match: null, inside_limits: null }),
      ],
    });
    expect(within(row('p3')).queryByTestId('point-frames')).not.toBeNull();
    expect(within(row('p3')).getByTestId('point-plan-joint')).toHaveProperty('disabled', true);
    expect(within(row('p3')).getByTestId('point-plan-linear')).toHaveProperty('disabled', true);
    expect(within(row('p4')).queryByTestId('point-limits')).not.toBeNull();
    expect(within(row('p4')).getByTestId('point-plan-joint')).toHaveProperty('disabled', true);
    expect(within(row('p5')).queryByTestId('point-frames')).toBeNull();
    expect(within(row('p5')).queryByTestId('point-limits')).toBeNull();
    expect(within(row('p5')).getByTestId('point-plan-joint')).toHaveProperty('disabled', false);
  });
});

describe('access', () => {
  it('disables every control that needs the lock, with the reason, when another tab has it', async () => {
    await mount({ view: OTHER });
    expect(btn('point-save')).toHaveProperty('disabled', true);
    expect(within(row('p2')).getByTestId('point-rename')).toHaveProperty('disabled', true);
    expect(within(row('p2')).getByTestId('point-reteach')).toHaveProperty('disabled', true);
    expect(within(row('p2')).getByTestId('point-delete')).toHaveProperty('disabled', true);
    expect(within(row('p2')).getByTestId('point-plan-joint')).toHaveProperty('disabled', true);
    expect(screen.getByTestId('points-hint').textContent).toBe('Another tab has control');
    expect(btn('drag-toggle')).toHaveProperty('disabled', true);
    expect(btn('goto-run')).toHaveProperty('disabled', true);
  });

  it('needs fresh data', async () => {
    const { store } = await mount();
    act(() => {
      store.setStale('cr3', true);
    });
    expect(btn('point-save')).toHaveProperty('disabled', true);
    expect(screen.getByTestId('points-hint').textContent).toBe(
      'The robot is not reporting fresh data.',
    );
  });

  it('saves and renames without an enabled arm', async () => {
    await mount({ state: stateOf('disabled', { session_enabled: false }) });
    fireEvent.change(btn('point-name'), { target: { value: 'X' } });
    expect(btn('point-save')).toHaveProperty('disabled', false);
    expect(within(row('p2')).getByTestId('point-rename')).toHaveProperty('disabled', false);
  });

  it('does not save or re-teach while the arm is moving', async () => {
    await mount({ state: stateOf('enabled_idle', { at_rest: false }) });
    fireEvent.change(btn('point-name'), { target: { value: 'X' } });
    expect(btn('point-save')).toHaveProperty('disabled', true);
    expect(within(row('p2')).getByTestId('point-reteach')).toHaveProperty('disabled', true);
    expect(screen.getByTestId('points-hint').textContent).toBe('The arm is not at rest.');
    expect(within(row('p2')).getByTestId('point-rename')).toHaveProperty('disabled', false);
  });

  it('disables the path checks with the reason when goto is not available', async () => {
    const robot = robotWith({
      goto: { available: false, message: 'Locked until Phase 3 has passed' },
    });
    await mount({ robot });
    expect(within(row('p2')).getByTestId('point-plan-joint')).toHaveProperty('disabled', true);
    expect(screen.getByTestId('points-hint').textContent).toBe('Locked until Phase 3 has passed');
  });
});

describe('saving', () => {
  it('starts with an empty name box and sends nothing before the confirmation', async () => {
    const { api } = await mount({
      handlers: { [`POST ${POINTS}`]: () => point('p9', 'New') },
    });
    expect((btn('point-name') as unknown as HTMLInputElement).value).toBe('');
    expect(btn('point-save')).toHaveProperty('disabled', true);
    fireEvent.change(btn('point-name'), { target: { value: 'New' } });
    fireEvent.click(btn('point-save'));
    await flush();
    expect(api.sent).toEqual([]);
    expect(q('confirm-point-save')).not.toBeNull();
  });

  it('says why Save is disabled while the name is empty (ruling 152(f))', async () => {
    await mount();
    expect(btn('point-save')).toHaveProperty('disabled', true);
    expect(screen.getByTestId('point-name-hint').textContent).toBe('Type a name for the point.');
    fireEvent.change(btn('point-name'), { target: { value: 'New' } });
    expect(screen.queryByTestId('point-name-hint')).toBeNull();
  });

  it('shows the name, the six angles, the pose and the active frames before it saves', async () => {
    await mount();
    fireEvent.change(btn('point-name'), { target: { value: 'New' } });
    fireEvent.click(btn('point-save'));
    const dialog = screen.getByTestId('confirm-point-save');
    expect(within(dialog).getByTestId('confirm-point-name').textContent).toBe('New');
    for (let j = 1; j <= 6; j += 1) {
      expect(within(dialog).getByTestId(`point-present-j${String(j)}`).textContent).toBe(
        (10 * j).toFixed(2),
      );
    }
    expect(within(dialog).getByTestId('point-present-pose').textContent).toContain('X 100.00');
    expect(within(dialog).getByTestId('point-present-frames').textContent).toContain(
      'user frame 0',
    );
    expect(within(dialog).getByTestId('point-present-frames').textContent).toContain('tool 0');
  });

  it('sends one POST at the confirmation, shows the stored row, and empties the box', async () => {
    const { api } = await mount({
      handlers: {
        [`POST ${POINTS}`]: () => point('p9', 'New', { joints_deg: [10, 20, 30, 40, 50, 60.5] }),
      },
    });
    fireEvent.change(btn('point-name'), { target: { value: 'New' } });
    fireEvent.click(btn('point-save'));
    fireEvent.click(dialogButton('Save point'));
    await flush();
    expect(api.sent).toEqual([{ method: 'POST', path: POINTS, body: { name: 'New' } }]);
    expect(within(row('p9')).getByTestId('point-item-joints').textContent).toContain('60.50');
    expect((btn('point-name') as unknown as HTMLInputElement).value).toBe('');
  });

  it('shows the server message when the save is refused, and does not retry', async () => {
    const { api } = await mount({
      handlers: {
        [`POST ${POINTS}`]: () => {
          throw new ApiError(422, {
            code: 'invalid_request',
            message: 'The name is already used.',
            robot_id: 'cr3',
            details: {},
          });
        },
      },
    });
    fireEvent.change(btn('point-name'), { target: { value: 'Home' } });
    fireEvent.click(btn('point-save'));
    fireEvent.click(dialogButton('Save point'));
    await flush(2000);
    expect(screen.getByTestId('point-error').textContent).toBe('The name is already used.');
    expect(api.sent).toHaveLength(1);
    expect((btn('point-name') as unknown as HTMLInputElement).value).toBe('Home');
  });

  it('sends nothing when the dialog is cancelled', async () => {
    const { api } = await mount();
    fireEvent.change(btn('point-name'), { target: { value: 'New' } });
    fireEvent.click(btn('point-save'));
    fireEvent.click(dialogButton('Cancel'));
    await flush();
    expect(api.sent).toEqual([]);
    expect(q('confirm-point-save')).toBeNull();
  });
});

describe('row actions', () => {
  it('renames: the box starts with the present name; one PATCH', async () => {
    const { api } = await mount({
      handlers: {
        [`PATCH ${POINTS}/p2`]: () => point('p2', 'Renamed', { revision: 2 }),
      },
    });
    fireEvent.click(within(row('p2')).getByTestId('point-rename'));
    const input = screen.getByTestId<HTMLInputElement>('point-rename-input');
    expect(input.value).toBe('Away');
    fireEvent.change(input, { target: { value: 'Renamed' } });
    fireEvent.click(dialogButton('Rename'));
    await flush();
    expect(api.sent).toEqual([
      { method: 'PATCH', path: `${POINTS}/p2`, body: { name: 'Renamed' } },
    ]);
    expect(row('p2').getAttribute('data-revision')).toBe('2');
  });

  it('does not send a rename that changes nothing', async () => {
    const { api } = await mount();
    fireEvent.click(within(row('p2')).getByTestId('point-rename'));
    fireEvent.click(dialogButton('Rename'));
    await flush();
    expect(api.sent).toEqual([]);
    expect(q('point-rename-problem')).not.toBeNull();
  });

  it('re-teaches: shows the stored and the present joints side by side; one PATCH', async () => {
    const { api } = await mount({
      handlers: { [`PATCH ${POINTS}/p2`]: () => point('p2', 'Away', { revision: 2 }) },
    });
    fireEvent.click(within(row('p2')).getByTestId('point-reteach'));
    const dialog = screen.getByTestId('confirm-point-reteach');
    expect(within(dialog).getByTestId('point-stored-j1').textContent).toBe('11.00');
    expect(within(dialog).getByTestId('point-present-j1').textContent).toBe('10.00');
    expect(api.sent).toEqual([]);
    fireEvent.click(dialogButton('Re-teach'));
    await flush();
    expect(api.sent).toEqual([{ method: 'PATCH', path: `${POINTS}/p2`, body: { reteach: true } }]);
  });

  it('deletes: names the point; one DELETE; the row goes', async () => {
    const { api } = await mount({ handlers: { [`DELETE ${POINTS}/p2`]: () => undefined } });
    fireEvent.click(within(row('p2')).getByTestId('point-delete'));
    expect(screen.getByTestId('confirm-point-delete').textContent).toContain('Away');
    expect(api.sent).toEqual([]);
    fireEvent.click(dialogButton('Delete point'));
    await flush();
    expect(api.sent).toEqual([{ method: 'DELETE', path: `${POINTS}/p2`, body: undefined }]);
    expect(screen.queryAllByTestId('point-item')).toHaveLength(1);
  });
});

describe('checking a path', () => {
  it('sends one goto_point request and shows the ready card', async () => {
    const { api } = await withReadyPlan();
    expect(api.sent.filter((s) => s.path === PLANS)).toEqual([
      {
        method: 'POST',
        path: PLANS,
        body: { kind: 'goto_point', point_id: 'p2', path: 'joint' },
      },
    ]);
    const card = screen.getByTestId('goto-plan');
    expect(card.getAttribute('data-status')).toBe('ready');
    expect(card.getAttribute('data-point-id')).toBe('p2');
    expect(card.getAttribute('data-path')).toBe('joint');
    const summary = screen.getByTestId('goto-summary').textContent;
    expect(summary).toContain('4.2 s');
    expect(summary).toContain('312.5 mm');
    expect(summary).toContain('80.0 mm/s');
    expect(summary).toContain('30.3 deg');
    expect(summary).toContain('valid for 60 s');
  });

  it('asks for a linear path', async () => {
    const { api } = await mount({
      handlers: { [`POST ${PLANS}`]: () => plan({ kind: 'goto_linear' }) },
    });
    fireEvent.click(within(row('p2')).getByTestId('point-plan-linear'));
    await flush();
    expect(api.sent[0]?.body).toEqual({ kind: 'goto_point', point_id: 'p2', path: 'linear' });
  });

  it('shows progress while planning, reads once every 250 ms, and has no deadline of its own', async () => {
    const { api, store } = await mount({
      handlers: {
        [`POST ${PLANS}`]: () => plan({ status: 'planning', progress: 0.25, summary: null }),
        [`GET ${PLANS}/plan1`]: () => plan({ status: 'planning', progress: 0.5, summary: null }),
      },
    });
    fireEvent.click(within(row('p2')).getByTestId('point-plan-joint'));
    await flush();
    expect(screen.getByTestId('goto-progress').textContent).toContain('25 %');
    await flush(250);
    expect(api.gets.filter((g) => g.endsWith('/plan1'))).toHaveLength(1);
    expect(screen.getByTestId('goto-progress').textContent).toContain('50 %');
    await flush(10_000);
    expect(api.gets.filter((g) => g.endsWith('/plan1')).length).toBeGreaterThan(30);
    expect(screen.getByTestId('goto-plan').getAttribute('data-status')).toBe('planning');
    // The plan events finish it.
    pushEvents(store, planEvent(plan()));
    await flush();
    expect(screen.getByTestId('goto-plan').getAttribute('data-status')).toBe('ready');
    const reads = api.gets.length;
    await flush(2000);
    expect(api.gets).toHaveLength(reads);
  });

  it('shows the server message of a refused plan, with its code', async () => {
    await mount({
      handlers: {
        [`POST ${PLANS}`]: () =>
          plan({
            status: 'refused',
            summary: null,
            refusal: {
              code: 'joint_limit',
              message: 'Joint 3 would pass its limit at sample 40.',
              sample_index: 40,
              joint: 3,
              pose: null,
            },
          }),
      },
    });
    fireEvent.click(within(row('p2')).getByTestId('point-plan-joint'));
    await flush();
    const refusal = screen.getByTestId('goto-refusal');
    expect(refusal.textContent).toBe('Joint 3 would pass its limit at sample 40.');
    expect(refusal.getAttribute('data-code')).toBe('joint_limit');
    expect(btn('goto-run')).toHaveProperty('disabled', true);
  });

  it('shows the words of the void reason', async () => {
    const { store } = await withReadyPlan();
    pushEvents(
      store,
      planEvent(plan({ status: 'void', summary: null, void_reason: 'point_changed' })),
    );
    await flush();
    expect(screen.getByTestId('goto-refusal').textContent).toContain(
      'the point was changed after this path was checked',
    );
    expect(btn('goto-run')).toHaveProperty('disabled', true);
  });

  it('keeps one card: a new request replaces it and deletes the plan it showed', async () => {
    const { api } = await withReadyPlan({
      handlers: { [`POST ${PLANS}`]: () => plan() },
    });
    fireEvent.click(within(row('p2')).getByTestId('point-plan-linear'));
    await flush();
    expect(api.sent.filter((s) => s.method === 'DELETE')).toEqual([
      { method: 'DELETE', path: `${PLANS}/plan1`, body: undefined },
    ]);
    expect(screen.getAllByTestId('goto-plan')).toHaveLength(1);
  });

  it('clears the card when the state becomes drag, stop_latched, error or disconnected', async () => {
    for (const state of ['drag', 'stop_latched', 'error', 'disconnected'] as const) {
      const { store, unmount } = await withReadyPlan();
      expect(q('goto-plan')).not.toBeNull();
      act(() => {
        store.pushState(stateOf(state));
      });
      await flush(300);
      expect(q('goto-plan'), state).toBeNull();
      unmount();
    }
  });
});

describe('goto-run', () => {
  it('is disabled until a plan is ready, and says why (ruling 152(f))', async () => {
    await mount();
    expect(btn('goto-run')).toHaveProperty('disabled', true);
    expect(screen.getByTestId('goto-hint').textContent).toBe(
      'No path is ready. Check a path to a saved point first.',
    );
  });

  it('sends one motion_start for the plan at the press, heartbeats, and one motion_stop at release', async () => {
    const { store } = await withReadyPlan();
    expect(btn('goto-run')).toHaveProperty('disabled', false);
    expect(btn('goto-run').textContent).toContain('Hold to run');
    pressHold('goto-run');
    expect(store.motionStarts).toHaveLength(1);
    expect(store.motionStarts[0]).toMatchObject({
      robotId: 'cr3',
      motion: { kind: 'plan', plan_id: 'plan1' },
    });
    await flush(1000);
    expect(store.motionCalls.filter((c) => c.startsWith('motion_heartbeat'))).toHaveLength(10);
    act(() => {
      window.dispatchEvent(pointer('pointerup', { buttons: 0 }));
    });
    expect(stops(store)).toEqual(['motion_stop m1 pointerup']);
    const total = store.motionCalls.length;
    await flush(2000);
    expect(store.motionCalls).toHaveLength(total);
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
      () => btn('goto-run').dispatchEvent(new MouseEvent('contextmenu', { bubbles: true })),
    ],
  ];
  it.each(reasons)(
    'release by %s sends exactly one motion_stop with that reason',
    async (reason, go) => {
      const { store } = await withReadyPlan();
      pressHold('goto-run');
      await flush(250);
      act(go);
      expect(stops(store)).toEqual([`motion_stop m1 ${reason}`]);
      act(() => {
        window.dispatchEvent(pointer('pointerup'));
        window.dispatchEvent(new FocusEvent('blur'));
      });
      await flush(1000);
      expect(stops(store)).toHaveLength(1);
      expect(store.motionCalls.filter((c) => c.startsWith('motion_start'))).toHaveLength(1);
    },
  );

  it('stops with `disabled` when the robot state stops allowing the hold', async () => {
    const { store } = await withReadyPlan();
    pressHold('goto-run');
    await flush(250);
    act(() => {
      store.pushState(
        stateOf('stop_latched', { stop: { latched: true, phase: null, cause: 'operator' } }),
      );
    });
    await flush(300);
    expect(stops(store)).toEqual(['motion_stop m1 disabled']);
  });

  it('stops with `unmount` when the panel goes away', async () => {
    const { store, unmount } = await withReadyPlan();
    pressHold('goto-run');
    await flush(250);
    unmount();
    expect(stops(store)).toEqual(['motion_stop m1 unmount']);
  });

  it('sends no motion_stop when no motion_start could be sent', async () => {
    const { store } = await withReadyPlan();
    store.motionSendable = false;
    pressHold('goto-run');
    act(() => {
      window.dispatchEvent(pointer('pointerup', { buttons: 0 }));
    });
    await flush(500);
    expect(store.motionCalls).toEqual([]);
  });

  it('is aborted by a refused or ended motion state, with one motion_stop', async () => {
    const { store } = await withReadyPlan();
    pressHold('goto-run');
    act(() => {
      store.pushMotionState(
        motionState({ status: 'refused', code: 'plan_void', message: 'Void.' }),
      );
    });
    expect(stops(store)).toEqual(['motion_stop m1 aborted']);
    expect(screen.getByTestId('goto-status').getAttribute('data-status')).toBe('refused');
    expect(screen.getByTestId('goto-status').textContent).toBe('Void.');
  });

  it('does nothing for keys or for a click with no press behind it', async () => {
    const { store } = await withReadyPlan();
    const button = btn('goto-run');
    for (const key of ['Enter', ' ', 'Spacebar', 'ArrowDown']) {
      fireEvent.keyDown(button, { key });
      fireEvent.keyUp(button, { key });
    }
    fireEvent.click(button);
    button.click();
    await flush(500);
    expect(store.motionCalls).toEqual([]);
  });

  it('is disabled with the jog panel words when the heartbeat timeout is not above the interval', async () => {
    await withReadyPlan({ heartbeat: { interval: 100, timeout: 100 } });
    expect(btn('goto-run')).toHaveProperty('disabled', true);
    expect(screen.getByTestId('goto-hint').textContent).toContain('heartbeat timeout');
  });

  it('opening a dialog aborts a held run', async () => {
    const { store } = await withReadyPlan();
    pressHold('goto-run');
    await flush(250);
    act(() => {
      fireEvent.click(within(row('p2')).getByTestId('point-delete'));
    });
    expect(stops(store)).toEqual(['motion_stop m1 aborted']);
  });
});

describe('the status of a go-to', () => {
  it('reads Moving, then the words of the end', async () => {
    const { store } = await withReadyPlan();
    pressHold('goto-run');
    act(() => {
      store.pushMotionState(motionState({ status: 'started' }));
    });
    expect(screen.getByTestId('goto-status').textContent).toBe('Moving.');
    act(() => {
      window.dispatchEvent(pointer('pointerup', { buttons: 0 }));
      store.pushMotionState(motionState({ status: 'ended', end_reason: 'released' }));
    });
    const status = screen.getByTestId('goto-status');
    expect(status.getAttribute('data-end-reason')).toBe('released');
    expect(status.textContent).toBe('Stopped: the button was released.');
  });

  it('reads Arrived with the error of the motion event', async () => {
    const { store } = await withReadyPlan();
    pressHold('goto-run');
    act(() => {
      window.dispatchEvent(pointer('pointerup', { buttons: 0 }));
      store.pushMotionState(motionState({ status: 'ended', end_reason: 'arrived' }));
    });
    pushEvents(store, motionEnded('m1', 'arrived', 0.0312));
    expect(screen.getByTestId('goto-status').textContent).toBe('Arrived (within 0.03 deg).');
  });

  it('never reads Arrived for a motion whose event carries a fault (ruling 125(e))', async () => {
    // The arm froze short of the point and was reported stalled after the profile had ended:
    // the event says `arrived` AND carries the fault; the owner's motion_state says `fault`.
    const { store } = await withReadyPlan();
    pressHold('goto-run');
    act(() => {
      window.dispatchEvent(pointer('pointerup', { buttons: 0 }));
      store.pushMotionState(motionState({ status: 'ended', end_reason: 'fault' }));
    });
    pushEvents(store, motionEnded('m1', 'arrived', 1.19, 'stalled'));
    const status = screen.getByTestId('goto-status');
    expect(status.textContent).toBe('Stopped: the dashboard detected a fault.');
    expect(status.textContent).not.toContain('Arrived');
  });

  it('decides by the fault even when the event comes before the motion_state', async () => {
    const { store } = await withReadyPlan();
    pressHold('goto-run');
    pushEvents(store, motionEnded('m1', 'arrived', 1.19, 'stalled'));
    act(() => {
      window.dispatchEvent(pointer('pointerup', { buttons: 0 }));
      store.pushMotionState(motionState({ status: 'ended', end_reason: 'fault' }));
    });
    expect(screen.getByTestId('goto-status').textContent).toBe(
      'Stopped: the dashboard detected a fault.',
    );
  });

  it('is cleared when the control socket closes', async () => {
    const { store } = await withReadyPlan();
    pressHold('goto-run');
    act(() => {
      store.pushMotionState(motionState({ status: 'started' }));
    });
    act(() => {
      store.setConnection({ control: 'closed' });
    });
    expect(screen.getByTestId('goto-status').getAttribute('data-status')).toBe('none');
  });
});

describe('continuing after a release short of the point', () => {
  async function ended(reason: NonNullable<MotionState['end_reason']>): Promise<{
    store: FakeLiveStore;
    api: ReturnType<typeof recordingApi>;
  }> {
    const { store, api } = await withReadyPlan();
    pressHold('goto-run');
    act(() => {
      window.dispatchEvent(pointer('pointerup', { buttons: 0 }));
      store.pushMotionState(motionState({ status: 'ended', end_reason: reason }));
    });
    pushEvents(store, motionEnded('m1', reason));
    await flush(50);
    return { store, api };
  }
  const planPosts = (api: ReturnType<typeof recordingApi>): number =>
    api.sent.filter((s) => s.method === 'POST' && s.path === PLANS).length;

  it('asks for no new plan when the released motion carried a fault (ruling 125(e))', async () => {
    const { store, api } = await withReadyPlan();
    pressHold('goto-run');
    act(() => {
      window.dispatchEvent(pointer('pointerup', { buttons: 0 }));
      store.pushMotionState(motionState({ status: 'ended', end_reason: 'fault' }));
    });
    pushEvents(store, motionEnded('m1', 'released', null, 'alarm'));
    await flush(50);
    expect(planPosts(api)).toBe(1);
  });

  it.each(['released', 'heartbeat_lost', 'connection_closed'] as const)(
    'asks once for a new plan after %s, and the button reads Hold to continue',
    async (reason) => {
      const { store, api } = await ended(reason);
      expect(planPosts(api)).toBe(2);
      expect(api.sent.at(-1)?.body).toEqual({
        kind: 'goto_point',
        point_id: 'p2',
        path: 'joint',
      });
      expect(screen.getByTestId('goto-plan').getAttribute('data-status')).toBe('ready');
      expect(btn('goto-run').textContent).toContain('Hold to continue');
      // Never again by itself, and nothing moved.
      await flush(5000);
      act(() => {
        store.pushState(stateOf());
      });
      await flush(1000);
      expect(planPosts(api)).toBe(2);
      expect(store.motionCalls.filter((c) => c.startsWith('motion_start'))).toHaveLength(1);
    },
  );

  it.each(['stop', 'fault', 'halted', 'lock_lost', 'arrived'] as const)(
    'asks for nothing after %s',
    async (reason) => {
      const { api } = await ended(reason);
      await flush(2000);
      expect(planPosts(api)).toBe(1);
    },
  );

  it('waits until the arm is at rest', async () => {
    const { store, api } = await withReadyPlan();
    pressHold('goto-run');
    act(() => {
      store.pushState(stateOf('streaming', { at_rest: false }));
    });
    await flush(300);
    act(() => {
      window.dispatchEvent(pointer('pointerup', { buttons: 0 }));
      store.pushMotionState(motionState({ status: 'ended', end_reason: 'released' }));
    });
    await flush(50);
    expect(planPosts(api)).toBe(1);
    act(() => {
      store.pushState(stateOf());
    });
    await flush(300);
    expect(planPosts(api)).toBe(2);
  });

  it('shows a refusal of the automatic request and does not ask again', async () => {
    let posts = 0;
    const { store, api } = await withReadyPlan({
      handlers: {
        [`POST ${PLANS}`]: () => {
          posts += 1;
          if (posts === 1) return plan();
          throw new ApiError(409, {
            code: 'state_refused',
            message: 'The active frames are not the ones the point was taught in.',
            robot_id: 'cr3',
            details: {},
          });
        },
      },
    });
    pressHold('goto-run');
    act(() => {
      window.dispatchEvent(pointer('pointerup', { buttons: 0 }));
      store.pushMotionState(motionState({ status: 'ended', end_reason: 'released' }));
    });
    await flush(50);
    expect(planPosts(api)).toBe(2);
    expect(screen.getByTestId('goto-refusal').getAttribute('data-code')).toBe('state_refused');
    await flush(5000);
    expect(planPosts(api)).toBe(2);
  });
});

describe('the drag toggle', () => {
  const dragHandlers = (): Record<string, Handler> => ({
    [`POST /robots/cr3/confirmations`]: () => ({
      action: 'drag_start',
      expires_in_s: 30,
      message: 'Turn on drag mode? The arm will move freely under your hand.',
      token: 'tok1',
    }),
    [`POST /robots/cr3/drag/start`]: () => ({ operation_id: 'o1' }),
    [`POST /robots/cr3/drag/stop`]: () => ({ operation_id: 'o2' }),
  });

  it('is off, with data-on false, while the state is not drag', async () => {
    await mount({ handlers: dragHandlers() });
    expect(btn('drag-toggle').getAttribute('data-on')).toBe('false');
    expect(q('drag-note')).toBeNull();
  });

  it('ignores keys, a click with no press behind it, and a script click', async () => {
    const { api } = await mount({ handlers: dragHandlers() });
    const toggle = btn('drag-toggle');
    for (const key of ['Enter', ' ', 'Spacebar']) {
      fireEvent.keyDown(toggle, { key });
      fireEvent.keyUp(toggle, { key });
    }
    fireEvent.click(toggle);
    toggle.click();
    // A press, then a key, then the click it would have produced: the key cancels the press.
    fireEvent.pointerDown(toggle, { pointerId: 1, isPrimary: true, button: 0, buttons: 1 });
    fireEvent.keyDown(toggle, { key: 'Enter' });
    fireEvent.click(toggle);
    // A non-primary press and a secondary button.
    fireEvent.pointerDown(toggle, { pointerId: 2, isPrimary: false, button: 0, buttons: 1 });
    fireEvent.click(toggle);
    fireEvent.pointerDown(toggle, { pointerId: 1, isPrimary: true, button: 2, buttons: 2 });
    fireEvent.click(toggle);
    await flush(500);
    expect(api.sent).toEqual([]);
    expect(q('confirm-drag')).toBeNull();
  });

  it('asks for the confirmation, shows the server text, and starts only after a pressed confirm', async () => {
    const { api } = await mount({ handlers: dragHandlers() });
    mouseClick(btn('drag-toggle'));
    await flush();
    expect(api.sent).toEqual([
      { method: 'POST', path: '/robots/cr3/confirmations', body: { action: 'drag_start' } },
    ]);
    expect(screen.getByTestId('confirm-drag').textContent).toContain('Turn on drag mode?');
    // Keyboard and press-less clicks on the confirm button do nothing.
    const confirmButton = dialogButton('Turn on drag mode');
    fireEvent.keyDown(confirmButton, { key: 'Enter' });
    fireEvent.click(confirmButton);
    confirmButton.click();
    await flush();
    expect(api.sent).toHaveLength(1);
    expect(q('confirm-drag')).not.toBeNull();
    // A real press confirms: one request, with the token.
    mouseClick(confirmButton);
    await flush();
    expect(api.sent.at(-1)).toEqual({
      method: 'POST',
      path: '/robots/cr3/drag/start',
      body: { confirm_token: 'tok1' },
    });
    expect(api.sent).toHaveLength(2);
    expect(q('confirm-drag')).toBeNull();
  });

  it('does not start when the dialog is cancelled', async () => {
    const { api } = await mount({ handlers: dragHandlers() });
    mouseClick(btn('drag-toggle'));
    await flush();
    mouseClick(dialogButton('Cancel'));
    await flush();
    expect(api.sent).toHaveLength(1);
    expect(q('confirm-drag')).toBeNull();
  });

  it('shows the note, data-on true, and turns off with one request while the state is drag', async () => {
    const { api } = await mount({ state: stateOf('drag'), handlers: dragHandlers() });
    expect(btn('drag-toggle').getAttribute('data-on')).toBe('true');
    expect(screen.getByTestId('drag-note').textContent).toBe(
      'Drag mode is on: the arm moves freely under your hand. Stop turns it off.',
    );
    expect(btn('drag-toggle')).toHaveProperty('disabled', false);
    fireEvent.keyDown(btn('drag-toggle'), { key: 'Enter' });
    fireEvent.click(btn('drag-toggle'));
    await flush();
    expect(api.sent).toEqual([]);
    mouseClick(btn('drag-toggle'));
    await flush();
    expect(api.sent).toEqual([{ method: 'POST', path: '/robots/cr3/drag/stop', body: undefined }]);
  });

  it('is disabled, with the reason, as drag_start would be refused', async () => {
    const cases: [string, MountOptions, string][] = [
      ['arm not idle', { state: stateOf('disabled', { session_enabled: false }) }, 'enabled'],
      ['not at rest', { state: stateOf('enabled_idle', { at_rest: false }) }, 'not at rest'],
      ['another tab', { view: OTHER }, 'Another tab has control'],
      [
        'limits not configured',
        {
          robot: {
            ...robotWith(),
            joints: robotWith().joints.map((j) => ({ ...j, limits_configured: false })),
          },
        },
        'limits',
      ],
      [
        'phase locked',
        {
          robot: robotWith({
            drag: { available: false, message: 'Locked until Phase 3 has passed' },
          }),
        },
        'Locked until Phase 3',
      ],
    ];
    for (const [label, options, text] of cases) {
      const { unmount } = await mount({ ...options, handlers: dragHandlers() });
      expect(btn('drag-toggle'), label).toHaveProperty('disabled', true);
      expect(screen.getByTestId('drag-hint').textContent, label).toContain(text);
      unmount();
    }
  });

  it('shows the server message when drag start is refused, and does not retry', async () => {
    const { api } = await mount({
      handlers: {
        ...dragHandlers(),
        'POST /robots/cr3/confirmations': () => {
          throw new ApiError(409, {
            code: 'at_limit',
            message:
              'Joint 3 is outside its limit margin. Jog it inward before turning on drag mode.',
            robot_id: 'cr3',
            details: {},
          });
        },
      },
    });
    mouseClick(btn('drag-toggle'));
    await flush(2000);
    expect(screen.getByTestId('drag-error').textContent).toContain('Joint 3 is outside');
    expect(api.sent).toHaveLength(1);
  });

  it('says so when drag mode was started elsewhere', async () => {
    await mount({
      state: stateOf('external_control', {}, { reason: 'drag_started_elsewhere' }),
      handlers: dragHandlers(),
    });
    expect(screen.getByTestId('drag-foreign').textContent).toBe(
      'The arm is in drag mode that this dashboard session did not start. Press Stop to turn drag mode off.',
    );
  });

  it('tells the reader to turn it off at the robot when Stop would not send StopDrag()', async () => {
    // Ruling 167(c): without `drag` available Stop sends no StopDrag(), so it is not offered.
    await mount({
      robot: robotWith({
        drag: { available: false, unlocked: false, reason: 'phase_locked', message: 'Locked.' },
      }),
      state: stateOf('external_control', {}, { reason: 'drag_started_elsewhere' }),
      handlers: dragHandlers(),
    });
    expect(screen.getByTestId('drag-foreign').textContent).toBe(
      'The arm is in drag mode that this dashboard session did not start. Turn drag mode off at the robot.',
    );
  });

  it('offers Stop on the grant alone, joint limits or not', async () => {
    // core.md 7.6: Stop sends StopDrag() wherever power and drag are implemented and unlocked.
    await mount({
      robot: robotWith({
        drag: { available: false, reason: 'limits_not_configured', message: 'No limits.' },
      }),
      state: stateOf('external_control', {}, { reason: 'drag_started_elsewhere' }),
      handlers: dragHandlers(),
    });
    expect(screen.getByTestId('drag-foreign').textContent).toBe(
      'The arm is in drag mode that this dashboard session did not start. Press Stop to turn drag mode off.',
    );
  });

  it('says so too once an enabled session has latched it, while drag mode is still on', async () => {
    // Ruling 128(a): 100 ms after drag mode begins elsewhere in an enabled session the reason
    // becomes the latched one; the arm is still in drag mode and Stop is still what ends it.
    const base = stateOf('external_control', {}, { reason: 'drag_started_during_session' });
    const feedback = base.feedback;
    if (feedback === null) throw new Error('the fixture state has feedback');
    await mount({
      state: { ...base, feedback: { ...feedback, flags: { ...feedback.flags, drag: true } } },
      handlers: dragHandlers(),
    });
    expect(screen.getByTestId('drag-foreign').textContent).toBe(
      'The arm is in drag mode that this dashboard session did not start. Press Stop to turn drag mode off.',
    );
  });

  it('no longer says so when the latched reason remains but drag mode has ended', async () => {
    const base = stateOf('external_control', {}, { reason: 'drag_started_during_session' });
    const feedback = base.feedback;
    if (feedback === null) throw new Error('the fixture state has feedback');
    await mount({
      state: { ...base, feedback: { ...feedback, flags: { ...feedback.flags, drag: false } } },
      handlers: dragHandlers(),
    });
    expect(q('drag-foreign')).toBeNull();
  });

  it('does not show drag-foreign for other external-control reasons', async () => {
    await mount({
      state: stateOf('external_control', {}, { reason: 'moved_elsewhere' }),
      handlers: dragHandlers(),
    });
    expect(q('drag-foreign')).toBeNull();
  });
});
