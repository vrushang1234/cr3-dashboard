/**
 * The focus rule (ruling 136(c), 138(a)): the press that gives the browser window its focus never
 * commands the robot, on any control. One capture-phase guard on the window (`installFocusGuard`,
 * installed here as `main.tsx` installs it) swallows a pointer press that arrives while the
 * document has no focus, and the mouse events and the click that follow it, on a button, switch,
 * slider, checkbox, radio or select that is not marked `data-press-free`.
 *
 * `document.hasFocus` is mocked. Every test installs the guard on this window and removes it.
 */
import { act, cleanup, fireEvent, render, screen, within } from '@testing-library/react';
import { useState, type ReactElement } from 'react';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import type { ApiClient } from '../../src/api/client.ts';
import type { RobotDescriptor, RobotState } from '../../src/api/types.ts';
import { App, RefusalPage } from '../../src/app/App.tsx';
import { Button, Slider, Toggle } from '../../src/components/controls.tsx';
import { ConfirmDialog } from '../../src/components/ConfirmDialog.tsx';
import { HoldButton } from '../../src/components/HoldButton.tsx';
import { PRESS_FREE_ATTRIBUTE, installFocusGuard } from '../../src/lib/focusGuard.ts';
import { ApiProvider, LiveStoreProvider } from '../../src/live/hooks.ts';
import type { ControlView } from '../../src/live/store.ts';
import { JogPanel } from '../../src/panels/jog/JogPanel.tsx';
import { StopButton } from '../../src/shell/StopButton.tsx';
import { FakeLiveStore } from './live/fakeStore.ts';
import { bootstrap, robotDescriptor, robotState } from './live/fixtures.ts';

let hasFocus = true;
let uninstall: () => void = () => undefined;

beforeEach(() => {
  hasFocus = true;
  vi.spyOn(document, 'hasFocus').mockImplementation(() => hasFocus);
  uninstall = installFocusGuard();
});
afterEach(() => {
  uninstall();
});

const EVENTS = ['pointerdown', 'mousedown', 'pointerup', 'mouseup', 'click'] as const;

/** Records which of the five events of a press reach `el` itself (target phase, after the guard). */
function watchEvents(el: Element): string[] {
  const seen: string[] = [];
  for (const type of EVENTS) {
    el.addEventListener(type, () => {
      seen.push(type);
    });
  }
  return seen;
}

interface Press {
  /** `fireEvent` returned false: the event was cancelled (a real slider's thumb would not move). */
  prevented: Record<string, boolean>;
}

/** A real mouse press and release: pointerdown, mousedown, pointerup, mouseup, click. */
function fullPress(el: Element, focus: boolean): Press {
  hasFocus = focus;
  const init = { pointerId: 1, isPrimary: true, button: 0, pointerType: 'mouse' };
  const prevented: Record<string, boolean> = {};
  prevented.pointerdown = !fireEvent.pointerDown(el, { ...init, buttons: 1 });
  prevented.mousedown = !fireEvent.mouseDown(el, { button: 0, buttons: 1 });
  prevented.pointerup = !fireEvent.pointerUp(el, { ...init, buttons: 0 });
  prevented.mouseup = !fireEvent.mouseUp(el, { button: 0 });
  prevented.click = !fireEvent.click(el, { button: 0 });
  return { prevented };
}

// ------------------------------------------------------------------------------------------------
// One guarded control of each kind

interface Kind {
  name: string;
  /** Renders the control; returns the element a press lands on and the count of what it did. */
  render: () => { el: Element; effects: () => number; done?: () => void };
  /** What a real press with focus does to the control in a browser, where jsdom has no default. */
  act: (el: Element) => void;
}

function stepKind(): Kind {
  return {
    name: 'a jog step button',
    render: () => {
      const robot = jogRobot();
      const store = new FakeLiveStore(bootstrap([robot]));
      store.pushState(jogState());
      store.setControl('cr3', HOLD);
      const sent: string[] = [];
      const api = recordingApi(sent);
      render(
        <ApiProvider api={api}>
          <LiveStoreProvider store={store}>
            <JogPanel robot={robot} />
          </LiveStoreProvider>
        </ApiProvider>,
      );
      const el = screen.getByTestId('step-x-plus');
      return { el, effects: () => sent.length + store.motionCalls.length };
    },
    act: () => undefined,
  };
}

