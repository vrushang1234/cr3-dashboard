/**
 * The corrections after the Phase 4 review (BOARD.md rulings 131(d) and 132(b); T6.24) in the
 * Gripper panel: dialogs that close under their own confirm button, error messages that go with
 * their cause, the slider that sends nothing on a cancelled pointer or a lost focus, and the
 * wordings. Timers are fake.
 */
import { act, fireEvent, render, screen, within } from '@testing-library/react';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { ApiError, type ApiClient } from '../../../src/api/client.ts';
import type { EndEffectorState, RobotDescriptor, RobotState } from '../../../src/api/types.ts';
import { ApiProvider, LiveStoreProvider } from '../../../src/live/hooks.ts';
import type { ControlView } from '../../../src/live/store.ts';
import { HINT_OTHER_TAB } from '../../../src/panels/control/text.ts';
import { GripperPanel } from '../../../src/panels/gripper/GripperPanel.tsx';
import { HINT_GRIPPER_STATE } from '../../../src/panels/gripper/text.ts';
import { HINT_STOP_LATCHED, stateWords } from '../../../src/panels/jog/text.ts';
import {
  CONFIRM_CONTROL_LOST,
  CONFIRM_EXPIRED,
  HINT_NOT_AT_REST,
} from '../../../src/panels/points/text.ts';
import { FakeLiveStore } from '../live/fakeStore.ts';
import { bootstrap, robotDescriptor, robotState } from '../live/fixtures.ts';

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
  gripper: Partial<Cap> = {},
  extra: Partial<RobotDescriptor> = {},
): RobotDescriptor {
  const base = robotDescriptor('cr3', 6);
  return {
    ...base,
    joints: base.joints.map((j) => ({ ...j, limits_configured: true })),
    end_effector: {
      driver: 'dh_ag145',
      kind: 'gripper',
      name: 'DH AG-105-145',
      features: ['home', 'position', 'force', 'grasp_status'],
      opening_min_permille: 0,
      opening_max_permille: 1000,
      force_min_percent: 20,
      force_max_percent: 100,
    },
    capabilities: [
      cap('monitor', 1),
      cap('power', 2),
      cap('jog', 3),
      cap('step', 3),
      cap('points', 4),
      cap('goto', 4),
      cap('drag', 4),
      cap('gripper', 4, gripper),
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

const ee = (extra: Partial<EndEffectorState> = {}): EndEffectorState => ({
  comms: 'not_connected',
  homed: null,
  grasp: null,
  opening_permille: null,
  target_permille: null,
  force_percent: null,
  age_ms: null,
  reason: null,
  homing: false,
  connecting: false,
  ...extra,
});

const OK = (extra: Partial<EndEffectorState> = {}): EndEffectorState =>
  ee({
    comms: 'ok',
    homed: true,
    grasp: 'at_target',
    opening_permille: 800,
    target_permille: 800,
    force_percent: 60,
    age_ms: 120,
    ...extra,
  });

function stateOf(
  state: RobotState['state'] = 'disabled',
  end: EndEffectorState | null = ee(),
  control: Partial<RobotState['control']> = {},
): RobotState {
  const base = robotState('cr3', 6);
  return {
    ...base,
    state,
    control: { ...base.control, lock: LOCK_MINE, ...control },
    end_effector: end,
  };
}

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

const EE = '/robots/cr3/end-effector';
const handlers = (): Record<string, Handler> => ({
  [`POST ${EE}/connect`]: () => ({ accepted: true }),
  [`POST ${EE}/home`]: () => ({ accepted: true }),
  [`POST ${EE}/move`]: () => ({ accepted: true }),
  [`PUT ${EE}/force`]: () => ({ accepted: true }),
  'POST /robots/cr3/confirmations': () => ({
    action: 'gripper_home',
    token: 'tok1',
    expires_in_s: 30,
    message: 'Home the gripper? The jaws will open fully.',
  }),
});

interface MountOptions {
  robot?: RobotDescriptor;
  state?: RobotState;
  view?: ControlView | null;
  handlers?: Record<string, Handler>;
}

async function flush(ms = 0): Promise<void> {
  await act(async () => {
    await vi.advanceTimersByTimeAsync(ms);
  });
}

async function mount(options: MountOptions = {}): Promise<{
  store: FakeLiveStore;
  api: ReturnType<typeof recordingApi>;
}> {
  const robot = options.robot ?? robotWith();
  const store = new FakeLiveStore(bootstrap([robot]));
  store.pushState(options.state ?? stateOf());
  const view = options.view === undefined ? HOLD : options.view;
  if (view !== null) store.setControl('cr3', view);
  const api = recordingApi({ ...handlers(), ...options.handlers });
  render(
    <ApiProvider api={api}>
      <LiveStoreProvider store={store}>
        <GripperPanel robot={robot} />
      </LiveStoreProvider>
    </ApiProvider>,
  );
  await flush();
  return { store, api };
}

const el = (id: string): HTMLElement => screen.getByTestId(id);
const btn = (id: string): HTMLButtonElement => screen.getByTestId<HTMLButtonElement>(id);
const q = (id: string): HTMLElement | null => screen.queryByTestId(id);
const dialogButton = (name: string): HTMLButtonElement =>
  within(screen.getByTestId('confirm-dialog')).getByRole<HTMLButtonElement>('button', { name });

function mouseClick(element: HTMLElement): void {
  fireEvent.pointerDown(element, { pointerId: 1, isPrimary: true, button: 0, buttons: 1 });
  fireEvent.pointerUp(element, { pointerId: 1, isPrimary: true, button: 0, buttons: 0 });
  fireEvent.click(element);
}

const downOn = (element: HTMLElement): void => {
  fireEvent.pointerDown(element, { pointerId: 1, isPrimary: true, button: 0, buttons: 1 });
};
const upOn = (element: HTMLElement): void => {
  fireEvent.pointerUp(element, { pointerId: 1, isPrimary: true, button: 0, buttons: 0 });
};
const setSlider = (value: number): void => {
  fireEvent.change(el('gripper-slider'), { target: { value: String(value) } });
};

beforeEach(() => {
  vi.useFakeTimers();
});
afterEach(() => {
  vi.useRealTimers();
});

const STOPPED = (): RobotState => {
  const stopped = stateOf('stop_latched', OK());
  stopped.control.stop = { latched: true, phase: 'at_rest', cause: 'operator' };
  return stopped;
};

/** What makes Home impossible, the product's words for it, and how it goes away again. */
const REASONS: [string, (store: FakeLiveStore) => void, string][] = [
  [
    'Stop is latched',
    (s) => {
      s.pushState(STOPPED());
    },
    HINT_STOP_LATCHED,
  ],
  [
    'the state no longer allows Home',
    (s) => {
      s.pushState(stateOf('error', OK()));
    },
    `The robot is ${stateWords('error')}. ${HINT_GRIPPER_STATE}`,
  ],
  [
    'the arm is no longer at rest',
    (s) => {
      s.pushState(stateOf('enabled_idle', OK(), { at_rest: false }));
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
];
const restore = (s: FakeLiveStore): void => {
  s.pushState(stateOf('enabled_idle', OK()));
  s.setControl('cr3', HOLD);
};

let tokens = 0;
function confirmationFor(expires: number): Record<string, Handler> {
  return {
    'POST /robots/cr3/confirmations': () => {
      tokens += 1;
      return {
        action: 'gripper_home',
        token: `tok${String(tokens)}`,
        expires_in_s: expires,
        message: 'Home the gripper? The jaws will open fully.',
      };
    },
  };
}

describe('the home dialog stays when Home is no longer possible (ruling 136(d), 138(c))', () => {
  async function open(expires = 30): Promise<Awaited<ReturnType<typeof mount>>> {
    const mounted = await mount({
      state: stateOf('enabled_idle', OK()),
      handlers: confirmationFor(expires),
    });
    mouseClick(btn('gripper-home'));
    await flush();
    expect(q('confirm-gripper-home')).not.toBeNull();
    return mounted;
  }
  const NAME = 'Home the gripper';
  const CONFIRMATIONS = '/robots/cr3/confirmations';

  function expectStays(reason: string): void {
    expect(q('confirm-dialog')).not.toBeNull();
    expect(q('confirm-gripper-home')).not.toBeNull();
    expect(document.querySelector('.confirm-dialog__backdrop')).not.toBeNull();
    expect(dialogButton(NAME).disabled).toBe(true);
    const alert = within(el('confirm-dialog')).getByTestId('confirm-unavailable');
    expect(alert.getAttribute('role')).toBe('alert');
    expect(alert.textContent).toBe(reason);
    expect(dialogButton('Cancel').disabled).toBe(false);
  }
  function expectEnabled(): void {
    expect(q('confirm-unavailable')).toBeNull();
    expect(dialogButton(NAME).disabled).toBe(false);
  }

  it('the words of the ruling', () => {
    expect(CONFIRM_EXPIRED).toBe('The confirmation has expired. Cancel and ask again.');
    expect(CONFIRM_CONTROL_LOST).toBe('This tab no longer holds control.');
  });

  it.each(REASONS)(
    'stays when %s: the confirm is off, nothing is sent, Cancel closes',
    async (_label, trigger, reason) => {
      const { store, api } = await open();
      const confirmButton = dialogButton(NAME);
      downOn(confirmButton); // the press is already under way
      act(() => {
        trigger(store);
      });
      await flush(300);
      expectStays(reason);
      upOn(confirmButton);
      fireEvent.click(confirmButton);
      mouseClick(dialogButton(NAME));
      await flush(100);
      expect(api.sent.map((s) => s.path)).toEqual([CONFIRMATIONS]);
      expectStays(reason);
      fireEvent.click(dialogButton('Cancel'));
      await flush();
      expect(q('confirm-dialog')).toBeNull();
      expect(api.sent.map((s) => s.path)).toEqual([CONFIRMATIONS]);
    },
  );

  it.each(REASONS)(
    'when %s goes away again the confirm works at once (token not expired)',
    async (_label, trigger) => {
      const { store, api } = await open();
      act(() => {
        trigger(store);
      });
      await flush(300);
      expect(dialogButton(NAME).disabled).toBe(true);
      act(() => {
        restore(store);
      });
      await flush(300);
      expectEnabled();
      mouseClick(dialogButton(NAME));
      await flush();
      expect(api.sent.filter((s) => s.path === `${EE}/home`)).toEqual([
        { method: 'POST', path: `${EE}/home`, body: { confirm_token: `tok${String(tokens)}` } },
      ]);
      expect(q('confirm-dialog')).toBeNull();
    },
  );

  it('Escape closes it and sends nothing', async () => {
    const { store, api } = await open();
    act(() => {
      store.pushState(STOPPED());
    });
    await flush(300);
    expect(q('confirm-dialog')).not.toBeNull();
    fireEvent.keyDown(window, { key: 'Escape' });
    await flush();
    expect(q('confirm-dialog')).toBeNull();
    expect(api.sent.map((s) => s.path)).toEqual([CONFIRMATIONS]);
  });

  it('at the server expires_in_s (5 s) it stays, says expired, and sends nothing', async () => {
    const { api } = await open(5);
    await flush(4800);
    expectEnabled();
    await flush(400);
    expectStays(CONFIRM_EXPIRED);
    mouseClick(dialogButton(NAME));
    await flush(30_000);
    expectStays(CONFIRM_EXPIRED);
    expect(api.sent.map((s) => s.path)).toEqual([CONFIRMATIONS]);
  });

  it('a press under way at the moment of expiry sends nothing', async () => {
    const { api } = await open(5);
    await flush(4900);
    const confirmButton = dialogButton(NAME);
    downOn(confirmButton);
    await flush(300);
    upOn(confirmButton);
    fireEvent.click(confirmButton);
    await flush(100);
    expect(api.sent.map((s) => s.path)).toEqual([CONFIRMATIONS]);
  });

  it('expiry stays when the other reason goes away: the confirm stays off', async () => {
    const { store, api } = await open(5);
    act(() => {
      store.pushState(STOPPED());
    });
    await flush(5500);
    expectStays(CONFIRM_EXPIRED);
    act(() => {
      restore(store);
    });
    await flush(300);
    expectStays(CONFIRM_EXPIRED);
    mouseClick(dialogButton(NAME));
    await flush(100);
    expect(api.sent.map((s) => s.path)).toEqual([CONFIRMATIONS]);
  });

  it('is enabled at 20 s when the server said 30 s, and expires at 30', async () => {
    await open(30);
    await flush(20_000);
    expectEnabled();
    await flush(10_500);
    expectStays(CONFIRM_EXPIRED);
  });

  it('a new confirmation asked after Cancel works and starts its own count', async () => {
    const { api } = await open(5);
    await flush(5100);
    fireEvent.click(dialogButton('Cancel'));
    await flush();
    expect(q('confirm-dialog')).toBeNull();
    mouseClick(btn('gripper-home'));
    await flush();
    expectEnabled();
    await flush(4000);
    expectEnabled();
    mouseClick(dialogButton(NAME));
    await flush();
    expect(api.sent.filter((s) => s.path === `${EE}/home`)).toHaveLength(1);
    expect(q('confirm-dialog')).toBeNull();
  });
});

describe('gripper-error goes with its cause (R4C-N6)', () => {
  const refuse =
    (code: 'end_effector_down' | 'state_refused', message: string): Handler =>
    () => {
      throw new ApiError(409, { code, message, robot_id: 'cr3', details: {} });
    };

  it('goes when the connection state changes, not when time passes', async () => {
    const { store } = await mount({
      state: stateOf('enabled_idle', OK()),
      handlers: {
        [`POST ${EE}/move`]: refuse('end_effector_down', 'The gripper is not connected.'),
      },
    });
    mouseClick(btn('gripper-open'));
    await flush();
    expect(el('gripper-error').textContent).toBe('The gripper is not connected.');
    await flush(120_000);
    expect(q('gripper-error')).not.toBeNull();
    // A new packet with the same values is not a change; its age is not a change either.
    act(() => {
      store.pushState(stateOf('enabled_idle', OK({ age_ms: 900 })));
    });
    await flush(1000);
    expect(q('gripper-error')).not.toBeNull();
    // The gripper goes down after a successful Connect: the cause is gone.
    act(() => {
      store.pushState(stateOf('enabled_idle', ee({ comms: 'failed', reason: 'link_lost' })));
    });
    await flush(300);
    expect(q('gripper-error')).toBeNull();
  });

  it('goes when Connect starts connecting, and again when the connection comes up', async () => {
    const { store } = await mount({
      state: stateOf('disabled', ee()),
      handlers: { [`POST ${EE}/connect`]: refuse('state_refused', 'Not now.') },
    });
    mouseClick(btn('gripper-connect'));
    await flush();
    expect(el('gripper-error').textContent).toBe('Not now.');
    act(() => {
      store.pushState(stateOf('disabled', ee({ connecting: true })));
    });
    await flush(300);
    expect(q('gripper-error')).toBeNull();
  });

  it('goes when the arm changes state', async () => {
    const { store } = await mount({
      state: stateOf('enabled_idle', OK()),
      handlers: { [`POST ${EE}/move`]: refuse('state_refused', 'Refused.') },
    });
    mouseClick(btn('gripper-close'));
    await flush();
    expect(q('gripper-error')).not.toBeNull();
    act(() => {
      store.pushState(stateOf('disabled', OK()));
    });
    await flush(300);
    expect(q('gripper-error')).toBeNull();
  });
});

describe('the slider sends nothing on a cancelled pointer or a lost focus (R4C-N7)', () => {
  const moves = (api: { sent: Recorded[] }): unknown[] =>
    api.sent
      .filter((r) => r.path === `${EE}/move`)
      .map((r) => (r.body as { opening_permille: number }).opening_permille);
  const winPointer = (type: string): void => {
    window.dispatchEvent(
      new PointerEvent(type, { pointerId: 1, isPrimary: true, bubbles: true, button: 0 }),
    );
  };

  it('a pointercancel during a drag sends nothing further, also not after a later pointerup', async () => {
    const { api } = await mount({ state: stateOf('enabled_idle', OK()) });
    downOn(el('gripper-slider'));
    setSlider(100);
    setSlider(400); // waits for its turn
    expect(moves(api)).toEqual([100]);
    act(() => {
      winPointer('pointercancel');
    });
    await flush(2000);
    act(() => {
      winPointer('pointerup');
    });
    await flush(2000);
    expect(moves(api)).toEqual([100]);
  });

  it('a blur during a drag sends nothing further', async () => {
    const { api } = await mount({ state: stateOf('enabled_idle', OK()) });
    downOn(el('gripper-slider'));
    setSlider(100);
    setSlider(400);
    fireEvent.blur(el('gripper-slider'));
    await flush(2000);
    act(() => {
      winPointer('pointerup');
    });
    await flush(2000);
    expect(moves(api)).toEqual([100]);
    // A change after the blur has no press behind it.
    setSlider(800);
    await flush(2000);
    expect(moves(api)).toEqual([100]);
  });

  it('a real release sends the final value once', async () => {
    const { api } = await mount({ state: stateOf('enabled_idle', OK()) });
    downOn(el('gripper-slider'));
    setSlider(100);
    setSlider(400);
    act(() => {
      winPointer('pointerup');
    });
    await flush(2000);
    expect(moves(api)).toEqual([100, 400]);
  });

  it('a new drag works after a cancelled one', async () => {
    const { api } = await mount({ state: stateOf('enabled_idle', OK()) });
    downOn(el('gripper-slider'));
    setSlider(100);
    act(() => {
      winPointer('pointercancel');
    });
    await flush(300);
    downOn(el('gripper-slider'));
    setSlider(600);
    act(() => {
      winPointer('pointerup');
    });
    await flush(300);
    expect(moves(api)).toEqual([100, 600]);
  });
});

describe('the wordings of ruling 132(b)', () => {
  it('rejected reads as an error answer', async () => {
    await mount({ state: stateOf('disabled', ee({ comms: 'failed', reason: 'rejected' })) });
    expect(el('gripper-connect-note').textContent).toBe(
      'The gripper answered with an error instead of a value. Check its cable and that the arm is powered, then press Connect gripper.',
    );
  });

  it('powered off: the arm must be powered on first', async () => {
    await mount({ state: stateOf('powered_off', ee()) });
    expect(el('gripper-connect-hint').textContent).toBe(
      'The arm is powered off. Power it on first, then connect the gripper.',
    );
    expect(btn('gripper-connect')).toHaveProperty('disabled', true);
  });
});
