/**
 * The Gripper panel against a fake live store and a recording API: every element and rule of
 * `M6` 11 that can be checked without a server. Timers are fake.
 */
import { act, fireEvent, render, screen, within } from '@testing-library/react';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { ApiError, type ApiClient } from '../../../src/api/client.ts';
import type {
  EndEffectorState,
  Event,
  RobotDescriptor,
  RobotState,
} from '../../../src/api/types.ts';
import { App } from '../../../src/app/App.tsx';
import { ApiProvider, LiveStoreProvider } from '../../../src/live/hooks.ts';
import type { ControlView } from '../../../src/live/store.ts';
import { GripperPanel } from '../../../src/panels/gripper/GripperPanel.tsx';
import { SLIDER_MIN_INTERVAL_MS } from '../../../src/panels/gripper/PositionSlider.tsx';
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
const input = (id: string): HTMLInputElement => screen.getByTestId<HTMLInputElement>(id);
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

const CONTROLS = [
  'gripper-home',
  'gripper-open',
  'gripper-close',
  'gripper-slider',
  'gripper-force-apply',
];

describe('before Connect gripper', () => {
  it('says so, and only the Connect button is enabled', async () => {
    const { api } = await mount();
    expect(el('gripper-connect-note').textContent).toBe(
      'The gripper is not connected. Nothing is sent to it until Connect gripper is pressed.',
    );
    expect(btn('gripper-connect')).toHaveProperty('disabled', false);
    for (const id of CONTROLS) expect(input(id), id).toHaveProperty('disabled', true);
    expect(input('gripper-force')).toHaveProperty('disabled', true);
    expect(el('gripper-comms').getAttribute('data-comms')).toBe('not_connected');
    expect(el('gripper-comms').getAttribute('data-reason')).toBe('');
    expect(api.sent).toEqual([]);
  });

  it('never sends a connect by itself: not at load, not after a reconnect, not after a failure', async () => {
    const { api, store } = await mount();
    await flush(5000);
    act(() => {
      store.setConnection({ control: 'closed' });
    });
    act(() => {
      store.setConnection({ control: 'open' });
    });
    act(() => {
      store.pushState(stateOf('disabled', ee({ comms: 'failed', reason: 'timeout' })));
    });
    act(() => {
      store.pushState(stateOf('disabled', ee({ comms: 'not_connected', reason: 'link_lost' })));
    });
    await flush(5000);
    expect(api.sent).toEqual([]);
  });

  it('sends one connect per real press', async () => {
    const { api } = await mount();
    mouseClick(btn('gripper-connect'));
    await flush();
    expect(api.sent).toEqual([{ method: 'POST', path: `${EE}/connect`, body: undefined }]);
  });

  it('ignores keys, a press-less click and a script click on Connect', async () => {
    const { api } = await mount();
    const button = btn('gripper-connect');
    for (const key of ['Enter', ' ']) {
      fireEvent.keyDown(button, { key });
      fireEvent.keyUp(button, { key });
    }
    fireEvent.click(button);
    button.click();
    downOn(button);
    fireEvent.keyDown(button, { key: 'Enter' });
    fireEvent.click(button);
    await flush(500);
    expect(api.sent).toEqual([]);
  });

  it('shows the words of the reason after a failure or a loss', async () => {
    await mount({
      state: stateOf('disabled', ee({ comms: 'failed', reason: 'write_not_verified' })),
    });
    expect(el('gripper-connect-note').textContent).toContain('did not accept a setting');
    expect(el('gripper-comms').getAttribute('data-reason')).toBe('write_not_verified');
    expect(btn('gripper-connect')).toHaveProperty('disabled', false);
  });

  it('shows "Connecting to the gripper." with the button disabled while connecting', async () => {
    await mount({ state: stateOf('disabled', ee({ connecting: true })) });
    expect(el('gripper-connect-note').textContent).toBe('Connecting to the gripper.');
    expect(btn('gripper-connect')).toHaveProperty('disabled', true);
    expect(el('gripper-comms').getAttribute('data-connecting')).toBe('true');
  });

  it('is hidden once connected', async () => {
    await mount({ state: stateOf('disabled', OK()) });
    expect(q('gripper-connect')).toBeNull();
  });

  it('is disabled with the reason when the arm is enabled, and without the lock', async () => {
    await mount({ state: stateOf('enabled_idle') });
    expect(btn('gripper-connect')).toHaveProperty('disabled', true);
    expect(el('gripper-connect-hint').textContent).toBe(
      'Connect the gripper while the arm is disabled, before Enable.',
    );
  });
});