const KINDS: Kind[] = [
  {
    name: 'a shared Button',
    render: () => {
      const onClick = vi.fn();
      render(<Button onClick={onClick}>Go</Button>);
      return {
        el: screen.getByRole('button', { name: 'Go' }),
        effects: () => onClick.mock.calls.length,
      };
    },
    act: () => undefined,
  },
  {
    name: 'a [role=switch] toggle',
    render: () => {
      const onChange = vi.fn();
      render(<Toggle label="Option" checked={false} onChange={onChange} />);
      return { el: screen.getByRole('switch'), effects: () => onChange.mock.calls.length };
    },
    act: () => undefined,
  },
  {
    name: 'a range slider',
    render: () => {
      const onChange = vi.fn();
      render(<Slider label="Speed" value={5} min={0} max={10} onChange={onChange} />);
      return { el: screen.getByRole('slider'), effects: () => onChange.mock.calls.length };
    },
    // The thumb's move: in a browser the default action of the press, which the guard cancels.
    act: (el) => {
      fireEvent.change(el, { target: { value: '7' } });
    },
  },
  {
    name: 'a hold-to-run button',
    render: () => {
      const onStart = vi.fn();
      render(
        <HoldButton onStart={onStart} onHeartbeat={() => undefined} onStop={() => undefined}>
          J1 +
        </HoldButton>,
      );
      return {
        el: screen.getByRole('button', { name: /J1/ }),
        effects: () => onStart.mock.calls.length,
      };
    },
    act: () => undefined,
  },
  stepKind(),
  {
    name: "a dialog's confirm button in its portal",
    render: () => {
      const onConfirm = vi.fn();
      render(
        <ConfirmDialog
          open
          title="Sure?"
          confirmLabel="Do it"
          onConfirm={onConfirm}
          onCancel={() => undefined}
        >
          body
        </ConfirmDialog>,
      );
      return {
        el: within(screen.getByRole('alertdialog')).getByRole('button', { name: 'Do it' }),
        effects: () => onConfirm.mock.calls.length,
      };
    },
    act: () => undefined,
  },
];

describe('the focus guard on a guarded control of each kind', () => {
  it.each(KINDS)(
    '$name: with no focus the press, mouse events and click never arrive, nothing happens',
    (kind) => {
      const { el, effects } = kind.render();
      const seen = watchEvents(el);
      const { prevented } = fullPress(el, false);
      expect(seen).toEqual([]);
      expect(effects()).toBe(0);
      // The press and the mouse down are cancelled: a slider's thumb does not move, nothing is focused.
      expect(prevented.pointerdown).toBe(true);
      expect(prevented.mousedown).toBe(true);
      expect(prevented.click).toBe(true);
    },
  );

  it.each(KINDS)('$name: the NEXT press, with focus, works at once', (kind) => {
    const { el, effects } = kind.render();
    const seen = watchEvents(el);
    fullPress(el, false);
    expect(effects()).toBe(0);
    fullPress(el, true);
    kind.act(el);
    expect(seen).toEqual([...EVENTS]);
    expect(effects()).toBeGreaterThan(0);
  });

  it.each(KINDS)(
    '$name: a pointerdown with no focus and no click, then a focused press',
    (kind) => {
      const { el, effects } = kind.render();
      const seen = watchEvents(el);
      hasFocus = false;
      fireEvent.pointerDown(el, { pointerId: 1, isPrimary: true, button: 0, buttons: 1 });
      expect(seen).toEqual([]);
      // The flag is for the press just swallowed: the next press recomputes it.
      fullPress(el, true);
      kind.act(el);
      expect(seen).toEqual([...EVENTS]);
      expect(effects()).toBeGreaterThan(0);
    },
  );

  it.each(KINDS)(
    '$name: a keydown clears a stale flag, so a keyboard click is not swallowed',
    (kind) => {
      const { el } = kind.render();
      const seen = watchEvents(el);
      hasFocus = false;
      fireEvent.pointerDown(el, { pointerId: 1, isPrimary: true, button: 0, buttons: 1 });
      hasFocus = true;
      fireEvent.keyDown(el, { key: 'Enter' });
      fireEvent.click(el, { detail: 0 });
      expect(seen).toEqual(['click']);
    },
  );

  it.each(KINDS)('$name: a click after a swallowed whole press is not swallowed too', (kind) => {
    const { el } = kind.render();
    const seen = watchEvents(el);
    fullPress(el, false);
    expect(seen).toEqual([]);
    // The swallowed press's click ended the flag: a click that belongs to no swallowed press passes.
    hasFocus = true;
    fireEvent.click(el, { detail: 0 });
    expect(seen).toEqual(['click']);
  });

  it('a swallowed press does not swallow the press on an exempt control that follows it', () => {
    render(
      <>
        <Button>Guarded</Button>
        <Button data-press-free="">Free</Button>
      </>,
    );
    const free = screen.getByRole('button', { name: 'Free' });
    const seen = watchEvents(free);
    fireEvent.pointerDown(screen.getByRole('button', { name: 'Guarded' }), {
      pointerId: 1,
      isPrimary: true,
      button: 0,
    });
    fullPress(free, false);
    expect(seen).toEqual([...EVENTS]);
  });

  it('text fields are not guarded: typing needs focus anyway and sends nothing', () => {
    render(<input type="text" aria-label="name" />);
    const field = screen.getByLabelText('name');
    const seen = watchEvents(field);
    fullPress(field, false);
    expect(seen).toEqual([...EVENTS]);
  });
});

