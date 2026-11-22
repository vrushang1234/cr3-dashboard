import { copyFileSync, mkdtempSync, readFileSync } from 'node:fs';
import { tmpdir } from 'node:os';
import { join } from 'node:path';
import { expect, openLive, test, watch } from './fixtures.ts';
import { layoutSettled, settleControl } from './helpers2.ts';
import { JOG_BUTTONS, JOINTS } from './motion-helpers.ts';
import { slow } from './slow.ts';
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

/** The 3D view's bottom margin to the window's bottom edge, in pixels (negative: below it). */
async function viewerMargin(page: Page): Promise<number> {
  return page.evaluate(() => {
    const r = document.querySelector('[data-testid="panel-viewer"]')!.getBoundingClientRect();
    return Math.round((window.innerHeight - r.bottom) * 10) / 10;
  });
}

/** Ruling 170(a)/(b): the measurement, and its margin reported with the test. */
async function checkViewerAndJog(page: Page, label: string): Promise<void> {
  await expect(page.getByTestId('panel-viewer')).toBeVisible();
  await expect(page.getByTestId('panel-jog')).toBeVisible();
  expect(await page.evaluate(() => window.scrollY), 'the page has not been scrolled').toBe(0);
  const margin = await viewerMargin(page);
  test.info().annotations.push({ type: 'margin', description: `${label}: the 3D view ends ${String(margin)} px above the window's bottom` });
  console.log(`[ruling 170] ${label}: 3D view margin ${String(margin)} px at 1920 by 1080`);
  expect(await fullyInWindow(page, 'panel-viewer'), `the 3D view (${label}; margin ${String(margin)} px)`).toBe(true);
  for (const id of JOG_BUTTONS) expect(await fullyInWindow(page, id), id).toBe(true);
}

const STATE_HINTS_WHEN_DISABLED = ['control-hint-power-on', 'control-hint-disable', 'control-hint-clear-errors'];
const ALL_HINTS = ['control-hint-power-on', 'control-hint-enable', 'control-hint-disable', 'control-hint-clear-errors'];

test.describe('layout at 1920x1080', () => {
  test.use({ serverConfig: 'config-motion.yaml', viewport: { width: 1920, height: 1080 } });

  test('the 3D view and every jog button are in the window together, without scrolling', async ({
    page,
    server,
  }) => {
    // Ruling 170(a): measured only once the state has arrived and its three hints are shown.
    await openLive(page, server);
    await settleControl(page);
    await layoutSettled(page, 'disabled');
    for (const id of STATE_HINTS_WHEN_DISABLED) await expect(page.getByTestId(id), id).toBeVisible();
    await expect(page.getByTestId('control-hint-enable')).toHaveCount(0);
    await checkViewerAndJog(page, 'disabled, three hints');
  });

  test('the worst case of the Control panel: an operation pending, four hint lines', async ({ page, server }) => {
    /*
     * A FINDING against the page (BOARD.md ruling 170(b)), kept as a strict expected failure: with
     * an operation pending (Power On, the four hints "An operation is in progress." and the
     * operation's status line with its bar) the 3D view ends 8.7 px BELOW a 1080 px window
     * (measured by T7.16d; the same page with three hints and nothing pending: 14.9 px inside; a
     * tab without control: 59.3 px inside). `test.fail` is strict: once the page fits, this test
     * fails and the marker is removed with the correction (T7.18).
     */
    test.fail(true, 'ruling 170(b): the 3D view is 8.7 px below a 1920 by 1080 window with an operation pending');
    test.setTimeout(slow(90_000));
    await openLive(page, server);
    await settleControl(page);
    await server.sim('set_power', { powered: false, enabled: false });
    await layoutSettled(page, 'powered_off');
    await page.getByTestId('power-on').click();
    await expect(page.locator('[data-testid="operation-status"][data-pending="true"]')).toBeVisible({ timeout: slow(5_000) });
    for (const id of ALL_HINTS) {
      await expect(page.getByTestId(id), id).toHaveText('An operation is in progress.');
    }
    await checkViewerAndJog(page, 'an operation pending, four hints');
  });

  test('the Control panel of a tab without control: the L words in control-hint', async ({ page, server }) => {
    await openLive(page, server);
    await settleControl(page);
    const second = await page.context().newPage();
    try {
      await openLive(second, server);
      await expect(second.getByTestId('topbar-control')).toHaveAttribute('data-you-hold', 'false');
      await layoutSettled(second, 'disabled');
      await expect(second.getByTestId('control-hint')).toHaveText('Another tab has control');
      for (const id of ALL_HINTS) await expect(second.getByTestId(id), id).toHaveCount(0);
      await checkViewerAndJog(second, 'a tab without control');
    } finally {
      await second.close();
    }
  });

  test('the jog panel and the 3D view share one row (8 and 4 columns), the status panel is below', async ({
    page,
    server,
  }) => {
    await openLive(page, server);
    await settleControl(page);
    await layoutSettled(page, 'disabled');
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
