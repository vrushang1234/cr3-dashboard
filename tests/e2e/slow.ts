/**
 * One place for how slow the machine is allowed to be.
 *
 * `SLOW` is 1 normally. On a CI runner on Windows (two cores, the browser rendering in software;
 * measured on GitHub's `windows-latest`: every test takes 2 to 5 times as long as on a development
 * machine) it is 3. `CR3_E2E_SLOW` overrides it (a number of at least 1; `CR3_E2E_SLOW=3` lets a
 * fast machine exercise the Windows deadlines).
 *
 * Two kinds of time in the tests:
 *  - a DEADLINE only waits for something to happen: `slow(ms)`. A pass is as fast as ever; only a
 *    failure waits the longer.
 *  - a MEASURED BOUND is a time the specification promises and the test asserts ("within 3 s the
 *    joint values change", the 31 s confirmation expiry, the 6 s lock grace). It is written
 *    `bound(ms)`, which returns `ms` unchanged on every machine. Nothing is scaled or relaxed by
 *    this factor; a bound that a slow machine cannot meet is a finding to report, not a
 *    number to stretch.
 */
function factor(): number {
  const raw = process.env['CR3_E2E_SLOW'];
  if (raw !== undefined && raw !== '') {
    const value = Number(raw);
    if (!Number.isFinite(value) || value < 1) {
      throw new Error(`CR3_E2E_SLOW must be a number of at least 1, got "${raw}"`);
    }
    return value;
  }
  return process.env['CI'] !== undefined && process.platform === 'win32' ? 3 : 1;
}

export const SLOW: number = factor();

/** A deadline that only waits for something to happen, scaled for a slow machine. */
export function slow(ms: number): number {
  return Math.round(ms * SLOW);
}

/** A measured bound: a time the specification promises and the test asserts. Never scaled. */
export function bound(ms: number): number {
  return ms;
}

/** The whole `playwright test` run (set-up included) may not outlast the CI job's 40 minutes. */
export const GLOBAL_CAP_MS: number = Math.min(slow(12 * 60_000), 33 * 60_000);