describe('the exempt controls work at the very first press, without focus', () => {
  it('Stop latches on the first press', () => {
    const onStop = vi.fn();
    render(<StopButton onStop={onStop} />);
    const stop = screen.getByRole('button', { name: /^Stop/ });
    const seen = watchEvents(stop);
    fullPress(stop, false);
    expect(seen).toEqual([...EVENTS]);
    expect(onStop).toHaveBeenCalledTimes(1);
  });

  it("a dialog's Cancel closes it on the first press", () => {
    function Page(): ReactElement {
      const [open, setOpen] = useState(true);
      return (
        <ConfirmDialog
          open={open}
          title="Sure?"
          confirmLabel="Do it"
          onConfirm={() => undefined}
          onCancel={() => {
            setOpen(false);
          }}
        >
          body
        </ConfirmDialog>
      );
    }
    render(<Page />);
    fullPress(
      within(screen.getByRole('alertdialog')).getByRole('button', { name: 'Cancel' }),
      false,
    );
    expect(screen.queryByRole('alertdialog')).toBeNull();
  });

  it('the refusal page Reload gets its first press (the page is reloaded by the browser, not here)', () => {
    render(<RefusalPage refusal={{ kind: 'stale_build', message: 'x' } as never} />);
    const reload = screen.getByTestId('refusal-reload');
    const seen: string[] = [];
    for (const type of ['pointerdown', 'mousedown', 'pointerup', 'mouseup'] as const) {
      reload.addEventListener(type, () => seen.push(type));
    }
    hasFocus = false;
    fireEvent.pointerDown(reload, { pointerId: 1, isPrimary: true, button: 0 });
    fireEvent.mouseDown(reload, { button: 0 });
    fireEvent.pointerUp(reload, { pointerId: 1, isPrimary: true, button: 0 });
    fireEvent.mouseUp(reload, { button: 0 });
    expect(seen).toEqual(['pointerdown', 'mousedown', 'pointerup', 'mouseup']);
  });
});

// ------------------------------------------------------------------------------------------------
// The whole application

const LOCK_MINE = { available: true, holder_client_id: 'c1', holder_label: 'This', since_ms: 1 };
const HOLD: ControlView = { lock: LOCK_MINE, youHold: true, code: null, message: '' };

function recordingApi(sent: string[]): ApiClient {
  const call = <T,>(method: string, path: string): Promise<T> => {
    if (method === 'GET') {
      if (path.endsWith('/points') || path.endsWith('/recordings')) {
        return Promise.resolve((path.endsWith('/points') ? [] : { active: null, items: [] }) as T);
      }
      if (path === '/selftest') {
        return Promise.resolve({
          running: false,
          test_id: null,
          elapsed_s: null,
          duration_s: null,
          latest: null,
        } as T);
      }
    }
    if (method === 'POST' && path.endsWith('/confirmations')) {
      return Promise.resolve({
        action: 'enable',
        token: 'tok',
        expires_in_s: 30,
        message: 'Enable the arm?',
      } as T);
    }
    return Promise.reject(new Error(`no handler for ${method} ${path}`));
  };
  return {
    clientId: 'c1',
    buildId: 'b',
    token: 't',
    get: <T,>(path: string) => call<T>('GET', path),
    send: <T,>(method: string, path: string) => {
      sent.push(`${method} ${path}`);
      return call<T>(method, path);
    },
  };
}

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

function jogRobot(): RobotDescriptor {
  const base = robotDescriptor('cr3', 6);
  return {
    ...base,
    joints: base.joints.map((j) => ({ ...j, limits_configured: true })),
    capabilities: [cap('monitor', 1), cap('power', 2), cap('jog', 3), cap('step', 3)],
  };
}
function jogState(): RobotState {
  const base = robotState('cr3', 6);
  return {
    ...base,
    state: 'enabled_idle',
    control: { ...base.control, lock: LOCK_MINE, session_enabled: true },
  };
}

