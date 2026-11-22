import { expect, openLive, test, type SimServer } from './fixtures.ts';
import { enableArm, layoutSettled, settleControl, simSwitch, stateOf } from './helpers2.ts';
import { POSE_A, POSE_B, createPointsByApi, placeArm } from './phase4-helpers.ts';
import { slow } from './slow.ts';
import type { Page } from '@playwright/test';

/**
 * Ruling 164(a), `ui.md` 2.2: the DOCUMENT never scrolls. The shell is exactly one window tall and
 * positioned, so every visually hidden label (absolutely positioned, 1 px) inside it is contained
 * and clipped there; only the panel area scrolls, so bringing any element into view leaves the top
 * bar where it is.
 *
 * Every state the ruling names is reached, at the two supported sizes (1280 by 720, 1920 by 1080:
 * the document is neither taller nor wider than the window) and at the three unsupported ones
 * (800 by 500, 1024 by 600, 1279 by 720: the shell scrolls sideways there by ruling 152(g), so only
 * the vertical half is asserted). In each: for the last element of every panel, after
 * `scrollIntoView()` the window's `scrollY` is 0 and the top bar's box has not moved (at a
 * supported size its top is 0; at an unsupported size the line about the window sits above it, so
 * "has not moved" is what is asserted).
 *
 * Proven by breaking the product: `frontend/src/shell/AppShell.css`, `position: relative` removed
 * from `.app-shell__main` (the panel area): the hidden labels then have the shell as their
 * containing block, and bringing a panel's last element into view scrolls the shell and moves the
 * top bar (catalogue B190, caught); removed from both `.app-shell` and `.app-shell__main`: the
 * tests fail at the first state (catalogue B191, caught). Removed from `.app-shell`
 * ALONE changes nothing (catalogue B192, `redundant`: the panel area is positioned too).
 */

const SUPPORTED = [
  [1280, 720],
  [1920, 1080],
] as const;
const UNSUPPORTED = [
  [800, 500],
  [1024, 600],
  [1279, 720],
] as const;

interface Measure {
  scrollHeight: number;
  clientHeight: number;
  scrollWidth: number;
  clientWidth: number;
  scrollY: number;
  topbarTop: number;
}

async function measure(page: Page): Promise<Measure> {
  return page.evaluate(() => ({
    scrollHeight: document.documentElement.scrollHeight,
    clientHeight: document.documentElement.clientHeight,
    scrollWidth: document.documentElement.scrollWidth,
    clientWidth: document.documentElement.clientWidth,
    scrollY: window.scrollY,
    topbarTop: document.querySelector('.app-shell__topbar')?.getBoundingClientRect().top ?? Number.NaN,
  }));
}

/** The document check in the current state at every size; `label` names the state. Measured only
 * once the robot's state has arrived and the Control panel shows its words (ruling 170(a)). */
async function checkAtEverySize(page: Page, label: string): Promise<void> {
  await layoutSettled(page);
  const sizes = [
    ...SUPPORTED.map(([w, h]) => ({ w, h, supported: true })),
    ...UNSUPPORTED.map(([w, h]) => ({ w, h, supported: false })),
  ];
  for (const { w, h, supported } of sizes) {
    const where = `${label} at ${String(w)} by ${String(h)}`;
    await page.setViewportSize({ width: w, height: h });
    await expect
      .poll(async () => (await measure(page)).clientHeight, { message: `${where}: the window is ${String(h)} high` })
      .toBe(h);
    // The line about a too small window comes and goes with the window, a moment after it.
    await expect(page.getByTestId('window-too-small'), `${where}: the notice line`).toHaveCount(
      supported ? 0 : 1,
    );
    const before = await measure(page);
    expect(before.scrollHeight, `${where}: document scrollHeight ${String(before.scrollHeight)}`).toBe(
      before.clientHeight,
    );
    if (supported) {
      expect(before.scrollWidth, `${where}: document scrollWidth ${String(before.scrollWidth)}`).toBe(
        before.clientWidth,
      );
    }
    const panels = await page.evaluate(() =>
      [...document.querySelectorAll('[data-testid^="panel-"]')].map((el) => el.getAttribute('data-testid') ?? ''),
    );
    expect(panels.length, `${where}: the panels found`).toBeGreaterThan(3);
    for (const id of panels) {
      // The last element of the panel, however deep (a visually hidden label is the usual one).
      const moved = await page.evaluate((testId) => {
        const panel = document.querySelector(`[data-testid="${testId}"]`);
        const all = panel === null ? [] : [...panel.querySelectorAll('*')];
        const last = all.at(-1) ?? panel;
        last?.scrollIntoView();
        return {
          scrollY: window.scrollY,
          top: document.querySelector('.app-shell__topbar')?.getBoundingClientRect().top ?? Number.NaN,
          last: last === null || last === undefined ? 'none' : `${last.tagName.toLowerCase()}.${last.className.toString()}`,
        };
      }, id);
      expect(moved.scrollY, `${where}: window.scrollY after bringing the end of ${id} (${moved.last}) into view`).toBe(0);
      if (supported) {
        expect(moved.top, `${where}: top bar's top after ${id}`).toBe(0);
      } else {
        expect(moved.top, `${where}: top bar's top after ${id} (was ${String(before.topbarTop)})`).toBe(
          before.topbarTop,
        );
      }
    }
    const after = await measure(page);
    expect(after.scrollHeight, `${where}: document scrollHeight after the scrolls`).toBe(after.clientHeight);
    if (supported) expect(after.scrollWidth, `${where}: scrollWidth after the scrolls`).toBe(after.clientWidth);
  }
}

