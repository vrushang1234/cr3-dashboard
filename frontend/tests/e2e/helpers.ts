import { expect, type Page } from '@playwright/test';
import type { HoldEvent } from '../../src/gallery/testApi.ts';

/**
 * Opens the gallery. `with3d: false` (`?arm3d=off`) mounts no WebGL views and `demo: false`
 * (`?demo=off`) starts with the 125 Hz demo stream paused: only the `@gpu` tests need them, and
 * on a GPU-less Windows runner the extra rendering starves the page.
 */
export async function openGallery(
  page: Page,
  opts: { with3d?: boolean; demo?: boolean } = {},
): Promise<void> {
  const q: string[] = [];
  if (opts.with3d === false) q.push('arm3d=off');
  if (opts.demo === false) q.push('demo=off');
  await page.goto(q.length === 0 ? '/gallery.html' : `/gallery.html?${q.join('&')}`);
  await page.waitForFunction(() => window.__cr3Gallery !== undefined);
}

export async function holdEvents(page: Page): Promise<HoldEvent[]> {
  return page.evaluate(() => window.__cr3Gallery?.holdEvents() ?? []);
}

export async function clearHoldEvents(page: Page): Promise<void> {
  await page.evaluate(() => window.__cr3Gallery?.clearHoldEvents());
}

/** The event log with heartbeats collapsed: e.g. ["start", "stop:pointerup"]. */
export function shape(events: readonly HoldEvent[]): string[] {
  return events
    .filter((e) => e.type !== 'heartbeat')
    .map((e) => (e.type === 'stop' ? `stop:${e.reason ?? ''}` : e.type));
}

export function heartbeats(events: readonly HoldEvent[]): number {
  return events.filter((e) => e.type === 'heartbeat').length;
}

/** Centre of the bench HoldButton, scrolled into view. */
export async function benchCentre(page: Page): Promise<{ x: number; y: number }> {
  const btn = page.getByTestId('hold-bench');
  await btn.scrollIntoViewIfNeeded();
  const box = await btn.boundingBox();
  if (box === null) throw new Error('hold bench button has no box');
  return { x: box.x + box.width / 2, y: box.y + box.height / 2 };
}

/** Presses the primary mouse button on the bench control and waits for the run to start. */
export async function pressBench(page: Page): Promise<{ x: number; y: number }> {
  await clearHoldEvents(page);
  const c = await benchCentre(page);
  await page.mouse.move(c.x, c.y);
  expect(await holdEvents(page)).toEqual([]);
  await page.mouse.down();
  await expect.poll(async () => shape(await holdEvents(page))).toEqual(['start']);
  // At least two heartbeats: the run is live before any release path is exercised.
  await expect.poll(async () => heartbeats(await holdEvents(page))).toBeGreaterThanOrEqual(2);
  return c;
}

/** Waits until the log ends with exactly one stop with this reason. */
export async function expectStopped(page: Page, reason: string): Promise<void> {
  await expect.poll(async () => shape(await holdEvents(page))).toEqual(['start', `stop:${reason}`]);
}

/**
 * Proves nothing more happens: after doing everything that could plausibly revive the run
 * (pointer over the control with the button state as given, focus and visibility back), the log
 * still holds exactly one start and one stop, and no heartbeat after the stop. The wait spans
 * more than ten heartbeat intervals.
 */
export async function expectNoRestart(page: Page, reason: string): Promise<void> {
  const c = await benchCentre(page);
  await page.mouse.move(c.x + 3, c.y + 2);
  await page.mouse.move(c.x, c.y);
  await page.evaluate(() => {
    window.dispatchEvent(new Event('focus'));
  });
  await page.waitForTimeout(1200);
  const events = await holdEvents(page);
  expect(shape(events)).toEqual(['start', `stop:${reason}`]);
  const stopIdx = events.findIndex((e) => e.type === 'stop');
  expect(events.slice(stopIdx + 1)).toEqual([]);
}