function fullRobot(): RobotDescriptor {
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
      cap('record', 1),
      cap('power', 2),
      cap('jog', 3),
      cap('step', 3),
      cap('points', 4),
      cap('goto', 4),
      cap('drag', 4),
      cap('gripper', 4),
    ],
  };
}

function fullState(state: RobotState['state'] = 'enabled_idle'): RobotState {
  const base = robotState('cr3', 6);
  return {
    ...base,
    state,
    control: { ...base.control, lock: LOCK_MINE, session_enabled: state !== 'disabled' },
    end_effector: {
      comms: 'ok',
      homed: true,
      grasp: 'at_target',
      opening_permille: 800,
      target_permille: 800,
      force_percent: 60,
      age_ms: 120,
      reason: null,
      homing: false,
      connecting: false,
    },
  };
}

function mountApp(state: RobotState): { store: FakeLiveStore; sent: string[] } {
  const robot = fullRobot();
  const store = new FakeLiveStore(bootstrap([robot]));
  store.pushState(state);
  store.setControl('cr3', HOLD);
  const sent: string[] = [];
  render(
    <ApiProvider api={recordingApi(sent)}>
      <LiveStoreProvider store={store}>
        <App />
      </LiveStoreProvider>
    </ApiProvider>,
  );
  return { store, sent };
}

const CONTROLS =
  'button, [role="switch"], select, input[type="range"], input[type="checkbox"], input[type="radio"]';

/** A stable name for a control: its test id, else the class that names it, else its text. */
function keyOf(el: Element): string {
  const own = el.getAttribute('data-testid');
  if (own !== null) return own;
  const klass = ['liveplot__legend-item', 'loglist__jump'].find((c) => el.classList.contains(c));
  if (klass !== undefined) return `.${klass}`;
  const text = (el.getAttribute('aria-label') ?? el.textContent).trim();
  return `text:${text}`;
}
const isExempt = (el: Element): boolean => el.closest(`[${PRESS_FREE_ATTRIBUTE}]`) !== null;

/**
 * Every control that changes the robot, the gripper, the control lock, stored points or the
 * configuration is guarded. The test cannot know which controls those are, so it pins the exact
 * list of exempt controls, from ruling 138(a): any control added to it fails here and must be
 * justified in this list. Behind the list a second check presses each exempt control that is not
 * Stop or Disable, with no focus, and requires that nothing was sent and no lock or motion call
 * made: an exempt mark put by mistake on Enable, a lock button or a step button fails there.
 */
const EXEMPT_KEYS = [
  'stop-button', // Stop
  'disable', // Disable
  'text:Cancel', // every Cancel button of a dialog
  'limits-confirm-back', // the limits form's back
  'limits-toggle', // the limits form's section toggle
  'log-exchanges-switch', // the log's hide-exchanges switch (a switch inside the exempt wrapper)
  '.loglist__jump', // jump to newest
  '.liveplot__legend-item', // plot legend items
  'text:Table view', // the plots' table/chart toggle (named by its text: "Table view" or "Chart view")
  'text:Refresh', // the plots' refresh in the table view
  'text:Reset view', // the 3D view's reset
  'refusal-reload', // the refusal page's reload
  'theme-toggle', // the theme choice: changes only the view (ruling 152(c))
  'log-filter', // the log's filter: changes only the view (ruling 152(c))
];

