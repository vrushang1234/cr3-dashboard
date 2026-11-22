/**
 * Hold-to-run: the arm moves only while this control is held.
 *
 * This is the UI's half of hold-to-run. The server stops motion by itself when heartbeats stop
 * (this is a convenience, not a safety function: the emergency stop is the safety device); this
 * controller makes the UI exact about when they stop:
 *
 * - A run starts only on a primary-button `pointerdown` on the control while the document has
 *   focus, and takes pointer capture. Keyboard activation never starts a run.
 * - While held, `onHeartbeat()` is called from the main thread every `heartbeatIntervalMs`.
 * - `onStop(reason)` is called exactly once per run, on the first of: pointerup, pointercancel,
 *   lostpointercapture, the pointer leaving the window, window blur, the document becoming
 *   hidden, contextmenu, pagehide, the control becoming disabled, unmount, an external abort(),
 *   a main-thread stall longer than `stallLimitMs`, or an exception in a callback.
 * - A stopped run never restarts by itself; a new run needs a new pointerdown.
 * - Other pointers (a second touch, another mouse button) never start a run and never keep one
 *   alive: releasing the primary button stops the run even while another button is held.
 *
 * Heartbeats use one chained timer, rescheduled a full interval after each beat, so a stalled
 * main thread can never release a burst of catch-up beats: the first late tick ends the run.
 */

export type HoldStopReason =
  | 'pointerup'
  | 'pointercancel'
  | 'lostpointercapture'
  | 'left-window'
  | 'blur'
  | 'hidden'
  | 'contextmenu'
  | 'pagehide'
  | 'disabled'
  | 'unmount'
  | 'aborted'
  | 'stalled'
  | 'callback-error';

export const HOLD_STOP_REASONS: readonly HoldStopReason[] = [
  'pointerup',
  'pointercancel',
  'lostpointercapture',
  'left-window',
  'blur',
  'hidden',
  'contextmenu',
  'pagehide',
  'disabled',
  'unmount',
  'aborted',
  'stalled',
  'callback-error',
];

export interface HoldCallbacks {
  /** Called once when a run starts, before the first heartbeat. */
  onStart: () => void;
  /** Called every heartbeat interval while the control is held. */
  onHeartbeat: () => void;
  /** Called exactly once when a run ends. */
  onStop: (reason: HoldStopReason) => void;
}

export interface HoldTiming {
  /** Interval between heartbeats. Default 100 ms. */
  heartbeatIntervalMs: number;
  /**
   * A gap between heartbeats longer than this stops the run with reason `stalled`. The jog panel and
   * the Points panel set it to the midpoint between the heartbeat interval and the server's
   * heartbeat timeout (ruling 103(b)); the default is 250 ms.
   */
  stallLimitMs: number;
}

export const DEFAULT_HOLD_TIMING: HoldTiming = { heartbeatIntervalMs: 100, stallLimitMs: 250 };

/** What the controller needs from its surroundings; replaceable in tests. */
export interface HoldEnvironment {
  window: Window;
  document: Document;
  now: () => number;
  setTimer: (fn: () => void, ms: number) => number;
  clearTimer: (id: number) => void;
  reportError: (error: unknown) => void;
}

export function browserEnvironment(): HoldEnvironment {
  return {
    window,
    document,
    now: () => performance.now(),
    setTimer: (fn, ms) => window.setTimeout(fn, ms),
    clearTimer: (id) => {
      window.clearTimeout(id);
    },
    reportError: (error) => {
      if (typeof window.reportError === 'function') window.reportError(error);
      else console.error(error);
    },
  };
}

/** Every running controller, so a dialog or a lost connection can stop them all at once. */
const running = new Set<HoldToRunController>();

/** Stops every run in progress with reason `aborted`. Returns how many runs were stopped. */
export function abortAllHolds(): number {
  const all = [...running];
  for (const c of all) c.abort();
  return all.length;
}

/** Number of runs in progress (diagnostics and tests). */
export function activeHoldCount(): number {
  return running.size;
}

const PRIMARY_BUTTON = 0;
const PRIMARY_BUTTONS_MASK = 1;

