/**
 * Fixed-capacity ring buffer of float64 values. Pushing beyond capacity overwrites the oldest
 * value. No allocation after construction.
 */
export class RingBuffer {
  readonly capacity: number;
  readonly #data: Float64Array;
  #start = 0; // index of the oldest element
  #length = 0;

  constructor(capacity: number) {
    if (!Number.isInteger(capacity) || capacity < 1) {
      throw new RangeError(
        `RingBuffer capacity must be a positive integer, got ${String(capacity)}`,
      );
    }
    this.capacity = capacity;
    this.#data = new Float64Array(capacity);
  }

  get length(): number {
    return this.#length;
  }

  /** Appends a value; returns true if it overwrote the oldest one. */
  push(value: number): boolean {
    if (this.#length < this.capacity) {
      this.#data[(this.#start + this.#length) % this.capacity] = value;
      this.#length++;
      return false;
    }
    this.#data[this.#start] = value;
    this.#start = (this.#start + 1) % this.capacity;
    return true;
  }

  /** The i-th value, oldest first (0 .. length-1). */
  get(i: number): number {
    if (!Number.isInteger(i) || i < 0 || i >= this.#length) {
      throw new RangeError(`index ${String(i)} outside 0..${String(this.#length - 1)}`);
    }
    return this.#data[(this.#start + i) % this.capacity] as number;
  }

  /** The newest value, or undefined when empty. */
  last(): number | undefined {
    return this.#length === 0 ? undefined : this.get(this.#length - 1);
  }

  clear(): void {
    this.#start = 0;
    this.#length = 0;
  }

  /** Copies the contents, oldest first. */
  toArray(): number[] {
    const out = new Array<number>(this.#length);
    for (let i = 0; i < this.#length; i++) out[i] = this.get(i);
    return out;
  }
}

/**
 * Paired time/value ring buffers for one plotted series. Times must not decrease; a sample older
 * than the newest one is dropped (and counted) rather than corrupting the time order that the
 * window search relies on.
 */
export class TimeSeriesRing {
  readonly times: RingBuffer;
  readonly values: RingBuffer;
  #dropped = 0;

  constructor(capacity: number) {
    this.times = new RingBuffer(capacity);
    this.values = new RingBuffer(capacity);
  }

  get length(): number {
    return this.times.length;
  }

  /** Samples refused because they went back in time. */
  get dropped(): number {
    return this.#dropped;
  }

  push(tS: number, value: number): boolean {
    const last = this.times.last();
    if (!Number.isFinite(tS) || (last !== undefined && tS < last)) {
      this.#dropped++;
      return false;
    }
    this.times.push(tS);
    this.values.push(value);
    return true;
  }

  /** Index of the first sample with time >= tS (length if none). Binary search. */
  lowerBound(tS: number): number {
    let lo = 0;
    let hi = this.times.length;
    while (lo < hi) {
      const mid = (lo + hi) >>> 1;
      if (this.times.get(mid) < tS) lo = mid + 1;
      else hi = mid;
    }
    return lo;
  }

  /** Index of the sample nearest in time to tS, or -1 when empty. */
  nearest(tS: number): number {
    const n = this.times.length;
    if (n === 0) return -1;
    const i = this.lowerBound(tS);
    if (i === 0) return 0;
    if (i >= n) return n - 1;
    return tS - this.times.get(i - 1) <= this.times.get(i) - tS ? i - 1 : i;
  }

  clear(): void {
    this.times.clear();
    this.values.clear();
  }
}