describe('access', () => {
  it('disables Connect without the lock, with the reason', async () => {
    await mount({ view: OTHER });
    expect(btn('gripper-connect')).toHaveProperty('disabled', true);
    expect(el('gripper-connect-hint').textContent).toBe('Another tab has control');
  });

  it('disables everything with the capability message when gripper is not available', async () => {
    await mount({ robot: robotWith({ available: false, message: 'Phase 4 is locked' }) });
    expect(btn('gripper-connect')).toHaveProperty('disabled', true);
    expect(el('gripper-connect-hint').textContent).toBe('Phase 4 is locked');
  });

  it('disables every control while Stop is set, a motion or an operation is active', async () => {
    const stopped = stateOf('stop_latched', OK());
    stopped.control.stop = { latched: true, phase: 'at_rest', cause: 'operator' };
    const cases: [string, RobotState][] = [
      ['stop', stopped],
      ['motion', stateOf('streaming', OK(), { motion: { motion_id: 'm1' } as never })],
      ['operation', stateOf('enabled_idle', OK(), { operation: { kind: 'enable' } as never })],
    ];
    for (const [name, state] of cases) {
      const { unmount } = render(<div />);
      unmount();
      document.body.innerHTML = '';
      await mount({ state });
      for (const id of CONTROLS) expect(btn(id), `${name} ${id}`).toHaveProperty('disabled', true);
      document.body.innerHTML = '';
    }
  });

  it('shows that the gripper is not read while the arm moves', async () => {
    await mount({ state: stateOf('streaming', OK(), { motion: { motion_id: 'm1' } as never }) });
    expect(el('gripper-paused').textContent).toBe('The gripper is not read while the arm moves.');
  });

  it('disables the controls while homing, with "Homing."', async () => {
    await mount({ state: stateOf('enabled_idle', OK({ homing: true })) });
    for (const id of CONTROLS) expect(btn(id), id).toHaveProperty('disabled', true);
    expect(el('gripper-homing').textContent).toBe('Homing.');
  });

  it('disables Open, Close and the slider unless homed', async () => {
    await mount({ state: stateOf('enabled_idle', OK({ homed: false })) });
    expect(btn('gripper-open')).toHaveProperty('disabled', true);
    expect(btn('gripper-close')).toHaveProperty('disabled', true);
    expect(input('gripper-slider')).toHaveProperty('disabled', true);
    expect(btn('gripper-home')).toHaveProperty('disabled', false);
    expect(el('gripper-hint').textContent).toBe('The gripper has not been homed. Home it first.');
  });

  it('disables the controls in a state the server refuses', async () => {
    await mount({ state: stateOf('error', OK()) });
    for (const id of CONTROLS) expect(btn(id), id).toHaveProperty('disabled', true);
  });

  it('enables everything when connected, homed, with the lock', async () => {
    await mount({ state: stateOf('enabled_idle', OK()) });
    for (const id of CONTROLS) expect(btn(id), id).toHaveProperty('disabled', false);
  });

  it('never calls anything a safety function', async () => {
    await mount({ state: stateOf('enabled_idle', OK()) });
    expect(el('panel-gripper').textContent).not.toMatch(/safety/i);
    expect(el('gripper-stop-note').textContent).toBe(
      'Stop does not open or stop the gripper. Jaws that are moving finish their stroke.',
    );
  });
});

