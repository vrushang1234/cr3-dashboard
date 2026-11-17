/** "Nice" axis ticks: steps of 1, 2 or 5 times a power of ten. Pure. */
export function niceStep(span: number, targetCount: number): number {
  if (!(span > 0) || !(targetCount > 0)) return 1;
  const raw = span / targetCount;
  const pow = 10 ** Math.floor(Math.log10(raw));
  const f = raw / pow;
  const nice = f <= 1 ? 1 : f <= 2 ? 2 : f <= 5 ? 5 : 10;
  return nice * pow;
}

export interface Axis {
  min: number;
  max: number;
  step: number;
  ticks: number[];
}

/** An axis that covers [lo, hi] and starts and ends on a tick. */
export function niceAxis(lo: number, hi: number, targetCount = 5): Axis {
  let a = lo;
  let b = hi;
  if (!Number.isFinite(a) || !Number.isFinite(b)) {
    a = -1;
    b = 1;
  }
  if (a > b) [a, b] = [b, a];
  if (a === b) {
    const pad = a === 0 ? 1 : Math.abs(a) * 0.1;
    a -= pad;
    b += pad;
  }
  const step = niceStep(b - a, targetCount);
  const min = Math.floor(a / step) * step;
  const max = Math.ceil(b / step) * step;
  const ticks: number[] = [];
  for (let v = min, i = 0; v <= max + step * 1e-9 && i < 100; v = min + ++i * step) {
    ticks.push(Math.abs(v) < step * 1e-9 ? 0 : v);
  }
  return { min, max, step, ticks };
}

/** Decimals needed to print ticks of this step without losing information. */
export function decimalsForStep(step: number): number {
  if (!(step > 0)) return 0;
  return Math.max(0, -Math.floor(Math.log10(step) + 1e-9));
}
