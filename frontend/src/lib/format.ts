const MINUS = '−';

/** Fixed decimals with a true minus sign, so signed columns line up with tabular figures. */
export function formatFixed(value: number, decimals: number): string {
  if (!Number.isFinite(value)) return '—';
  const s = Math.abs(value).toFixed(decimals);
  // Avoid "−0.0": a value that rounds to zero has no sign.
  const isZero = Number(s) === 0;
  return value < 0 && !isZero ? `${MINUS}${s}` : s;
}

/** hh:mm:ss.mmm in local time. */
export function formatClock(epochMs: number): string {
  const d = new Date(epochMs);
  const p = (n: number, w = 2): string => String(n).padStart(w, '0');
  return `${p(d.getHours())}:${p(d.getMinutes())}:${p(d.getSeconds())}.${p(d.getMilliseconds(), 3)}`;
}