describe('status', () => {
  it('shows "-" for every value while comms is not ok', async () => {
    await mount({ state: stateOf('disabled', ee({ opening_permille: 500, grasp: 'holding' })) });
    for (const id of [
      'gripper-homed',
      'gripper-grasp',
      'gripper-opening',
      'gripper-target',
      'gripper-force-now',
    ]) {
      expect(el(id).textContent, id).toBe('-');
    }
  });

  it('shows the values, with the raw ones in data-*', async () => {
    await mount({
      state: stateOf(
        'enabled_idle',
        OK({ grasp: 'holding', opening_permille: 412, target_permille: 300 }),
      ),
    });
    expect(el('gripper-grasp').textContent).toBe('holding an object');
    expect(el('gripper-grasp').getAttribute('data-value')).toBe('holding');
    expect(el('gripper-opening').getAttribute('data-value')).toBe('412');
    expect(el('gripper-target').getAttribute('data-value')).toBe('300');
    expect(el('gripper-force-now').getAttribute('data-value')).toBe('60');
    expect(el('gripper-homed').getAttribute('data-value')).toBe('true');
    expect(el('gripper-comms').getAttribute('data-comms')).toBe('ok');
  });

  it('is styled stale when age_ms is above 2000', async () => {
    await mount({ state: stateOf('enabled_idle', OK({ age_ms: 2500 })) });
    expect(el('gripper-status').getAttribute('data-stale')).toBe('true');
  });

  it('is not stale at 2000 ms or below', async () => {
    await mount({ state: stateOf('enabled_idle', OK({ age_ms: 2000 })) });
    expect(el('gripper-status').getAttribute('data-stale')).toBe('false');
  });
});

describe('home', () => {
  it('asks for the confirmation, shows the server text, and homes only after a pressed confirm', async () => {
    const { api } = await mount({ state: stateOf('enabled_idle', OK()) });
    mouseClick(btn('gripper-home'));
    await flush();
    expect(api.sent).toEqual([
      { method: 'POST', path: '/robots/cr3/confirmations', body: { action: 'gripper_home' } },
    ]);
    expect(el('confirm-gripper-home').textContent).toContain('Home the gripper?');
    const confirmButton = dialogButton('Home the gripper');
    fireEvent.keyDown(confirmButton, { key: 'Enter' });
    fireEvent.click(confirmButton);
    confirmButton.click();
    await flush();
    expect(api.sent).toHaveLength(1);
    expect(q('confirm-gripper-home')).not.toBeNull();
    mouseClick(confirmButton);
    await flush();
    expect(api.sent).toHaveLength(2);
    expect(api.sent[1]).toEqual({
      method: 'POST',
      path: `${EE}/home`,
      body: { confirm_token: 'tok1' },
    });
    expect(q('confirm-gripper-home')).toBeNull();
  });

  it('sends nothing when the dialog is cancelled', async () => {
    const { api } = await mount({ state: stateOf('enabled_idle', OK()) });
    mouseClick(btn('gripper-home'));
    await flush();
    mouseClick(dialogButton('Cancel'));
    await flush();
    expect(api.sent).toHaveLength(1);
    expect(q('confirm-gripper-home')).toBeNull();
  });

  it('ignores keys and untrusted clicks on Home', async () => {
    const { api } = await mount({ state: stateOf('enabled_idle', OK()) });
    const button = btn('gripper-home');
    fireEvent.keyDown(button, { key: 'Enter' });
    fireEvent.keyDown(button, { key: ' ' });
    fireEvent.click(button);
    button.click();
    await flush();
    expect(api.sent).toEqual([]);
  });

  it('is disabled with the reason while the arm is not at rest', async () => {
    await mount({ state: stateOf('enabled_idle', OK(), { at_rest: false }) });
    expect(btn('gripper-home')).toHaveProperty('disabled', true);
    expect(el('gripper-hint').textContent).toBe('The arm is not at rest.');
  });

  it('shows the words of a home_failed event, and clears them at the next homing', async () => {
    const { store } = await mount({ state: stateOf('enabled_idle', OK()) });
    const event = (seq: number, what: string, reason: string | null): Event =>
      ({
        kind: 'end_effector',
        seq,
        t_ms: seq,
        utc: '2026-11-19T10:00:00Z',
        level: 'warning',
        message: 'm',
        robot_id: 'cr3',
        data: { what, reason, state: OK() },
      }) as Event;
    act(() => {
      store.setEvents([event(1, 'home_failed', 'no_end')]);
    });
    expect(el('gripper-home-result').getAttribute('data-reason')).toBe('no_end');
    expect(el('gripper-home-result').textContent).toContain('Remove anything between the jaws');
    act(() => {
      store.setEvents([event(1, 'home_failed', 'no_end'), event(2, 'homing', null)]);
    });
    expect(q('gripper-home-result')).toBeNull();
  });
});

