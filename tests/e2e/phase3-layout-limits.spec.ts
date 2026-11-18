import { copyFileSync, mkdtempSync, readFileSync } from 'node:fs';
import { tmpdir } from 'node:os';
import { join } from 'node:path';
import { expect, openLive, test, watch } from './fixtures.ts';
import { JOG_BUTTONS, JOINTS } from './motion-helpers.ts';
import type { Page } from '@playwright/test';

/**
 * The 3D view and the jog panel side by side (ruling 100 N4), and the joint-limits form on a robot
 * without limits (rulings 97 and 98): empty, every field typed, the numbers read back, saved only
 * after the confirmation.
 */

/** A copy of the configuration with no joint limits: saving writes to the copy, not the tracked file. */
const COPY_DIR = mkdtempSync(join(tmpdir(), 'cr3-e2e-limits-'));
const COPY = join(COPY_DIR, 'config.yaml');
copyFileSync(join(import.meta.dirname, 'config.yaml'), COPY);

/** Whether the whole element is inside the window, with nothing to scroll to. */
async function fullyInWindow(page: Page, testId: string): Promise<boolean> {
  return page.evaluate((id) => {
    const el = document.querySelector(`[data-testid="${id}"]`);
    if (el === null) return false;
    const r = el.getBoundingClientRect();
    return r.top >= 0 && r.left >= 0 && r.bottom <= window.innerHeight && r.right <= window.innerWidth;
  }, testId);
}

test.describe('layout at 1920x1080', () => {
  test.use({ serverConfig: 'config-motion.yaml', viewport: { width: 1920, height: 1080 } });

  test('the 3D view and every jog button are in the window together, without scrolling', async ({
    page,
    server,
  }) => {
    await openLive(page, server);
    await expect(page.getByTestId('panel-viewer')).toBeVisible();
    await expect(page.getByTestId('panel-jog')).toBeVisible();
    expect(await page.evaluate(() => window.scrollY), 'the page has not been scrolled').toBe(0);
    expect(await fullyInWindow(page, 'panel-viewer'), 'the 3D view').toBe(true);
    for (const id of JOG_BUTTONS) expect(await fullyInWindow(page, id), id).toBe(true);
  });

  test('the jog panel and the 3D view share one row (8 and 4 columns), the status panel is below', async ({
    page,
    server,
  }) => {
    await openLive(page, server);
    type Box = { x: number; y: number; width: number; height: number };
    const boxes = async (): Promise<Record<'jog' | 'viewer' | 'status', Box>> =>
      page.evaluate(() => {
        const rect = (id: string): Box => {
          const r = document.querySelector(`[data-testid="${id}"]`)!.getBoundingClientRect();
          return { x: r.x, y: r.y + window.scrollY, width: r.width, height: r.height };
        };
        return { jog: rect('panel-jog'), viewer: rect('panel-viewer'), status: rect('panel-status') };
      });
    // The page settles as the robot's state arrives: wait for the two tops to agree, in one read.
    await expect
      .poll(
        async () => {
          const { jog, viewer } = await boxes();
          return Math.abs(jog.y - viewer.y);
        },
        { message: 'the jog panel and the 3D view start on the same row' },
      )
      .toBeLessThan(4);
    const { jog, viewer, status } = await boxes();
    expect(jog.x, 'the jog panel is to the left of the viewer').toBeLessThan(viewer.x);
    expect(jog.width, 'the jog panel is about twice as wide').toBeGreaterThan(viewer.width * 1.6);
    expect(status.y, 'the status panel is below both').toBeGreaterThanOrEqual(
      Math.max(jog.y + jog.height, viewer.y + viewer.height) - 1,
    );
  });
});

test.describe('the limits form on a robot without limits', () => {
  test.use({ serverConfig: COPY });

  test('starts empty, needs every field, reads the twelve numbers back and saves only after the confirmation', async ({
    page,
    server,
  }) => {
    const seen = watch(page);
    await openLive(page, server);
    await expect(page.getByTestId('limits-section')).toBeVisible();
    for (const n of JOINTS) {
      for (const side of ['lower', 'upper']) {
        await expect(page.getByTestId(`limits-j${String(n)}-${side}`), `J${String(n)} ${side}`).toHaveValue('');
      }
    }
    // One field left empty: refused on the page, nothing sent, nothing read back.
    for (const n of JOINTS) {
      await page.getByTestId(`limits-j${String(n)}-lower`).fill('-90');
      if (n !== 4) await page.getByTestId(`limits-j${String(n)}-upper`).fill('90');
    }
    await page.getByTestId('limits-save').click();
    await expect(page.getByTestId('limits-problem')).toContainText(/Enter a number/);
    await expect(page.getByTestId('limits-confirm')).toHaveCount(0);
    expect(seen.writes().filter((w) => /joint-limits/.test(w))).toEqual([]);
    // All twelve typed: the numbers are shown back, and still nothing has been sent.
    await page.getByTestId('limits-j4-upper').fill('95.5');
    await page.getByTestId('limits-save').click();
    const readBack = page.getByTestId('limits-confirm');
    await expect(readBack).toBeVisible();
    await expect(readBack.locator('li')).toHaveCount(6);
    await expect(readBack.locator('li').nth(3)).toContainText('-90 to 95.5');
    expect(seen.writes().filter((w) => /joint-limits/.test(w))).toEqual([]);
    expect(readFileSync(COPY, 'utf-8')).toMatch(/joint_limits_deg:\s*null/);
    // Editing a field cancels the read-back.
    await page.getByTestId('limits-j1-lower').fill('-80');
    await expect(readBack).toHaveCount(0);
    expect(seen.writes().filter((w) => /joint-limits/.test(w))).toEqual([]);
    // Read back again and confirm: exactly one PUT, and the file has the numbers.
    await page.getByTestId('limits-save').click();
    await expect(readBack).toBeVisible();
    await page.getByTestId('limits-confirm-save').click();
    await expect(page.getByTestId('limits-saved')).toBeVisible();
    expect(seen.writes().filter((w) => /PUT .*joint-limits/.test(w))).toHaveLength(1);
    const saved = readFileSync(COPY, 'utf-8');
    expect(saved).not.toMatch(/joint_limits_deg:\s*null/);
    expect(saved).toContain('95.5');
  });
});
