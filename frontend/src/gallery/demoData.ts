/**
 * Locally generated demo data for the gallery: a smooth joint path sampled at 125 Hz and
 * delivered in batches about every 33 ms (the way the server will deliver telemetry), plus log
 * entries. Nothing here talks to a server or a robot.
 */

export const DEMO_RATE_HZ = 125;
export const DEMO_TICK_MS = 33;

/** Per joint: centre, amplitude (deg), frequency (Hz), phase (rad). Inside the CR3's travel. */
const PATH: readonly (readonly [number, number, number, number])[] = [
  [0, 70, 0.031, 0.0],
  [-10, 35, 0.047, 1.1],
  [60, 45, 0.039, 2.3],
  [0, 80, 0.023, 0.7],
  [-90, 40, 0.057, 1.9],
  [0, 120, 0.019, 2.9],
];

export function demoJointsAt(tS: number): number[] {
  return PATH.map(([c, a, f, p]) => c + a * Math.sin(2 * Math.PI * f * tS + p));
}

export function demoSpeedsAt(tS: number): number[] {
  return PATH.map(([, a, f, p]) => a * 2 * Math.PI * f * Math.cos(2 * Math.PI * f * tS + p));
}

export interface DemoBatch {
  timesS: Float64Array;
  joints: Float64Array[];
  speeds: Float64Array[];
}

/** Emits all samples due since the last tick; never floods after a pause (catches up 1 s max). */
export class DemoFeed {
  readonly #listeners = new Set<(b: DemoBatch) => void>();
  #timer: number | null = null;
  #next = 0; // index of the next sample on the 125 Hz grid
  #latest: number[] = demoJointsAt(0);

  get running(): boolean {
    return this.#timer !== null;
  }

  latestJoints(): number[] {
    return [...this.#latest];
  }

  subscribe(fn: (b: DemoBatch) => void): () => void {
    this.#listeners.add(fn);
    return () => {
      this.#listeners.delete(fn);
    };
  }

  start(): void {
    if (this.#timer !== null) return;
    this.#next = Math.floor((performance.now() / 1000) * DEMO_RATE_HZ);
    this.#timer = window.setInterval(() => {
      this.#tick();
    }, DEMO_TICK_MS);
  }

  stop(): void {
    if (this.#timer !== null) window.clearInterval(this.#timer);
    this.#timer = null;
  }

  #tick(): void {
    const nowIndex = Math.floor((performance.now() / 1000) * DEMO_RATE_HZ);
    if (nowIndex - this.#next > DEMO_RATE_HZ) this.#next = nowIndex - DEMO_RATE_HZ;
    const n = nowIndex - this.#next;
    if (n <= 0) return;
    const timesS = new Float64Array(n);
    const joints = PATH.map(() => new Float64Array(n));
    const speeds = PATH.map(() => new Float64Array(n));
    for (let i = 0; i < n; i++) {
      const t = (this.#next + i) / DEMO_RATE_HZ;
      timesS[i] = t;
      const q = demoJointsAt(t);
      const dq = demoSpeedsAt(t);
      for (let k = 0; k < PATH.length; k++) {
        (joints[k] as Float64Array)[i] = q[k] as number;
        (speeds[k] as Float64Array)[i] = dq[k] as number;
      }
    }
    this.#next = nowIndex;
    this.#latest = demoJointsAt(timesS[n - 1] as number);
    const batch: DemoBatch = { timesS, joints, speeds };
    for (const l of this.#listeners) l(batch);
  }
}

const LOG_TEXTS: readonly (readonly [
  'command' | 'reply' | 'info' | 'warning' | 'error',
  string,
])[] = [
  ['command', 'RobotMode()'],
  ['reply', '0,{5},RobotMode();'],
  ['command', 'GetErrorID()'],
  ['reply', '0,{[[],[],[],[],[],[],[]]},GetErrorID();'],
  ['info', 'Feedback 125.0 Hz, newest packet 3 ms old'],
  ['command', 'GetPose()'],
  ['reply', '0,{209.441,-304.900,382.443,-172.807,0.722,117.323},GetPose();'],
  ['warning', 'Feedback packet late by 41 ms (demo)'],
  ['info', 'Heartbeat round trip 4 ms'],
  ['error', 'Demo error entry: alarm 22 shown for layout only'],
];

export function demoLogText(i: number): (typeof LOG_TEXTS)[number] {
  return LOG_TEXTS[i % LOG_TEXTS.length] as (typeof LOG_TEXTS)[number];
}