describe('open, close and force', () => {
  it('Open and Close send one move each, with 1000 and 0, and only for real presses', async () => {
    const { api } = await mount({ state: stateOf('enabled_idle', OK()) });
    fireEvent.keyDown(btn('gripper-open'), { key: 'Enter' });
    fireEvent.click(btn('gripper-open'));
    await flush();
    expect(api.sent).toEqual([]);
    mouseClick(btn('gripper-open'));
    await flush();
    mouseClick(btn('gripper-close'));
    await flush();
    expect(api.sent).toEqual([
      { method: 'POST', path: `${EE}/move`, body: { opening_permille: 1000, force_percent: null } },
      { method: 'POST', path: `${EE}/move`, body: { opening_permille: 0, force_percent: null } },
    ]);
  });

  it('shows the force read from the gripper, and starts empty when none was read', async () => {
    await mount({ state: stateOf('enabled_idle', OK({ force_percent: null })) });
    expect(input('gripper-force').value).toBe('');
    expect(btn('gripper-force-apply')).toHaveProperty('disabled', true);
  });

  it('shows the value read', async () => {
    await mount({ state: stateOf('enabled_idle', OK({ force_percent: 45 })) });
    expect(input('gripper-force').value).toBe('45');
  });

  it('applies a typed force with one PUT, and refuses values outside 20 to 100', async () => {
    const { api } = await mount({ state: stateOf('enabled_idle', OK()) });
    for (const bad of ['19', '101', 'abc', '5.5', '']) {
      fireEvent.change(el('gripper-force'), { target: { value: bad } });
      expect(btn('gripper-force-apply'), bad).toHaveProperty('disabled', true);
    }
    fireEvent.change(el('gripper-force'), { target: { value: '75' } });
    expect(btn('gripper-force-apply')).toHaveProperty('disabled', false);
    fireEvent.keyDown(btn('gripper-force-apply'), { key: 'Enter' });
    fireEvent.click(btn('gripper-force-apply'));
    await flush();
    expect(api.sent).toEqual([]);
    mouseClick(btn('gripper-force-apply'));
    await flush();
    expect(api.sent).toEqual([{ method: 'PUT', path: `${EE}/force`, body: { force_percent: 75 } }]);
  });

  it('says why Apply is disabled while the box holds no whole number from 20 to 100 (ruling 152(f))', async () => {
    await mount({ state: stateOf('enabled_idle', OK()) });
    for (const bad of ['19', '101', 'abc', '5.5', '']) {
      fireEvent.change(el('gripper-force'), { target: { value: bad } });
      expect(el('gripper-force-hint').textContent, bad).toBe(
        'Enter a whole number from 20 to 100.',
      );
    }
    fireEvent.change(el('gripper-force'), { target: { value: '75' } });
    expect(screen.queryByTestId('gripper-force-hint')).toBeNull();
  });

  it('does not retry a refused request, and shows the server message', async () => {
    const refusal = new ApiError(409, {
      code: 'end_effector_down',
      message: 'the gripper is not connected',
      details: {},
      robot_id: 'cr3',
    });
    const { api } = await mount({
      state: stateOf('enabled_idle', OK()),
      handlers: {
        [`POST ${EE}/move`]: () => {
          throw refusal;
        },
      },
    });
    mouseClick(btn('gripper-open'));
    await flush(5000);
    expect(api.sent).toHaveLength(1);
    expect(el('gripper-error').textContent).toBe('the gripper is not connected');
  });
});