async function record(server: SimServer, label: string): Promise<void> {
  const started = await server.api('POST', '/robots/cr3/recordings', { label });
  expect(started.status, JSON.stringify(started.body)).toBeLessThan(300);
  const stopped = await server.api('POST', '/robots/cr3/recordings/stop');
  expect(stopped.status, JSON.stringify(stopped.body)).toBeLessThan(300);
}

test.describe('164(a) the document never scrolls (one robot)', () => {
  test.beforeEach(async ({ page }) => {
    await page.setViewportSize({ width: 1280, height: 720 });
  });

  test('D1 disabled', async ({ page, server }) => {
    test.setTimeout(slow(120_000));
    await openLive(page, server);
    await settleControl(page);
    await checkAtEverySize(page, 'disabled');
  });

  test('D2 enabled', async ({ page, server }) => {
    test.setTimeout(slow(120_000));
    await openLive(page, server);
    await enableArm(page);
    await checkAtEverySize(page, 'enabled');
  });

  test('D4 a dialog open', async ({ page, server }) => {
    test.setTimeout(slow(120_000));
    await openLive(page, server);
    await settleControl(page);
    await page.getByTestId('enable').click();
    await expect(page.getByTestId('confirm-enable')).toBeVisible();
    await checkAtEverySize(page, 'a dialog open');
  });

  test('D5 a latched Stop', async ({ page, server }) => {
    test.setTimeout(slow(120_000));
    await openLive(page, server);
    await enableArm(page);
    await page.getByTestId('stop-button').click();
    await expect(stateOf(page)).toHaveAttribute('data-state', 'stop_latched', { timeout: slow(10_000) });
    await expect(page.getByTestId('stop-status')).toBeVisible();
    await checkAtEverySize(page, 'a latched Stop');
  });

  test('D6 the E-stop instruction up', async ({ page, server }) => {
    test.setTimeout(slow(120_000));
    await openLive(page, server);
    await enableArm(page);
    await simSwitch(page, 'sim-drift');
    await simSwitch(page, 'sim-stop-ignored');
    await page.getByTestId('stop-button').click();
    await expect(page.getByTestId('estop-overlay')).toBeVisible({ timeout: slow(10_000) });
    await checkAtEverySize(page, 'the E-stop instruction up');
  });

  test('D8 53 recordings', async ({ page, server }) => {
    test.setTimeout(slow(300_000));
    for (let n = 1; n <= 53; n += 1) await record(server, `r${String(n).padStart(2, '0')}`);
    await openLive(page, server);
    await settleControl(page);
    await expect(page.getByTestId('record-list')).toHaveAttribute('data-total', '53', { timeout: slow(15_000) });
    await expect(page.getByTestId('recordings-more')).toHaveAttribute('data-count', '3');
    await checkAtEverySize(page, '53 recordings');
  });
});

test.describe('164(a) the document never scrolls (50 saved points)', () => {
  test.use({ serverConfig: 'config-motion.yaml' });

  test('D3 50 saved points', async ({ page, server }) => {
    test.setTimeout(slow(180_000));
    await page.setViewportSize({ width: 1280, height: 720 });
    await placeArm(server, POSE_A);
    await openLive(page, server);
    await settleControl(page);
    await createPointsByApi(page, server, 49);
    await placeArm(server, POSE_B);
    const clientId = await page.evaluate(() => sessionStorage.getItem('cr3-client-id'));
    // The server judges "at rest" from its own feedback: ask until it has seen the arm stand still.
    await expect
      .poll(
        async () => (await server.api('POST', '/robots/cr3/points', { name: 'P50' }, clientId ?? '')).status,
        { timeout: slow(15_000) },
      )
      .toBeLessThan(300);
    await placeArm(server, POSE_A);
    await expect(page.getByTestId('point-item')).toHaveCount(50, { timeout: slow(15_000) });
    await enableArm(page);
    await checkAtEverySize(page, '50 saved points');
  });
});

test.describe('164(a) the document never scrolls (two robots)', () => {
  test.use({ serverConfig: 'config-two-full.yaml' });

  test('D7 two robots, each chosen in turn', async ({ page, server }) => {
    test.setTimeout(slow(180_000));
    await page.setViewportSize({ width: 1280, height: 720 });
    await openLive(page, server);
    await settleControl(page);
    await expect(page.getByTestId('robot-select')).toBeVisible();
    await checkAtEverySize(page, 'two robots (cr3)');
    await page.setViewportSize({ width: 1280, height: 720 });
    await page.getByTestId('robot-select').locator('select').selectOption('cr3b');
    await expect(page.getByTestId('panel-jog')).toBeVisible();
    await checkAtEverySize(page, 'two robots (cr3b)');
  });
});
