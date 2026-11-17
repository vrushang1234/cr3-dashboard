import { describe, expect, it } from 'vitest';
import { RingBuffer, TimeSeriesRing } from '../../src/lib/ringBuffer.ts';

describe('RingBuffer', () => {
  it('rejects a capacity that is not a positive integer', () => {
    for (const c of [0, -1, 1.5, Number.NaN]) expect(() => new RingBuffer(c)).toThrow(RangeError);
  });

  it('fills up to capacity without overwriting', () => {
    const b = new RingBuffer(4);
    expect(b.length).toBe(0);
    expect(b.last()).toBeUndefined();
    expect([1, 2, 3, 4].map((v) => b.push(v))).toEqual([false, false, false, false]);
    expect(b.length).toBe(4);
    expect(b.toArray()).toEqual([1, 2, 3, 4]);
    expect(b.get(0)).toBe(1);
    expect(b.last()).toBe(4);
  });

  it('at capacity, each push overwrites the oldest and keeps order', () => {
    const b = new RingBuffer(4);
    for (let v = 1; v <= 4; v++) b.push(v);
    expect(b.push(5)).toBe(true);
    expect(b.toArray()).toEqual([2, 3, 4, 5]);
    expect(b.length).toBe(4);
    for (let v = 6; v <= 11; v++) b.push(v); // wraps around more than once
    expect(b.toArray()).toEqual([8, 9, 10, 11]);
    expect(b.get(0)).toBe(8);
    expect(b.get(3)).toBe(11);
  });

  it('far beyond capacity: length stays at capacity, contents are the newest', () => {
    const b = new RingBuffer(7500);
    for (let i = 0; i < 100_003; i++) b.push(i);
    expect(b.length).toBe(7500);
    expect(b.get(0)).toBe(100_003 - 7500);
    expect(b.last()).toBe(100_002);
  });

  it('refuses indices outside the stored range', () => {
    const b = new RingBuffer(3);
    b.push(1);
    expect(() => b.get(1)).toThrow(RangeError);
    expect(() => b.get(-1)).toThrow(RangeError);
    expect(() => b.get(0.5)).toThrow(RangeError);
  });

  it('clear empties it and it refills from the start', () => {
    const b = new RingBuffer(2);
    b.push(1);
    b.push(2);
    b.push(3);
    b.clear();
    expect(b.length).toBe(0);
    b.push(9);
    expect(b.toArray()).toEqual([9]);
  });

  it('capacity 1 always holds the newest value', () => {
    const b = new RingBuffer(1);
    b.push(1);
    expect(b.push(2)).toBe(true);
    expect(b.toArray()).toEqual([2]);
  });
});

describe('TimeSeriesRing', () => {
  it('keeps time and value paired across wrap-around', () => {
    const s = new TimeSeriesRing(5);
    for (let i = 0; i < 12; i++) s.push(i * 0.008, i * 10);
    expect(s.length).toBe(5);
    expect(s.times.toArray().map((t) => Math.round(t * 1000))).toEqual([56, 64, 72, 80, 88]);
    expect(s.values.toArray()).toEqual([70, 80, 90, 100, 110]);
  });

  it('drops samples that go back in time or are not finite, and counts them', () => {
    const s = new TimeSeriesRing(4);
    s.push(1, 1);
    expect(s.push(0.5, 2)).toBe(false);
    expect(s.push(Number.NaN, 3)).toBe(false);
    expect(s.push(1, 4)).toBe(true); // equal time is allowed
    expect(s.dropped).toBe(2);
    expect(s.values.toArray()).toEqual([1, 4]);
  });

  it('lowerBound and nearest search the wrapped buffer', () => {
    const s = new TimeSeriesRing(4);
    for (const t of [1, 2, 3, 4, 5, 6]) s.push(t, t);
    // holds 3, 4, 5, 6
    expect(s.lowerBound(0)).toBe(0);
    expect(s.lowerBound(4)).toBe(1);
    expect(s.lowerBound(4.5)).toBe(2);
    expect(s.lowerBound(99)).toBe(4);
    expect(s.nearest(4.4)).toBe(1);
    expect(s.nearest(4.6)).toBe(2);
    expect(s.nearest(-5)).toBe(0);
    expect(s.nearest(50)).toBe(3);
    expect(new TimeSeriesRing(3).nearest(1)).toBe(-1);
  });
});