export class HoldToRunController {
  #callbacks: HoldCallbacks;
  #timing: HoldTiming;
  readonly #env: HoldEnvironment;
  #disabled = false;

  // State of the current run; all null/undefined when idle.
  #element: HTMLElement | null = null;
  #pointerId: number | null = null;
  #timer: number | null = null;
  #lastBeatAt = 0;
  #cleanup: (() => void)[] = [];
  #onRunningChange: ((running: boolean) => void) | null = null;

  constructor(
    callbacks: HoldCallbacks,
    timing: Partial<HoldTiming> = {},
    env: HoldEnvironment = browserEnvironment(),
  ) {
    this.#callbacks = callbacks;
    this.#timing = resolveTiming(timing);
    this.#env = env;
  }

  /** Replaces the callbacks used by the current and later runs. */
  setCallbacks(callbacks: HoldCallbacks): void {
    this.#callbacks = callbacks;
  }

  /** Changes the timing; applies from the next heartbeat. */
  setTiming(timing: Partial<HoldTiming>): void {
    this.#timing = resolveTiming(timing);
  }

  /** Notified with true when a run starts and false when it stops (for visual state). */
  setRunningListener(listener: ((running: boolean) => void) | null): void {
    this.#onRunningChange = listener;
  }

  get running(): boolean {
    return this.#pointerId !== null;
  }

  get disabled(): boolean {
    return this.#disabled;
  }

  /** Disabling the control stops a run in progress and prevents new ones. */
  setDisabled(disabled: boolean): void {
    this.#disabled = disabled;
    if (disabled) this.stop('disabled');
  }

  /** Stops the current run, if any, with reason `aborted`. */
  abort(): void {
    this.stop('aborted');
  }

  /** Stops the current run, if any, with reason `unmount`. The controller stays usable. */
  dispose(): void {
    this.stop('unmount');
  }

  /**
   * Handles a pointerdown on the control. Starts a run only for a primary-button press of the
   * primary pointer, when enabled and not already running. Returns true if a run started.
   */
  pointerDown(event: PointerEvent, element: HTMLElement): boolean {
    if (this.running || this.#disabled) return false;
    if (event.button !== PRIMARY_BUTTON || !event.isPrimary) return false;
    if (!event.isTrusted && !ALLOW_UNTRUSTED.value) return false;
    // A mouse press with other buttons already down is a chord, not a clean primary press.
    if (event.pointerType === 'mouse' && event.buttons !== PRIMARY_BUTTONS_MASK) return false;
    if (this.#env.document.visibilityState === 'hidden') return false;
    // The press that gives the window its focus is never the press that moves the arm (ruling
    // 136(c)): a press while the document has no focus starts nothing, and shows nothing, as for
    // a secondary or an untrusted press. The next press, with focus, works.
    if (!this.#env.document.hasFocus()) return false;

    try {
      element.setPointerCapture(event.pointerId);
    } catch {
      return false; // the pointer is no longer active; there is nothing to hold
    }

    this.#element = element;
    this.#pointerId = event.pointerId;
    this.#listen();
    running.add(this);
    this.#lastBeatAt = this.#env.now();
    this.#onRunningChange?.(true);

    if (!this.#invoke(() => this.#callbacks.onStart())) {
      this.stop('callback-error');
      return false;
    }
    // onStart may itself have ended the run (for example by opening a dialog).
    if (this.#active()) this.#schedule();
    return this.#active();
  }

  /** Ends the current run with the given reason. Does nothing when idle. */
  stop(reason: HoldStopReason): void {
    if (this.#pointerId === null) return;
    const element = this.#element;
    const pointerId = this.#pointerId;
    this.#pointerId = null;
    this.#element = null;
    running.delete(this);
    if (this.#timer !== null) {
      this.#env.clearTimer(this.#timer);
      this.#timer = null;
    }
    for (const off of this.#cleanup) off();
    this.#cleanup = [];
    if (element !== null) {
      try {
        if (element.hasPointerCapture(pointerId)) element.releasePointerCapture(pointerId);
      } catch {
        // already released
      }
    }
    this.#onRunningChange?.(false);
    this.#invoke(() => this.#callbacks.onStop(reason));
  }

  #invoke(fn: () => void): boolean {
    try {
      fn();
      return true;
    } catch (error) {
      this.#env.reportError(error);
      return false;
    }
  }

  #schedule(): void {
    this.#timer = this.#env.setTimer(() => {
      this.#tick();
    }, this.#timing.heartbeatIntervalMs);
  }

  #tick(): void {
    this.#timer = null;
    if (!this.running) return;
    const now = this.#env.now();
    if (now - this.#lastBeatAt > this.#timing.stallLimitMs) {
      this.stop('stalled');
      return;
    }
    this.#lastBeatAt = now;
    if (!this.#invoke(() => this.#callbacks.onHeartbeat())) {
      this.stop('callback-error');
      return;
    }
    // onHeartbeat may itself have ended the run.
    if (this.#active()) this.#schedule();
  }

  /** Whether a run is in progress. A method, so checks after a callback are not narrowed away. */
  #active(): boolean {
    return this.#pointerId !== null;
  }

  #listen(): void {
    const { window: win, document: doc } = this.#env;
    const element = this.#element;
    if (element === null) return;
    const add = (
      target: EventTarget,
      type: string,
      handler: (event: Event) => void,
      capture: boolean,
    ): void => {
      target.addEventListener(type, handler, { capture });
      this.#cleanup.push(() => {
        target.removeEventListener(type, handler, { capture });
      });
    };
    const mine = (event: Event): event is PointerEvent =>
      'pointerId' in event && (event as PointerEvent).pointerId === this.#pointerId;

