/**
 * useHoldToRun / HoldButton with fake timers. Every test asserts on the recorded sequence of
 * callbacks, never on timing guesses.
 */
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { act, fireEvent, render } from '@testing-library/react';
import { HoldButton } from '../../src/components/HoldButton.tsx';
import {
  HOLD_STOP_REASONS,
  HoldToRunController,
  abortAllHolds,
  activeHoldCount,
  type HoldEnvironment,
  type HoldStopReason,
} from '../../src/hold/holdToRun.ts';

type Ev = 'start' | 'beat' | `stop:${HoldStopReason}`;

function env(): HoldEnvironment {
  return {
    window,
    document,
    now: () => Date.now(),
    setTimer: (fn, ms) => window.setTimeout(fn, ms),
    clearTimer: (id) => {
      window.clearTimeout(id);
    },
    reportError: () => undefined,
  };
}

interface Rig {
  log: Ev[];
  button: HTMLButtonElement;
  rerender: (disabled: boolean) => void;
  unmount: () => void;
  press: (init?: PointerEventInit) => void;
}

function rig(options: { onHeartbeat?: () => void; onStart?: () => void } = {}): Rig {
  const log: Ev[] = [];
  const environment = env();
  const element = (disabled: boolean) => (
    <HoldButton
      environment={environment}
      disabled={disabled}
      onStart={() => {
        log.push('start');
        options.onStart?.();
      }}
      onHeartbeat={() => {
        log.push('beat');
        options.onHeartbeat?.();
      }}
      onStop={(r) => log.push(`stop:${r}`)}
    >
      Hold
    </HoldButton>
  );
  const view = render(element(false));
  const button = view.getByRole('button') as HTMLButtonElement;
  return {
    log,
    button,
    rerender: (disabled) => {
      view.rerender(element(disabled));
    },
    unmount: () => {
      view.unmount();
    },
    press: (init = {}) => {
      fireEvent.pointerDown(button, {
        pointerId: 1,
        isPrimary: true,
        button: 0,
        buttons: 1,
        pointerType: 'mouse',
        clientX: 10,
        clientY: 10,
        ...init,
      });
    },
  };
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

function advance(ms: number): void {
  act(() => {
    vi.advanceTimersByTime(ms);
  });
}

function setVisibility(state: DocumentVisibilityState): void {
  Object.defineProperty(document, 'visibilityState', { configurable: true, get: () => state });
  Object.defineProperty(document, 'hidden', { configurable: true, get: () => state === 'hidden' });
}

/** Does everything that could plausibly restart a run, without a new pointerdown. */
function pokeEverything(button: HTMLElement): void {
  act(() => {
    setVisibility('visible');
    document.dispatchEvent(new Event('visibilitychange'));
    window.dispatchEvent(new Event('focus'));
    button.focus();
    window.dispatchEvent(pointer('pointermove', { buttons: 1 }));
    button.dispatchEvent(pointer('pointerover', { buttons: 1 }));
    button.dispatchEvent(pointer('pointerenter', { buttons: 1 }));
    window.dispatchEvent(pointer('gotpointercapture'));
    vi.advanceTimersByTime(3000);
  });
}

beforeEach(() => {
  vi.useFakeTimers({
    toFake: ['setTimeout', 'clearTimeout', 'setInterval', 'clearInterval', 'Date'],
  });
  setVisibility('visible');
});

afterEach(() => {
  vi.useRealTimers();
});

describe('start', () => {
  it('starts on a primary pointerdown, takes capture, then beats every 100 ms', () => {
    const r = rig();
    r.press();
    expect(r.log).toEqual(['start']);
    expect(r.button.hasPointerCapture(1)).toBe(true);
    expect(r.button.dataset.running).toBe('true');
    advance(99);
    expect(r.log).toEqual(['start']);
    advance(1);
    expect(r.log).toEqual(['start', 'beat']);
    advance(900);
    expect(r.log.filter((e) => e === 'beat')).toHaveLength(10);
  });

  it('does not start on a secondary or middle button, or a non-primary pointer', () => {
    const r = rig();
    r.press({ button: 2, buttons: 2 });
    r.press({ button: 1, buttons: 4 });
    r.press({ isPrimary: false, pointerId: 7, pointerType: 'touch' });
    r.press({ buttons: 3 }); // primary pressed while the secondary is already down: a chord
    advance(500);
    expect(r.log).toEqual([]);
  });

  it('does not start when disabled', () => {
    const r = rig();
    r.rerender(true);
    r.press();
    advance(500);
    expect(r.log).toEqual([]);
  });

  it('refuses untrusted (script-made) events in production mode', async () => {
    const mod = await import('../../src/hold/holdToRun.ts');
    mod.ALLOW_UNTRUSTED.value = false;
    try {
      const r = rig();
      r.press();
      advance(300);
      expect(r.log).toEqual([]);
    } finally {
      mod.ALLOW_UNTRUSTED.value = true;
    }
  });
});

describe('every stop reason ends the run exactly once and never restarts', () => {
  const cases: [HoldStopReason, (r: Rig) => void][] = [
    ['pointerup', () => window.dispatchEvent(pointer('pointerup', { buttons: 0 }))],
    ['pointercancel', () => window.dispatchEvent(pointer('pointercancel', { buttons: 0 }))],
    ['lostpointercapture', (r) => r.button.dispatchEvent(pointer('lostpointercapture'))],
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
    [
      'contextmenu',
      (r) => r.button.dispatchEvent(new MouseEvent('contextmenu', { bubbles: true })),
    ],
    ['pagehide', () => window.dispatchEvent(new Event('pagehide'))],
    ['disabled', (r) => r.rerender(true)],
    ['unmount', (r) => r.unmount()],
    ['aborted', () => abortAllHolds()],
  ];

  it.each(cases)('%s', (reason, trigger) => {
    const r = rig();
    r.press();
    advance(250);
    expect(r.log).toEqual(['start', 'beat', 'beat']);
    act(() => {
      trigger(r);
    });
    expect(r.log).toEqual(['start', 'beat', 'beat', `stop:${reason}`]);
    expect(activeHoldCount()).toBe(0);
    // Fire every release path again and every "come back" event: nothing more may happen.
    act(() => {
      window.dispatchEvent(pointer('pointerup'));
      window.dispatchEvent(pointer('pointercancel'));
      window.dispatchEvent(new FocusEvent('blur'));
      window.dispatchEvent(new Event('pagehide'));
      abortAllHolds();
    });
    if (reason !== 'unmount') {
      pokeEverything(r.button);
      expect(r.button.dataset.running).toBe('false');
    } else {
      advance(3000);
    }
    expect(r.log).toEqual(['start', 'beat', 'beat', `stop:${reason}`]);
  });

  it('stalled: a main-thread gap beyond 250 ms stops instead of resuming', () => {
    const r = rig();
    r.press();
    advance(100);
    expect(r.log).toEqual(['start', 'beat']);
    // The main thread is blocked: wall time moves on, timers cannot run.
    vi.setSystemTime(Date.now() + 400);
    advance(100);
    expect(r.log).toEqual(['start', 'beat', 'stop:stalled']);
    pokeEverything(r.button);
    expect(r.log).toEqual(['start', 'beat', 'stop:stalled']);
  });

  it('a gap just inside the limit does not stall, and never produces a burst', () => {
    const r = rig();
    r.press();
    advance(100);
    vi.setSystemTime(Date.now() + 140); // next tick sees a 240 ms gap
    advance(100);
    expect(r.log).toEqual(['start', 'beat', 'beat']);
    // After the late beat the next one is a full interval later: no catch-up beats.
    advance(99);
    expect(r.log).toEqual(['start', 'beat', 'beat']);
    advance(1);
    expect(r.log).toEqual(['start', 'beat', 'beat', 'beat']);
  });

  it('callback-error: an exception in onHeartbeat stops the run', () => {
    const r = rig({
      onHeartbeat: () => {
        throw new Error('send failed');
      },
    });
    r.press();
    advance(100);
    expect(r.log).toEqual(['start', 'beat', 'stop:callback-error']);
    pokeEverything(r.button);
    expect(r.log).toEqual(['start', 'beat', 'stop:callback-error']);
  });

  it('covers every declared stop reason in this file', () => {
    const tested = new Set<string>([...cases.map(([r]) => r), 'stalled', 'callback-error']);
    expect([...HOLD_STOP_REASONS].filter((r) => !tested.has(r))).toEqual([]);
  });

  it('a stopped control runs again only after a new pointerdown', () => {
    const r = rig();
    r.press();
    act(() => {
      window.dispatchEvent(pointer('pointerup'));
    });
    r.press();
    advance(100);
    act(() => {
      window.dispatchEvent(pointer('pointerup'));
    });
    expect(r.log).toEqual(['start', 'stop:pointerup', 'start', 'beat', 'stop:pointerup']);
  });
});

describe('keyboard activation does nothing', () => {
  it.each([' ', 'Enter'])('key %j', (key) => {
    const r = rig();
    act(() => {
      r.button.focus();
    });
    fireEvent.keyDown(r.button, { key });
    fireEvent.keyPress(r.button, { key });
    fireEvent.keyUp(r.button, { key });
    act(() => {
      r.button.click(); // what a browser synthesises for Space/Enter on a button
    });
    advance(1000);
    expect(r.log).toEqual([]);
  });

  it('Space and Enter during a run neither stop nor restart it', () => {
    const r = rig();
    r.press();
    fireEvent.keyDown(r.button, { key: 'Enter' });
    fireEvent.keyUp(r.button, { key: ' ' });
    advance(100);
    expect(r.log).toEqual(['start', 'beat']);
  });
});

describe('second pointer', () => {
  it('a second touch neither starts a run nor keeps one alive', () => {
    const r = rig();
    r.press({ pointerId: 1, pointerType: 'touch' });
    fireEvent.pointerDown(r.button, {
      pointerId: 2,
      isPrimary: false,
      button: 0,
      buttons: 1,
      pointerType: 'touch',
    });
    advance(100);
    expect(r.log).toEqual(['start', 'beat']);
    act(() => {
      window.dispatchEvent(
        pointer('pointerup', { pointerId: 2, isPrimary: false, pointerType: 'touch' }),
      );
    });
    advance(100);
    expect(r.log).toEqual(['start', 'beat', 'beat']); // the second finger's release changes nothing
    act(() => {
      window.dispatchEvent(pointer('pointerup', { pointerId: 1, pointerType: 'touch' }));
    });
    expect(r.log).toEqual(['start', 'beat', 'beat', 'stop:pointerup']);
    // The second finger is still "down" but cannot keep anything alive or restart.
    act(() => {
      window.dispatchEvent(
        pointer('pointermove', {
          pointerId: 2,
          isPrimary: false,
          pointerType: 'touch',
          buttons: 1,
        }),
      );
    });
    advance(1000);
    expect(r.log).toEqual(['start', 'beat', 'beat', 'stop:pointerup']);
  });

  it('releasing the primary mouse button while another stays held stops the run', () => {
    const r = rig();
    r.press();
    // Middle button pressed (chord): arrives as pointermove with buttons 1|4.
    act(() => {
      window.dispatchEvent(pointer('pointermove', { buttons: 5 }));
    });
    advance(100);
    // Primary released, middle still held: pointermove with buttons 4, no pointerup.
    act(() => {
      window.dispatchEvent(pointer('pointermove', { buttons: 4 }));
    });
    expect(r.log).toEqual(['start', 'beat', 'stop:pointerup']);
    advance(1000);
    expect(r.log).toEqual(['start', 'beat', 'stop:pointerup']);
  });
});

describe('controller', () => {
  it('rejects timing where the stall limit does not exceed the interval', () => {
    const cb = { onStart: () => undefined, onHeartbeat: () => undefined, onStop: () => undefined };
    expect(
      () => new HoldToRunController(cb, { heartbeatIntervalMs: 100, stallLimitMs: 100 }, env()),
    ).toThrow(RangeError);
    expect(() => new HoldToRunController(cb, { heartbeatIntervalMs: 0 }, env())).toThrow(
      RangeError,
    );
  });

  it('honours a configured interval and stall limit', () => {
    const log: string[] = [];
    const c = new HoldToRunController(
      {
        onStart: () => log.push('start'),
        onHeartbeat: () => log.push('beat'),
        onStop: (r) => log.push(`stop:${r}`),
      },
      { heartbeatIntervalMs: 50, stallLimitMs: 120 },
      env(),
    );
    const el = document.createElement('button');
    document.body.append(el);
    c.pointerDown(pointer('pointerdown', { button: 0, buttons: 1 }), el);
    vi.advanceTimersByTime(200);
    expect(log).toEqual(['start', 'beat', 'beat', 'beat', 'beat']);
    vi.setSystemTime(Date.now() + 100);
    vi.advanceTimersByTime(50);
    expect(log.at(-1)).toBe('stop:stalled');
    el.remove();
  });

  it('a throwing onStop is reported and does not break the next run', () => {
    const reported: unknown[] = [];
    const log: string[] = [];
    const e = { ...env(), reportError: (x: unknown) => reported.push(x) };
    const c = new HoldToRunController(
      {
        onStart: () => log.push('start'),
        onHeartbeat: () => log.push('beat'),
        onStop: (r) => {
          log.push(`stop:${r}`);
          throw new Error('boom');
        },
      },
      {},
      e,
    );
    const el = document.createElement('button');
    document.body.append(el);
    c.pointerDown(pointer('pointerdown', { button: 0, buttons: 1 }), el);
    c.abort();
    expect(reported).toHaveLength(1);
    expect(c.running).toBe(false);
    c.pointerDown(pointer('pointerdown', { button: 0, buttons: 1 }), el);
    window.dispatchEvent(pointer('pointerup'));
    expect(log).toEqual(['start', 'stop:aborted', 'start', 'stop:pointerup']);
    el.remove();
  });
});
