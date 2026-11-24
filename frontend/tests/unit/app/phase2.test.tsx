import { act, fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import { afterEach, describe, expect, it, vi } from 'vitest';
import { ApiError, type ApiClient } from '../../../src/api/client.ts';
import type { RobotDescriptor, RobotState } from '../../../src/api/types.ts';
import { App } from '../../../src/app/App.tsx';
import { ApiProvider, LiveStoreProvider } from '../../../src/live/hooks.ts';
import type { ControlView } from '../../../src/live/store.ts';
import { FakeLiveStore } from '../live/fakeStore.ts';
import { bootstrap, noticeEvent, robotDescriptor, robotState } from '../live/fixtures.ts';

type Handler = (body: unknown) => unknown;

interface Recorded {
  method: string;
  path: string;
  body: unknown;
}

/** An API client that records every request with its body; a handler may reject or never answer. */
function recordingApi(handlers: Record<string, Handler>): ApiClient & { sent: Recorded[] } {
  const sent: Recorded[] = [];
  return {
    clientId: 'client-1',
    buildId: 'build-1',
    token: 'tok',
    sent,
    get<T>(path: string): Promise<T> {
      const handler = handlers[`GET ${path}`];
      if (handler === undefined) return Promise.reject(new Error(`no handler for ${path}`));
      return Promise.resolve(handler(undefined) as T);
    },
    send<T>(method: string, path: string, body?: unknown): Promise<T> {
      sent.push({ method, path, body });
      const handler = handlers[`${method} ${path}`];
      if (handler === undefined) return Promise.reject(new Error(`no handler for ${path}`));
      try {
        return Promise.resolve(handler(body) as T);
      } catch (error) {
        return Promise.reject(error instanceof Error ? error : new Error(String(error)));
      }
    },
  };
}

const NEVER = (): Promise<never> => new Promise<never>(() => undefined);

function refuse(code: string, message: string, status = 409): () => never {
  return () => {
    throw new ApiError(status, {
      code,
      message,
      robot_id: 'cr3',
      details: {},
    } as ApiError['body']);
  };
}

function phase2Robot(
  extra: Partial<RobotDescriptor> = {},
  power: Partial<RobotDescriptor['capabilities'][number]> = {},
): RobotDescriptor {
  const base = robotDescriptor('cr3', 6, extra);
  return {
    ...base,
    payload: { mass_kg: 1.3, center_mm: [0, 0, 60] },
    capabilities: base.capabilities.map((c) =>
      c.name === 'power'
        ? {
            ...c,
            implemented: true,
            unlocked: true,
            available: true,
            reason: null,
            message: '',
            ...power,
          }
        : c,
    ),
  };
}

const LOCK_FREE = { available: true, holder_client_id: null, holder_label: null, since_ms: null };
const LOCK_MINE = {
  available: true,
  holder_client_id: 'client-1',
  holder_label: 'This',
  since_ms: 1,
};
const LOCK_OTHER = {
  available: true,
  holder_client_id: null, // a client id is never sent to another client
  holder_label: 'Bench PC',
  since_ms: 1,
};

const HOLD: ControlView = { lock: LOCK_MINE, youHold: true, code: null, message: '' };
const SETTING_UP: ControlView = { lock: LOCK_MINE, youHold: false, code: null, message: '' };
const FREE: ControlView = { lock: LOCK_FREE, youHold: false, code: null, message: '' };
const OTHER: ControlView = { lock: LOCK_OTHER, youHold: false, code: null, message: '' };

function withControl(
  state: RobotState['state'],
  control: Partial<RobotState['control']> = {},
  extra: Partial<RobotState> = {},
): RobotState {
  const base = robotState('cr3', 6);
  return {
    ...base,
    state,
    message: `State ${state}`,
    ...extra,
    control: { ...base.control, lock: LOCK_MINE, ...control },
  };
}

function mount(
  state: RobotState,
  view: ControlView | null,
  handlers: Record<string, Handler> = {},
  robot: RobotDescriptor = phase2Robot(),
): { store: FakeLiveStore; api: ReturnType<typeof recordingApi> } {
  const store = new FakeLiveStore(bootstrap([robot]));
  store.pushState(state);
  if (view !== null) store.setControl('cr3', view);
  const api = recordingApi({
    'GET /robots/cr3/recordings': () => ({ active: null, items: [] }),
    'GET /selftest': () => ({
      running: false,
      test_id: null,
      elapsed_s: null,
      duration_s: null,
      latest: null,
    }),
    ...handlers,
  });
  render(
    <ApiProvider api={api}>
      <LiveStoreProvider store={store}>
        <App />
      </LiveStoreProvider>
    </ApiProvider>,
  );
  return { store, api };
}

const byId = (id: string): HTMLElement => screen.getByTestId(id);
const posts = (api: { sent: Recorded[] }, path: string): Recorded[] =>
  api.sent.filter((r) => r.path === path);

afterEach(() => {
  vi.useRealTimers();
});

describe('Phase 2 elements appear only when power is implemented', () => {
  it('shows no control panel, no Stop button and "Monitoring only" in Phase 1', () => {
    const store = new FakeLiveStore();
    store.pushState(robotState());
    const api = recordingApi({
      'GET /robots/cr3/recordings': () => ({ active: null, items: [] }),
      'GET /selftest': () => ({ running: false }),
    });
    render(
      <ApiProvider api={api}>
        <LiveStoreProvider store={store}>
          <App />
        </LiveStoreProvider>
      </ApiProvider>,
    );
    expect(screen.queryByTestId('panel-control')).toBeNull();
    expect(screen.queryByTestId('stop-button')).toBeNull();
    expect(byId('topbar-control').textContent).toBe('Monitoring only');
  });

  it('disables every control with the capability message when power is not available', () => {
    mount(
      withControl('powered_off'),
      HOLD,
      {},
      phase2Robot(
        {},
        {
          available: false,
          unlocked: false,
          reason: 'phase_locked',
          message: 'Phase 1 has not passed on this robot.',
        },
      ),
    );
    expect(byId('panel-control')).toBeTruthy();
    for (const id of ['power-on', 'enable', 'disable', 'clear-errors', 'payload-save']) {
      expect((byId(id) as HTMLButtonElement).disabled).toBe(true);
    }
    expect(byId('control-hint').textContent).toBe('Phase 1 has not passed on this robot.');
    expect(byId('topbar-control').textContent).toBe('Monitoring only');
  });
});

describe('who holds control', () => {
  it.each([
    [HOLD, 'You have control', 'true', 'lock-release', 'Release control'],
    [SETTING_UP, 'Control is being set up for this tab.', 'false', 'lock-take-over', 'Take Over'],
    [OTHER, 'Controlled by Bench PC', 'false', 'lock-take-over', 'Take Over'],
    [FREE, 'Nobody has control', 'false', 'lock-request', 'Take control'],
  ] as const)('shows %#', (view, text, youHold, button, label) => {
    mount(withControl('disabled'), view);
    expect(byId('topbar-control').textContent).toBe(text);
    expect(byId('topbar-control').dataset.youHold).toBe(youHold);
    expect(byId(button).textContent).toBe(label);
    for (const other of ['lock-request', 'lock-take-over', 'lock-release']) {
      if (other !== button) expect(screen.queryByTestId(other)).toBeNull();
    }
  });

  it('each lock button sends exactly one message to the store', () => {
    const a = mount(withControl('disabled'), FREE);
    fireEvent.click(byId('lock-request'));
    expect(a.store.lockCalls).toEqual(['lock_request cr3']);
    act(() => {
      a.store.setControl('cr3', OTHER);
    });
    fireEvent.click(byId('lock-take-over'));
    act(() => {
      a.store.setControl('cr3', HOLD);
    });
    fireEvent.click(byId('lock-release'));
    expect(a.store.lockCalls).toEqual(['lock_request cr3', 'take_over cr3', 'lock_release cr3']);
  });

  it('disables lock-requiring controls with the hint unless this tab holds control', () => {
    mount(withControl('powered_off'), OTHER);
    expect(byId('control-hint').textContent).toBe('Another tab has control');
    for (const id of ['power-on', 'enable', 'disable', 'clear-errors', 'payload-save']) {
      expect((byId(id) as HTMLButtonElement).disabled).toBe(true);
    }
    expect(within(byId('speed-slider')).getByRole('slider')).toHaveProperty('disabled', true);
  });

  it("while the lock is this tab's but not usable yet, says so and disables every control", () => {
    mount(withControl('powered_off'), SETTING_UP);
    expect(byId('control-hint').textContent).toBe('Control is being set up for this tab.');
    expect((byId('lock-take-over') as HTMLButtonElement).disabled).toBe(true);
    for (const id of ['power-on', 'enable', 'disable', 'clear-errors', 'payload-save']) {
      expect((byId(id) as HTMLButtonElement).disabled).toBe(true);
    }
  });

  it('shows the server message for a refused lock request', () => {
    mount(withControl('disabled'), {
      lock: LOCK_OTHER,
      youHold: false,
      code: 'lock_held',
      message: 'Bench PC has control.',
    });
    expect(byId('lock-message').textContent).toBe('Bench PC has control.');
  });

  it('does not treat the lock as held when the control socket is closed', () => {
    const { store } = mount(withControl('powered_off'), HOLD);
    expect((byId('power-on') as HTMLButtonElement).disabled).toBe(false);
    act(() => {
      store.setConnection({ control: 'closed' });
    });
    expect((byId('power-on') as HTMLButtonElement).disabled).toBe(true);
    expect(byId('topbar-control').dataset.youHold).toBe('false');
  });
});

describe('Power On, Disable, Clear Errors', () => {
  it.each([
    ['powered_off', 'power-on', '/robots/cr3/power-on'],
    ['enabled_idle', 'disable', '/robots/cr3/disable'],
    ['error', 'clear-errors', '/robots/cr3/clear-errors'],
  ] as const)('%s: %s sends one request and no confirmation', (state, id, path) => {
    const { api } = mount(withControl(state), HOLD, {
      [`POST ${path}`]: () => ({ operation_id: 'op1', kind: 'x' }),
    });
    fireEvent.click(byId(id));
    expect(api.sent).toEqual([{ method: 'POST', path, body: undefined }]);
    expect(screen.queryByTestId('confirm-dialog')).toBeNull();
  });

  it('enables each button only in its states', () => {
    const cases: [RobotState['state'], string[]][] = [
      ['powered_off', ['power-on']],
      ['disabled', ['enable']],
      ['enabled_idle', ['disable']],
      ['error', ['disable', 'clear-errors']],
      ['powering_on', []],
    ];
    const ids = ['power-on', 'enable', 'disable', 'clear-errors'];
    for (const [state, enabled] of cases) {
      const view = mount(withControl(state), HOLD);
      for (const id of ids) {
        expect((byId(id) as HTMLButtonElement).disabled, `${state} ${id}`).toBe(
          !enabled.includes(id),
        );
      }
      view.store.stop();
      document.body.replaceChildren();
    }
  });

  it('disables everything while an operation is pending and shows its progress', () => {
    mount(
      withControl('powering_on', {
        operation: { operation_id: 'op1', kind: 'power_on', started_ms: 0, timeout_s: 30 },
      }),
      HOLD,
    );
    const status = byId('operation-status');
    expect(status.dataset.kind).toBe('power_on');
    expect(status.textContent).toContain('Powering on');
    expect(within(status).getByRole('progressbar').getAttribute('aria-valuemax')).toBe('30');
    for (const id of ['power-on', 'enable', 'disable', 'clear-errors']) {
      expect((byId(id) as HTMLButtonElement).disabled).toBe(true);
    }
  });

  it('shows a refusal with the server message and never sends the request again', async () => {
    const { api } = mount(withControl('powered_off'), HOLD, {
      'POST /robots/cr3/power-on': refuse('state_refused', 'The robot is not powered off.'),
    });
    fireEvent.click(byId('power-on'));
    await waitFor(() => {
      expect(byId('control-error').textContent).toContain('The robot is not powered off.');
    });
    await new Promise((resolve) => setTimeout(resolve, 50));
    expect(posts(api, '/robots/cr3/power-on')).toHaveLength(1);
  });

  it('shows the last operation result with its code in words', () => {
    const store = new FakeLiveStore(bootstrap([phase2Robot()]));
    store.pushState(withControl('error'));
    store.setControl('cr3', HOLD);
    store.setEvents([
      noticeEvent(1, {
        kind: 'operation',
        robot_id: 'cr3',
        data: {
          operation_id: 'op1',
          op: 'enable',
          what: 'failed',
          code: 'timeout',
          client_id: 'client-1',
          origin: 'operator',
        },
      } as never),
    ]);
    render(
      <ApiProvider
        api={recordingApi({
          'GET /robots/cr3/recordings': () => ({ active: null, items: [] }),
          'GET /selftest': () => ({ running: false }),
        })}
      >
        <LiveStoreProvider store={store}>
          <App />
        </LiveStoreProvider>
      </ApiProvider>,
    );
    const status = byId('operation-status');
    expect(status.dataset.result).toBe('failed');
    expect(status.dataset.code).toBe('timeout');
    expect(status.textContent).toBe('Enable failed: the robot did not confirm in time.');
  });
});

describe('a disabled button of the row says why (ruling 152(f))', () => {
  it('names the state each button does not allow, and nothing for the ones that are allowed', () => {
    mount(withControl('enabled_idle'), HOLD);
    expect(byId('control-hint-power-on').textContent).toBe(
      'The robot is enabled idle. Power On needs the robot to be powered off.',
    );
    expect(byId('control-hint-clear-errors').textContent).toBe(
      'The robot is enabled idle. Clear Errors needs the robot to be error.',
    );
    expect(byId('control-hint-enable').textContent).toBe(
      'The robot is enabled idle. Enable needs the robot to be disabled, enabled unclaimed, paused or stop latched.',
    );
    expect(screen.queryByTestId('control-hint-disable')).toBeNull();
    expect(byId('power-on')).toHaveProperty('disabled', true);
    expect(byId('enable')).toHaveProperty('disabled', true);
  });

  it('says an operation is in progress for every button', () => {
    mount(
      withControl('disabled', {
        operation: { kind: 'enable', operation_id: 'o1', started_ms: 0, timeout_s: 10 } as never,
      }),
      HOLD,
    );
    for (const id of ['power-on', 'enable', 'disable', 'clear-errors']) {
      expect(byId(`control-hint-${id}`).textContent, id).toBe('An operation is in progress.');
    }
  });

  it('shows the control words and no state words when this tab does not hold control', () => {
    mount(withControl('enabled_idle'), OTHER);
    expect(byId('control-hint').textContent).toBe('Another tab has control');
    expect(screen.queryByTestId('control-hint-power-on')).toBeNull();
  });
});

describe('Enable', () => {
  const MESSAGE =
    'Enable the arm? It will hold its position under power. Payload 1.3 kg at (0, 0, 60) mm will be set. Keep clear of the arm and keep the E-stop within reach.';
  const handlers = {
    'POST /robots/cr3/confirmations': () => ({
      token: 'tok-1',
      action: 'enable',
      message: MESSAGE,
      expires_in_s: 30,
    }),
    'POST /robots/cr3/enable': () => ({ operation_id: 'op1', kind: 'enable' }),
  };

  it('asks the server for a token, shows its message, and sends the token once on confirm', async () => {
    const { api } = mount(withControl('disabled'), HOLD, handlers);
    fireEvent.click(byId('enable'));
    await waitFor(() => {
      expect(byId('confirm-enable').textContent).toBe(MESSAGE);
    });
    expect(api.sent).toEqual([
      { method: 'POST', path: '/robots/cr3/confirmations', body: { action: 'enable' } },
    ]);
    fireEvent.click(
      within(screen.getByRole('alertdialog')).getByRole('button', { name: 'Enable' }),
    );
    await waitFor(() => {
      expect(posts(api, '/robots/cr3/enable')).toHaveLength(1);
    });
    expect(posts(api, '/robots/cr3/enable')[0]?.body).toEqual({ confirm_token: 'tok-1' });
    expect(screen.queryByTestId('confirm-enable')).toBeNull();
  });

  it('sends nothing on cancel', async () => {
    const { api } = mount(withControl('disabled'), HOLD, handlers);
    fireEvent.click(byId('enable'));
    await waitFor(() => {
      byId('confirm-enable');
    });
    fireEvent.click(
      within(screen.getByRole('alertdialog')).getByRole('button', { name: 'Cancel' }),
    );
    expect(screen.queryByTestId('confirm-enable')).toBeNull();
    expect(posts(api, '/robots/cr3/enable')).toHaveLength(0);
  });

  it('shows a void token refusal and does not ask again by itself', async () => {
    const { api } = mount(withControl('disabled'), HOLD, {
      ...handlers,
      'POST /robots/cr3/enable': refuse('confirmation_void', 'The confirmation has expired.'),
    });
    fireEvent.click(byId('enable'));
    await waitFor(() => {
      byId('confirm-enable');
    });
    fireEvent.click(
      within(screen.getByRole('alertdialog')).getByRole('button', { name: 'Enable' }),
    );
    await waitFor(() => {
      expect(byId('control-error').textContent).toContain('The confirmation has expired.');
    });
    expect(posts(api, '/robots/cr3/enable')).toHaveLength(1);
    expect(posts(api, '/robots/cr3/confirmations')).toHaveLength(1);
  });

  const LATCH = { stop: { latched: true, phase: 'planned_stop', cause: 'operator' } } as const;
  const confirmButton = (): HTMLButtonElement =>
    within(screen.getByRole('alertdialog')).getByRole('button', { name: 'Enable' });

  it('the dialog stays and is not disabled when Stop is latched while it is open (ruling 152(a))', async () => {
    const { store, api } = mount(withControl('disabled'), HOLD, handlers);
    fireEvent.click(byId('enable'));
    await waitFor(() => {
      byId('confirm-enable');
    });
    act(() => {
      store.pushState(withControl('stop_latched', LATCH));
    });
    expect(byId('confirm-enable').textContent).toBe(MESSAGE);
    expect(screen.queryByTestId('confirm-unavailable')).toBeNull();
    expect(confirmButton().disabled).toBe(false);
    fireEvent.click(confirmButton());
    await waitFor(() => {
      expect(posts(api, '/robots/cr3/enable')).toHaveLength(1);
    });
  });

  it('Enable under a latched Stop at rest can be asked for and confirmed', async () => {
    const { api } = mount(withControl('stop_latched', LATCH), HOLD, handlers);
    fireEvent.click(byId('enable'));
    await waitFor(() => {
      byId('confirm-enable');
    });
    expect(confirmButton().disabled).toBe(false);
    fireEvent.click(confirmButton());
    await waitFor(() => {
      expect(posts(api, '/robots/cr3/enable')).toHaveLength(1);
    });
  });

  it('the dialog stays when control is lost: the confirm is off, with the reason, and Cancel closes', async () => {
    const { store, api } = mount(withControl('disabled'), HOLD, handlers);
    fireEvent.click(byId('enable'));
    await waitFor(() => {
      byId('confirm-enable');
    });
    act(() => {
      store.setControl('cr3', OTHER);
    });
    expect(byId('confirm-enable')).toBeTruthy();
    expect(confirmButton().disabled).toBe(true);
    expect(byId('confirm-unavailable').textContent).toBe('Another tab has control');
    fireEvent.click(confirmButton());
    expect(posts(api, '/robots/cr3/enable')).toHaveLength(0);
    fireEvent.click(
      within(screen.getByRole('alertdialog')).getByRole('button', { name: 'Cancel' }),
    );
    expect(screen.queryByTestId('confirm-enable')).toBeNull();
  });

  it('the dialog stays when the confirmation has expired: the confirm is off, with the words', async () => {
    const { api } = mount(withControl('disabled'), HOLD, {
      ...handlers,
      'POST /robots/cr3/confirmations': () => ({
        token: 'tok-1',
        action: 'enable',
        message: MESSAGE,
        expires_in_s: 0.05,
      }),
    });
    fireEvent.click(byId('enable'));
    await waitFor(() => {
      byId('confirm-enable');
    });
    await waitFor(() => {
      expect(byId('confirm-unavailable').textContent).toBe(
        'The confirmation has expired. Cancel and ask again.',
      );
    });
    expect(confirmButton().disabled).toBe(true);
    fireEvent.click(confirmButton());
    expect(posts(api, '/robots/cr3/enable')).toHaveLength(0);
  });

  it('a refusal from the server for the confirmation shows its message', async () => {
    const { api } = mount(withControl('disabled'), HOLD, {
      'POST /robots/cr3/confirmations': refuse('not_at_rest', 'The arm is not at rest.'),
    });
    fireEvent.click(byId('enable'));
    await waitFor(() => {
      expect(byId('control-error').textContent).toContain('The arm is not at rest.');
    });
    expect(screen.queryByTestId('confirm-enable')).toBeNull();
    expect(posts(api, '/robots/cr3/confirmations')).toHaveLength(1);
  });
});

describe('speed slider', () => {
  it('sends the fraction once, on release, and shows the two speeds', async () => {
    const { api } = mount(withControl('enabled_idle', { speed_fraction: 0.25 }), HOLD, {
      'PUT /robots/cr3/speed': (body) => ({
        fraction: (body as { fraction: number }).fraction,
        joint_speed_deg_s: 30,
        tool_speed_mm_s: 50,
      }),
    });
    expect(byId('speed-slider').dataset.fraction).toBe('0.25');
    expect(byId('speed-readout').textContent).toContain('15.0 deg/s');
    const input = within(byId('speed-slider')).getByRole('slider');
    expect(input.getAttribute('min')).toBe('5');
    expect(input.getAttribute('max')).toBe('100');
    fireEvent.change(input, { target: { value: '50' } });
    fireEvent.change(input, { target: { value: '55' } });
    fireEvent.change(input, { target: { value: '50' } });
    expect(api.sent).toHaveLength(0);
    fireEvent.pointerUp(byId('speed-slider'));
    await waitFor(() => {
      expect(byId('speed-readout').textContent).toContain('30.0 deg/s');
    });
    expect(api.sent).toEqual([
      { method: 'PUT', path: '/robots/cr3/speed', body: { fraction: 0.5 } },
    ]);
    expect(byId('speed-readout').textContent).toContain('50.0 mm/s');
    expect(byId('speed-slider').dataset.fraction).toBe('0.50');
  });

  it('sends nothing on release when the value did not change, and does not repeat a refusal', async () => {
    const { api } = mount(withControl('enabled_idle', { speed_fraction: 0.25 }), HOLD, {
      'PUT /robots/cr3/speed': refuse('invalid_request', 'Speed is out of range.', 422),
    });
    const input = within(byId('speed-slider')).getByRole('slider');
    fireEvent.pointerUp(byId('speed-slider'));
    expect(api.sent).toHaveLength(0);
    fireEvent.change(input, { target: { value: '80' } });
    fireEvent.pointerUp(byId('speed-slider'));
    await waitFor(() => {
      expect(byId('control-error').textContent).toContain('Speed is out of range.');
    });
    fireEvent.pointerUp(byId('speed-slider'));
    expect(api.sent).toHaveLength(1);
    expect(byId('speed-slider').dataset.fraction).toBe('0.25');
  });
});

describe('Stop', () => {
  it('is in the Stop region, enabled, and works with no control lock', () => {
    const { api } = mount(withControl('enabled_idle'), OTHER, {
      'POST /stop': () => ({ robots: [] }),
    });
    const button = byId('stop-button') as HTMLButtonElement;
    expect(byId('stop-region').contains(button)).toBe(true);
    expect(button.disabled).toBe(false);
    fireEvent.pointerDown(button, { button: 0 });
    fireEvent.click(button);
    expect(api.sent).toHaveLength(1);
    expect(api.sent[0]?.method).toBe('POST');
    expect(api.sent[0]?.path).toBe('/stop');
    expect(api.sent[0]?.body).toBeUndefined();
  });

  it('is present with the control panel absent, in a tab that never held control', () => {
    mount(withControl('disabled'), null, { 'POST /stop': () => ({ robots: [] }) });
    expect((byId('stop-button') as HTMLButtonElement).disabled).toBe(false);
  });

  it('stays enabled and in the Stop region while a confirmation dialog is open', async () => {
    mount(withControl('disabled'), HOLD, {
      'POST /robots/cr3/confirmations': () => ({
        token: 't',
        action: 'enable',
        message: 'Enable the arm?',
        expires_in_s: 30,
      }),
    });
    fireEvent.click(byId('enable'));
    await waitFor(() => {
      byId('confirm-enable');
    });
    const stop = byId('stop-button') as HTMLButtonElement;
    expect(stop.disabled).toBe(false);
    expect(stop.closest('[inert]')).toBeNull();
    expect(byId('stop-region').closest('[inert]')).toBeNull();
  });

  it('shows the unconfirmed text after 1 s without an answer, and never sends again', () => {
    vi.useFakeTimers();
    const { api } = mount(withControl('enabled_idle'), HOLD, { 'POST /stop': NEVER });
    fireEvent.pointerDown(byId('stop-button'), { button: 0 });
    expect(screen.queryByTestId('stop-unconfirmed')).toBeNull();
    act(() => {
      vi.advanceTimersByTime(999);
    });
    expect(screen.queryByTestId('stop-unconfirmed')).toBeNull();
    act(() => {
      vi.advanceTimersByTime(2);
    });
    expect(byId('stop-unconfirmed').textContent).toContain(
      'The server did not confirm Stop. Use the emergency stop button.',
    );
    act(() => {
      vi.advanceTimersByTime(10_000);
    });
    expect(api.sent).toHaveLength(1);
  });

  it('shows the unconfirmed text at once when the request fails', async () => {
    const { api } = mount(withControl('enabled_idle'), HOLD, {
      'POST /stop': refuse('internal', 'Boom.', 500),
    });
    fireEvent.pointerDown(byId('stop-button'), { button: 0 });
    await waitFor(() => {
      byId('stop-unconfirmed');
    });
    expect(api.sent).toHaveLength(1);
  });

  it('never calls the software Stop a safety function', () => {
    mount(withControl('enabled_idle'), HOLD, { 'POST /stop': () => ({ robots: [] }) });
    const text = document.body.textContent;
    expect(text).not.toMatch(/(software stop|dashboard's stop)\s+(is|as)\s+(a|the)\s+safety/i);
    expect(byId('stop-button').getAttribute('title')).toContain(
      'physical E-stop is the safety device',
    );
  });
});

describe('Stop latch, Clear Stop and the E-stop instruction', () => {
  const latched = (phase: 'planned_stop' | 'at_rest' | 'estop_required'): RobotState =>
    withControl('stop_latched', { stop: { latched: true, phase, cause: 'operator' } });

  it('shows the phase and cause, and enables Clear Stop only at rest with the lock', () => {
    const a = mount(latched('planned_stop'), HOLD);
    expect(byId('stop-status').dataset.phase).toBe('planned_stop');
    expect(byId('stop-status').dataset.cause).toBe('operator');
    expect(byId('stop-status').textContent).toContain('Stop was pressed');
    expect((byId('clear-stop') as HTMLButtonElement).disabled).toBe(true);
    act(() => {
      a.store.pushState(latched('at_rest'));
    });
    expect(byId('stop-status').dataset.phase).toBe('at_rest');
    expect((byId('clear-stop') as HTMLButtonElement).disabled).toBe(false);
    act(() => {
      a.store.setControl('cr3', OTHER);
    });
    expect((byId('clear-stop') as HTMLButtonElement).disabled).toBe(true);
  });

  it('Clear Stop sends one request', () => {
    const { api } = mount(latched('at_rest'), HOLD, {
      'POST /robots/cr3/clear-stop': () => undefined,
    });
    fireEvent.click(byId('clear-stop'));
    expect(api.sent).toEqual([{ method: 'POST', path: '/robots/cr3/clear-stop', body: undefined }]);
  });

  it('shows neither Clear Stop nor the status when there is no latch', () => {
    mount(withControl('enabled_idle'), HOLD);
    expect(screen.queryByTestId('clear-stop')).toBeNull();
    expect(screen.queryByTestId('stop-status')).toBeNull();
    expect(screen.queryByTestId('estop-overlay')).toBeNull();
  });

  it('covers the page with the instruction at estop_required and leaves Stop usable', () => {
    mount(latched('estop_required'), HOLD, { 'POST /stop': () => ({ robots: [] }) });
    expect(byId('estop-overlay').textContent).toContain(
      "The arm has not stopped. Press the emergency stop button now. The dashboard's Stop did not stop it.",
    );
    expect(byId('stop-status').dataset.phase).toBe('estop_required');
    const stop = byId('stop-button') as HTMLButtonElement;
    expect(stop.disabled).toBe(false);
    expect(byId('estop-overlay').contains(stop)).toBe(false);
    expect(byId('estop-overlay').closest('.app-shell__stop')).toBeNull();
  });

  it('removes the instruction when the phase moves on', () => {
    const { store } = mount(latched('estop_required'), HOLD);
    act(() => {
      store.pushState(latched('at_rest'));
    });
    expect(screen.queryByTestId('estop-overlay')).toBeNull();
  });
});

describe('Stop only where the dashboard has command (ruling 167)', () => {
  const LOCKED = {
    available: false,
    unlocked: false,
    reason: 'phase_locked' as const,
    message: 'Phase 1 has not passed on this robot.',
  };
  const estop = (robotId: string): RobotState => ({
    ...withControl('stop_latched', {
      stop: { latched: true, phase: 'estop_required', cause: 'operator' },
    }),
    robot_id: robotId,
  });

  function mountMany(robots: RobotDescriptor[], states: RobotState[]): void {
    const store = new FakeLiveStore(bootstrap(robots));
    for (const s of states) store.pushState(s);
    render(
      <ApiProvider
        api={recordingApi({
          'GET /robots/cr3/recordings': () => ({ active: null, items: [] }),
          'GET /selftest': () => ({ running: false }),
          'POST /stop': () => ({ robots: [] }),
        })}
      >
        <LiveStoreProvider store={store}>
          <App />
        </LiveStoreProvider>
      </ApiProvider>,
    );
  }

  it('shows the monitoring text, not the button, when power is implemented but not available', () => {
    mount(estop('cr3'), HOLD, {}, phase2Robot({}, LOCKED));
    expect(screen.queryByTestId('stop-button')).toBeNull();
    expect(byId('stop-region').textContent).toBe(
      'Monitoring only. This dashboard is not controlling the robot. To stop the robot use the physical E-stop.',
    );
    // Neither the Stop status, Clear Stop nor the E-stop instruction is drawn for such a robot.
    expect(screen.queryByTestId('stop-status')).toBeNull();
    expect(screen.queryByTestId('clear-stop')).toBeNull();
    expect(screen.queryByTestId('estop-overlay')).toBeNull();
  });

  it('says "all robots" when every robot has power available', () => {
    mountMany(
      [phase2Robot(), { ...phase2Robot(), id: 'cr3b', name: 'Robot cr3b' }],
      [withControl('disabled'), { ...withControl('disabled'), robot_id: 'cr3b' }],
    );
    expect(byId('stop-button').textContent).toContain('all robots');
    expect(byId('stop-button').getAttribute('aria-label')).toBe('Stop all robots');
    const describedBy = byId('stop-button').getAttribute('aria-describedby') ?? '';
    expect(document.getElementById(describedBy)?.textContent).toBe(
      'Software stop. The physical E-stop is the safety device.',
    );
  });

  it('says how many of how many and names them when robots are mixed', () => {
    mountMany(
      [phase2Robot({}, LOCKED), { ...phase2Robot(), id: 'cr3b', name: 'Robot cr3b' }],
      [estop('cr3'), estop('cr3b')],
    );
    const button = byId('stop-button');
    expect(button.textContent).toContain('1 of 2 robots');
    expect(button.textContent).not.toContain('all robots');
    expect(button.getAttribute('aria-label')).toBe('Stop 1 of 2 robots');
    const describedBy = button.getAttribute('aria-describedby') ?? '';
    const description = document.getElementById(describedBy)?.textContent ?? '';
    expect(description).toBe(
      'Software stop for Robot cr3b only; Robot cr3 can be stopped only with the physical E-stop. The physical E-stop is the safety device.',
    );
    expect(button.getAttribute('title')).toBe(
      'Software stop. The physical E-stop is the safety device.',
    );
    // The E-stop instruction is drawn for the robot with power only.
    const overlays = screen.getAllByTestId('estop-overlay');
    expect(overlays).toHaveLength(1);
    expect(overlays[0]?.textContent).toContain('Robot cr3b');
    // The selected robot (cr3) has no power: no Stop status, no Clear Stop.
    expect(screen.queryByTestId('stop-status')).toBeNull();
    expect(screen.queryByTestId('clear-stop')).toBeNull();
  });
});

describe('external control', () => {
  const external = withControl('external_control', {
    external_latched: true,
    external_reason: 'disabled_elsewhere',
  });

  it('shows the message and acknowledges once', () => {
    const { api } = mount(external, HOLD, {
      'POST /robots/cr3/external-control/acknowledge': () => undefined,
    });
    expect(byId('banner-external').textContent).toContain(
      'Something other than this dashboard changed the robot (it was disabled from somewhere else). The dashboard is read-only until you acknowledge this and enable again.',
    );
    fireEvent.click(byId('external-acknowledge'));
    expect(api.sent).toEqual([
      { method: 'POST', path: '/robots/cr3/external-control/acknowledge', body: undefined },
    ]);
  });

  it('disables Acknowledge without the lock', () => {
    mount(external, OTHER);
    expect((byId('external-acknowledge') as HTMLButtonElement).disabled).toBe(true);
  });

  it('is absent when nothing is latched', () => {
    mount(withControl('enabled_idle'), HOLD);
    expect(screen.queryByTestId('banner-external')).toBeNull();
  });
});

describe('payload', () => {
  it('shows the configured and reported payload, saves once, and shows the restart note', async () => {
    const { api } = mount(withControl('disabled'), HOLD, {
      'PUT /robots/cr3/config/payload': () => ({
        saved: true,
        restart_required: true,
        backup_path: null,
      }),
    });
    expect(byId('payload-configured').textContent).toContain('1.3 kg at (0, 0, 60) mm');
    expect(byId('payload-reported').textContent).toContain('0 kg at (0, 0, 0) mm');
    expect(byId('payload-note').textContent).toBe('Takes effect when the dashboard is restarted.');
    expect((byId('payload-mass') as HTMLInputElement).value).toBe('1.3');
    expect((byId('payload-cz') as HTMLInputElement).value).toBe('60');
    fireEvent.change(byId('payload-mass'), { target: { value: '2' } });
    fireEvent.change(byId('payload-cx'), { target: { value: '5' } });
    fireEvent.click(byId('payload-save'));
    await waitFor(() => {
      expect(byId('payload-saved').textContent).toContain(
        'Takes effect when the dashboard is restarted.',
      );
    });
    expect(api.sent).toEqual([
      {
        method: 'PUT',
        path: '/robots/cr3/config/payload',
        body: { mass_kg: 2, center_mm: [5, 0, 60] },
      },
    ]);
  });

  it('sends nothing for a field that is not a number', () => {
    const { api } = mount(withControl('disabled'), HOLD);
    fireEvent.change(byId('payload-mass'), { target: { value: '' } });
    fireEvent.click(byId('payload-save'));
    expect(api.sent).toHaveLength(0);
    expect(byId('payload-problem').textContent).toBe('Enter a number in every field.');
  });

  it('shows the server message for a refused save', async () => {
    mount(withControl('disabled'), HOLD, {
      'PUT /robots/cr3/config/payload': refuse('invalid_request', 'Mass must be 0 to 3 kg.', 422),
    });
    fireEvent.click(byId('payload-save'));
    await waitFor(() => {
      expect(byId('control-error').textContent).toContain('Mass must be 0 to 3 kg.');
    });
  });
});

describe('simulator additions and keys', () => {
  it('sends the fake-robot operations, each once', async () => {
    const ok = (): { ok: boolean; result: null; error: null } => ({
      ok: true,
      result: null,
      error: null,
    });
    const { api } = mount(withControl('disabled'), HOLD, { 'POST /sim/cr3/control': ok });
    const sims: [string, string][] = [
      ['sim-estop-press', 'press_estop'],
      ['sim-estop-release', 'release_estop'],
      ['sim-external-disable', 'set_power'],
      ['sim-external-speed', 'set_speed_ratio'],
    ];
    for (const [id, op] of sims) {
      fireEvent.click(byId(id));
      await waitFor(() => {
        expect(api.sent.some((r) => (r.body as { op?: string } | undefined)?.op === op)).toBe(true);
      });
    }
    fireEvent.click(within(byId('sim-drift')).getByRole('switch'));
    fireEvent.click(within(byId('sim-stop-ignored')).getByRole('switch'));
    await waitFor(() => {
      expect(api.sent.filter((r) => (r.body as { op?: string }).op === 'set_fault')).toHaveLength(
        2,
      );
    });
    const ops = api.sent.map((r) => r.body as { op: string; args: unknown });
    expect(ops.find((o) => o.op === 'set_power')?.args).toEqual({ powered: true, enabled: false });
    expect(ops.find((o) => o.op === 'set_joint_speeds')?.args).toEqual({
      speeds_deg_s: [5, 0, 0, 0, 0, 0],
    });
    expect(ops.filter((o) => o.op === 'press_estop')).toHaveLength(1);
  });

  it('no key starts anything', () => {
    const { api, store } = mount(withControl('powered_off'), HOLD);
    for (const key of ['Enter', ' ', 'e', 'p', 's', 'Escape', 'F2']) {
      fireEvent.keyDown(document.body, { key });
      fireEvent.keyUp(document.body, { key });
    }
    expect(api.sent).toHaveLength(0);
    expect(store.lockCalls).toHaveLength(0);
  });
});