    add(
      win,
      'pointerup',
      (e) => {
        if (mine(e)) this.stop('pointerup');
      },
      true,
    );
    add(
      win,
      'pointercancel',
      (e) => {
        if (mine(e)) this.stop('pointercancel');
      },
      true,
    );
    add(
      win,
      'pointermove',
      (e) => {
        if (!mine(e)) return;
        // A chorded release (primary up while another button stays down) arrives as a
        // pointermove, not a pointerup.
        if (e.pointerType === 'mouse' && (e.buttons & PRIMARY_BUTTONS_MASK) === 0) {
          this.stop('pointerup');
          return;
        }
        if (
          e.clientX < 0 ||
          e.clientY < 0 ||
          e.clientX >= win.innerWidth ||
          e.clientY >= win.innerHeight
        ) {
          this.stop('left-window');
        }
      },
      true,
    );
    add(
      doc.documentElement,
      'pointerleave',
      (e) => {
        if (mine(e)) this.stop('left-window');
      },
      false,
    );
    add(
      element,
      'lostpointercapture',
      (e) => {
        if (mine(e)) this.stop('lostpointercapture');
      },
      false,
    );
    add(
      win,
      'blur',
      (e) => {
        // Only the window itself losing focus. An element's blur does not bubble, so it never
        // reaches this non-capturing listener at the target phase.
        if (e.eventPhase === Event.AT_TARGET) this.stop('blur');
      },
      false,
    );
    add(
      doc,
      'visibilitychange',
      () => {
        if (doc.visibilityState === 'hidden') this.stop('hidden');
      },
      false,
    );
    add(
      win,
      'contextmenu',
      () => {
        this.stop('contextmenu');
      },
      true,
    );
    add(
      win,
      'pagehide',
      () => {
        this.stop('pagehide');
      },
      false,
    );
  }
}

function resolveTiming(timing: Partial<HoldTiming>): HoldTiming {
  const t = { ...DEFAULT_HOLD_TIMING, ...timing };
  if (!(t.heartbeatIntervalMs > 0) || !(t.stallLimitMs > t.heartbeatIntervalMs)) {
    throw new RangeError(
      `hold-to-run timing: need 0 < heartbeatIntervalMs < stallLimitMs, got ${String(t.heartbeatIntervalMs)} and ${String(t.stallLimitMs)}`,
    );
  }
  return t;
}

/**
 * Synthetic (script-created) pointer events are refused in production so page scripts cannot
 * start a run. Unit tests running in jsdom, where every event is untrusted, opt in.
 */
export const ALLOW_UNTRUSTED = { value: false };
