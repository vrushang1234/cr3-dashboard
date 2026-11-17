/**
 * The Stop region is always on screen and never covered, at the supported window sizes, with and
 * without a ConfirmDialog open.
 */
import { expect, test, type Page } from '@playwright/test';
import { openGallery } from './helpers.ts';

const SIZES = [
  { width: 1280, height: 720 },
  { width: 1920, height: 1080 },
] as const;

/** What element-from-point finds at the centre and the four corners (2 px inside). */
async function hitTest(page: Page): Promise<{ name: string; ok: boolean; found: string }[]> {
  return page.getByTestId('stop-button').evaluate((stop) => {
    const r = stop.getBoundingClientRect();
    const inset = 2;
    const points: [string, number, number][] = [
      ['centre', r.left + r.width / 2, r.top + r.height / 2],
      ['top-left', r.left + inset, r.top + inset],
      ['top-right', r.right - inset, r.top + inset],
      ['bottom-left', r.left + inset, r.bottom - inset],
      ['bottom-right', r.right - inset, r.bottom - inset],
    ];
    return points.map(([name, x, y]) => {
      const el = document.elementFromPoint(x, y);
      const ok = el !== null && (el === stop || stop.contains(el));
      const found =
        el === null ? 'nothing' : `${el.tagName.toLowerCase()}.${el.getAttribute('class') ?? ''}`;
      return { name, ok, found };
    });
  });
}

async function expectStopUsable(page: Page): Promise<void> {
  const stop = page.getByTestId('stop-button');
  await expect(stop).toBeVisible();
  await expect(stop).toBeEnabled();
  await expect(stop).toBeInViewport({ ratio: 1 });
  const box = await stop.boundingBox();
  expect(box).not.toBeNull();
  if (box === null) return;
  const vp = page.viewportSize();
  expect(box.x).toBeGreaterThanOrEqual(0);
  expect(box.y).toBeGreaterThanOrEqual(0);
  expect(box.x + box.width).toBeLessThanOrEqual(vp?.width ?? 0);
  expect(box.y + box.height).toBeLessThanOrEqual(vp?.height ?? 0);
  expect(box.width).toBeGreaterThanOrEqual(120);
  expect(box.height).toBeGreaterThanOrEqual(44);
  const hits = await hitTest(page);
  expect(hits.filter((h) => !h.ok)).toEqual([]);
  // A real mouse click at the centre registers exactly one press.
  const before = await page.evaluate(() => window.__cr3Gallery?.stopPresses() ?? -1);
  await page.mouse.click(box.x + box.width / 2, box.y + box.height / 2);
  await expect.poll(() => page.evaluate(() => window.__cr3Gallery?.stopPresses())).toBe(before + 1);
}

for (const size of SIZES) {
  test.describe(`${String(size.width)}x${String(size.height)}`, () => {
    test.use({ viewport: size });

    test('Stop is visible, enabled, uncovered and clickable', async ({ page }) => {
      await openGallery(page, { with3d: false, demo: false });
      await expectStopUsable(page);
      // Still true after scrolling the panel grid to the bottom.
      await page.locator('main').evaluate((m) => {
        m.scrollTop = m.scrollHeight;
      });
      await expectStopUsable(page);
    });

    test('Stop is visible, enabled, uncovered and clickable with a ConfirmDialog open', async ({
      page,
    }) => {
      await openGallery(page, { with3d: false, demo: false });
      await page.evaluate(() => window.__cr3Gallery?.openDialog());
      const dialog = page.getByTestId('confirm-dialog');
      await expect(dialog).toBeVisible();
      await expectStopUsable(page);
      await expect(dialog).toBeVisible(); // clicking Stop did not dismiss the dialog
      // Everything else is inert: a click on the page behind lands on the backdrop.
      const behind = await page.evaluate(() => {
        const el = document.elementFromPoint(40, 200);
        return el?.getAttribute('class') ?? '';
      });
      expect(behind).toContain('confirm-dialog__backdrop');
    });
  });
}
