/**
 * ArmViewer3D in a real browser with WebGL (SwiftShader when there is no GPU): it draws, the
 * drawing changes with the joints, and its flange position matches an independent calculation.
 */
import { expect, test, type Page } from '@playwright/test';
import { openGallery } from './helpers.ts';
import { EXPECTED } from '../unit/cr3Fixture.ts';
import { independentFlange } from '../unit/independentFk.ts';

const POSES: readonly (readonly number[])[] = [
  [0, 0, 0, 0, 0, 0],
  [45, -30, 70, 20, -60, 90],
  [-110, 35, -95, 150, 40, -45],
];

interface ImageStats {
  width: number;
  height: number;
  /** Share of pixels that differ from the corner (background) colour. */
  nonBackground: number;
  distinctColours: number;
}

/** Decodes PNG bytes in the page (no extra dependency) and returns raw RGBA. */
async function rgba(page: Page, png: Buffer): Promise<{ w: number; h: number; data: number[] }> {
  return page.evaluate(async (b64) => {
    const bytes = Uint8Array.from(atob(b64), (c) => c.charCodeAt(0));
    const bmp = await createImageBitmap(new Blob([bytes], { type: 'image/png' }));
    const c = new OffscreenCanvas(bmp.width, bmp.height);
    const ctx = c.getContext('2d');
    if (ctx === null) throw new Error('no 2d context');
    ctx.drawImage(bmp, 0, 0);
    return {
      w: bmp.width,
      h: bmp.height,
      data: [...ctx.getImageData(0, 0, bmp.width, bmp.height).data],
    };
  }, png.toString('base64'));
}

function stats(img: { w: number; h: number; data: number[] }): ImageStats {
  const d = img.data;
  // Background: the most frequent colour in the view.
  const counts = new Map<number, number>();
  for (let i = 0; i < d.length; i += 4) {
    const key = ((d[i] ?? 0) << 16) | ((d[i + 1] ?? 0) << 8) | (d[i + 2] ?? 0);
    counts.set(key, (counts.get(key) ?? 0) + 1);
  }
  let bgKey = 0;
  let bgCount = -1;
  for (const [k, n] of counts) {
    if (n > bgCount) {
      bgKey = k;
      bgCount = n;
    }
  }
  const bg = [(bgKey >> 16) & 255, (bgKey >> 8) & 255, bgKey & 255];
  let differ = 0;
  for (let i = 0; i < d.length; i += 4) {
    const diff =
      Math.abs((d[i] ?? 0) - (bg[0] ?? 0)) +
      Math.abs((d[i + 1] ?? 0) - (bg[1] ?? 0)) +
      Math.abs((d[i + 2] ?? 0) - (bg[2] ?? 0));
    if (diff > 24) differ++;
  }
  return {
    width: img.w,
    height: img.h,
    nonBackground: differ / (d.length / 4),
    distinctColours: counts.size,
  };
}

function changedShare(a: { data: number[] }, b: { data: number[] }): number {
  let changed = 0;
  for (let i = 0; i < a.data.length; i += 4) {
    const diff =
      Math.abs((a.data[i] ?? 0) - (b.data[i] ?? 0)) +
      Math.abs((a.data[i + 1] ?? 0) - (b.data[i + 1] ?? 0)) +
      Math.abs((a.data[i + 2] ?? 0) - (b.data[i + 2] ?? 0));
    if (diff > 24) changed++;
  }
  return changed / (a.data.length / 4);
}

test('@gpu renders the CR3, changes with the joints, and reports the flange position', async ({
  page,
}) => {
  await openGallery(page);
  await page.evaluate(() => window.__cr3Gallery?.setDemo(false));
  await expect
    .poll(() => page.evaluate(() => window.__cr3Gallery?.arm()?.status()), { timeout: 60_000 })
    .toBe('ready');
  const host = page.locator('[data-testid="arm-viewer-light"] .arm-viewer__host');
  await host.scrollIntoViewIfNeeded();

  const shots: { w: number; h: number; data: number[] }[] = [];
  for (const q of POSES) {
    const before = await page.evaluate(() => window.__cr3Gallery?.arm()?.renderCount() ?? 0);
    await page.evaluate((joints) => window.__cr3Gallery?.arm()?.setJointsDeg(joints), [...q]);
    // Wait for the frame that shows these joints, then for it to reach the screen.
    await expect
      .poll(() => page.evaluate(() => window.__cr3Gallery?.arm()?.renderCount() ?? 0))
      .toBeGreaterThan(before);
    await page.evaluate(
      () =>
        new Promise<void>((resolve) => {
          requestAnimationFrame(() => {
            requestAnimationFrame(() => {
              resolve();
            });
          });
        }),
    );
    const png = await host.screenshot({
      path: test.info().outputPath(`pose-${String(shots.length + 1)}.png`),
    });
    const img = await rgba(page, png);
    const s = stats(img);
    console.log(`pose ${JSON.stringify(q)}: ${JSON.stringify(s)}`);
    expect(s.nonBackground).toBeGreaterThan(0.03); // the arm and grid cover part of the view
    expect(s.nonBackground).toBeLessThan(0.9); // and the background shows around them
    expect(s.distinctColours).toBeGreaterThan(50); // shaded geometry, not a flat fill
    shots.push(img);

    const got = await page.evaluate(
      () => window.__cr3Gallery?.arm()?.getFlangePositionMm() ?? null,
    );
    expect(got).not.toBeNull();
    const want = independentFlange(EXPECTED, q).p;
    const err = Math.max(...want.map((w, i) => Math.abs(w - (got?.[i] ?? Number.NaN))));
    console.log(
      `pose ${JSON.stringify(q)}: flange ${JSON.stringify(got)} mm, |error| max ${err.toExponential(2)} mm`,
    );
    expect(err).toBeLessThan(0.01);
  }
  for (let i = 1; i < shots.length; i++) {
    const a = shots[i - 1];
    const b = shots[i];
    if (a === undefined || b === undefined) throw new Error('missing screenshot');
    const share = changedShare(a, b);
    console.log(
      `pose ${String(i)} vs ${String(i + 1)}: ${(share * 100).toFixed(1)} % of pixels changed`,
    );
    expect(share).toBeGreaterThan(0.01);
  }

  // Idle means idle: no frames are drawn while nothing changes.
  const idleStart = await page.evaluate(() => window.__cr3Gallery?.arm()?.renderCount() ?? 0);
  await page.waitForTimeout(1000);
  expect(await page.evaluate(() => window.__cr3Gallery?.arm()?.renderCount() ?? 0)).toBe(idleStart);
});