describe('every control of the application is guarded or marked, and the marked ones are pinned', () => {
  async function openEverything(
    state: RobotState,
  ): Promise<{ store: FakeLiveStore; sent: string[] }> {
    const mounted = mountApp(state);
    // Limits: show the section, fill nothing (the configured values are there), review for "Back".
    fireEvent.click(screen.getByTestId('limits-toggle'));
    fireEvent.click(screen.getByTestId('limits-save'));
    // The plots' table view shows Refresh.
    for (const toggle of screen.getAllByRole('button', { name: /^(Table|Chart) view$/ })) {
      fireEvent.click(toggle);
    }
    // The log is scrolled up, so "Jump to newest" shows.
    const log = screen.getAllByRole('log')[0];
    if (log !== undefined) {
      Object.defineProperty(log, 'scrollTop', {
        configurable: true,
        value: -100000,
        writable: true,
      });
      fireEvent.scroll(log);
    }
    await act(async () => {
      await Promise.resolve();
    });
    return mounted;
  }

  it('walks the page, a dialog and the refusal page, and finds exactly the pinned exempt controls', async () => {
    const found = new Map<string, { exempt: boolean; count: number }>();
    const note = (root: ParentNode): void => {
      for (const el of root.querySelectorAll(CONTROLS)) {
        const exempt = isExempt(el);
        let key = keyOf(el);
        if (exempt && key.startsWith('text:') && /^text:(Table|Chart) view$/.test(key)) {
          key = 'text:Table view';
        }
        if (exempt && el.closest('[data-testid="log-exchanges"]') !== null)
          key = 'log-exchanges-switch';
        // The controls inside the exempt wrappers of the view-only choices (ruling 152(c)).
        for (const wrapper of ['theme-toggle', 'log-filter', 'robot-select']) {
          if (exempt && el.closest(`[data-testid="${wrapper}"]`) !== null) key = wrapper;
        }
        const was = found.get(key);
        // The same key must never be exempt in one place and guarded in another.
        if (was !== undefined)
          expect(was.exempt, `${key} is marked in one place only`).toBe(exempt);
        found.set(key, { exempt, count: (was?.count ?? 0) + 1 });
      }
    };

    await openEverything(fullState());
    note(document.body);
    expect(found.size).toBeGreaterThan(40); // the walk really reached the panels
    cleanupAll();

    // A dialog open (Enable, from a disabled arm), which has Cancel (exempt) and a confirm (guarded).
    mountApp(fullState('disabled'));
    fireEvent.click(screen.getByTestId('enable'));
    await act(async () => {
      await Promise.resolve();
    });
    note(document.body);
    cleanupAll();

    // The refusal page.
    render(<RefusalPage refusal={{ kind: 'stale_build', message: 'x' } as never} />);
    note(document.body);

    const exempt = [...found.entries()].filter(([, v]) => v.exempt).map(([k]) => k);
    expect(exempt.sort()).toEqual([...EXEMPT_KEYS].sort());
  });

  /** Every guarded control that is enabled gets no event from a press without focus. */
  it.each(['enabled_idle', 'disabled'] as const)(
    'a press without focus on every enabled guarded control of the page (%s) reaches none of them',
    async (state) => {
      const { store, sent } = await openEverything(fullState(state));
      let tried = 0;
      for (const el of document.querySelectorAll(CONTROLS)) {
        if (isExempt(el) || (el as HTMLButtonElement).disabled) continue;
        const seen = watchEvents(el);
        fullPress(el, false);
        expect(seen, keyOf(el)).toEqual([]);
        tried += 1;
      }
      expect(tried).toBeGreaterThan(20);
      expect(sent).toEqual([]);
      expect(store.lockCalls).toEqual([]);
      expect(store.motionCalls).toEqual([]);
    },
  );

  it.each(['enabled_idle', 'disabled'] as const)(
    'a press without focus on an exempt control (not Stop, not Disable) sends and changes nothing (%s)',
    async (state) => {
      const { store, sent } = await openEverything(fullState(state));
      let pressed = 0;
      for (const el of document.querySelectorAll(CONTROLS)) {
        const key = keyOf(el);
        if (!isExempt(el) || key === 'stop-button' || key === 'disable') continue;
        if ((el as HTMLButtonElement).disabled) continue;
        const seen = watchEvents(el);
        fullPress(el, false);
        expect(seen, `${key} gets its first press`).toEqual([...EVENTS]);
        pressed += 1;
      }
      expect(pressed).toBeGreaterThan(2);
      expect(sent, 'an exempt control sent a request').toEqual([]);
      expect(store.lockCalls).toEqual([]);
      expect(store.motionCalls).toEqual([]);
    },
  );

  it('Disable and Stop work at the first press without focus', async () => {
    const { sent } = await openEverything(fullState());
    const disable = screen.getByTestId('disable');
    const seen = watchEvents(disable);
    fullPress(disable, false);
    expect(seen).toEqual([...EVENTS]);
    await act(async () => {
      await Promise.resolve();
    });
    expect(sent.filter((s) => s.includes('disable'))).toHaveLength(1);
    const stop = screen.getByTestId('stop-button');
    const stopSeen = watchEvents(stop);
    fullPress(stop, false);
    expect(stopSeen).toEqual([...EVENTS]);
  });

  it('Enable with no focus opens no dialog and sends nothing; with focus it asks', async () => {
    const { sent } = mountApp(fullState('disabled'));
    fullPress(screen.getByTestId('enable'), false);
    expect(screen.queryByTestId('confirm-enable')).toBeNull();
    expect(sent).toEqual([]);
    fullPress(screen.getByTestId('enable'), true);
    await act(async () => {
      await Promise.resolve();
    });
    expect(sent.length).toBeGreaterThan(0);
  });
});

const cleanupAll = cleanup;