describe('the slider', () => {
  const moves = (api: { sent: Recorded[] }): unknown[] =>
    api.sent
      .filter((r) => r.path === `${EE}/move`)
      .map((r) => (r.body as { opening_permille: number }).opening_permille);

  it('sends at most four moves a second while dragged, and the final value once on release', async () => {
    const { api } = await mount({ state: stateOf('enabled_idle', OK()) });
    downOn(el('gripper-slider'));
    setSlider(100);
    expect(moves(api)).toEqual([100]);
    setSlider(200);
    await flush(100);
    setSlider(300);
    expect(moves(api)).toEqual([100]);
    await flush(SLIDER_MIN_INTERVAL_MS);
    expect(moves(api)).toEqual([100, 300]);
    await flush(100);
    setSlider(400);
    await flush(10);
    upOn(el('gripper-slider'));
    await flush();
    expect(moves(api)).toEqual([100, 300, 400]);
    await flush(2000);
    expect(moves(api)).toEqual([100, 300, 400]);
  });

  it('does not send the final value twice when it was just sent', async () => {
    const { api } = await mount({ state: stateOf('enabled_idle', OK()) });
    downOn(el('gripper-slider'));
    setSlider(700);
    upOn(el('gripper-slider'));
    await flush(1000);
    expect(moves(api)).toEqual([700]);
  });

  it('sends nothing for a key, or a change with no real press', async () => {
    const { api } = await mount({ state: stateOf('enabled_idle', OK()) });
    for (const key of ['ArrowRight', 'ArrowLeft', 'Home', 'End', 'PageUp']) {
      fireEvent.keyDown(el('gripper-slider'), { key });
      fireEvent.keyUp(el('gripper-slider'), { key });
    }
    setSlider(900);
    fireEvent.pointerDown(el('gripper-slider'), { pointerId: 2, isPrimary: false, button: 0 });
    setSlider(950);
    upOn(el('gripper-slider'));
    await flush(2000);
    expect(api.sent).toEqual([]);
  });

  it('prevents the default action of a key, so the browser does not move the slider', async () => {
    await mount({ state: stateOf('enabled_idle', OK()) });
    const notPrevented = fireEvent.keyDown(el('gripper-slider'), { key: 'ArrowRight' });
    expect(notPrevented).toBe(false);
  });
});

describe('layout', () => {
  it('is shown only with an end effector, beside the Points panel', async () => {
    const robot = robotWith();
    const store = new FakeLiveStore(bootstrap([robot]));
    store.pushState(stateOf());
    store.setControl('cr3', HOLD);
    const api = recordingApi({ 'GET /robots/cr3/points': () => [], ...handlers() });
    const { unmount } = render(
      <ApiProvider api={api}>
        <LiveStoreProvider store={store}>
          <App />
        </LiveStoreProvider>
      </ApiProvider>,
    );
    await flush();
    expect(el('panel-points').className).toContain('span-8');
    expect(el('panel-gripper').className).toContain('span-4');
    const children = [...(el('panel-points').parentElement?.children ?? [])];
    expect(children.indexOf(el('panel-gripper'))).toBe(children.indexOf(el('panel-points')) + 1);
    expect(el('panel-jog').className).toContain('span-8');
    unmount();

    const without = robotWith({}, { end_effector: null });
    const store2 = new FakeLiveStore(bootstrap([without]));
    store2.pushState(stateOf('disabled', null));
    store2.setControl('cr3', HOLD);
    render(
      <ApiProvider api={api}>
        <LiveStoreProvider store={store2}>
          <App />
        </LiveStoreProvider>
      </ApiProvider>,
    );
    await flush();
    expect(q('panel-gripper')).toBeNull();
    expect(el('panel-points').className).toContain('span-12');
  });
});
