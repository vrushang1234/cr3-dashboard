import { expect, openLive, test, watch } from './fixtures.ts';
import { enableArm, layoutSettled, settleControl, stateOf } from './helpers2.ts';
import { POSE_A, POSE_B, createPointsByApi, placeArm, shot } from './phase4-helpers.ts';
import { slow } from './slow.ts';
import type { Page } from '@playwright/test';

test.use({ serverConfig: 'config-motion.yaml' });

/** Whole element inside the window, as the page is scrolled now. */
async function fullyInWindow(page: Page, testId: string): Promise<{ ok: boolean; box: string }> {
  return page.evaluate((id) => {
    const el = document.querySelector(`[data-testid="${id}"]`);
    if (el === null) return { ok: false, box: 'missing' };
    const r = el.getBoundingClientRect();
    return {
      ok: r.top >= 0 && r.bottom <= window.innerHeight && r.left >= 0 && r.right <= window.innerWidth,
      box: `top ${String(Math.round(r.top))} bottom ${String(Math.round(r.bottom))} of ${String(window.innerHeight)}`,
    };
  }, testId);
}

for (const [width, height] of [
  // 720 px is the suite's default height and a common laptop's (BOARD.md ruling 133(a)).
  [1280, 720],
  [1920, 1080],
] as const) {
  test(`L50 with 50 points at ${String(width)} px: the controls stay in the window, the list scrolls, the plan card is in view (ruling 131(c))`, async ({
    page,
    server,
  }, testInfo) => {
    test.setTimeout(slow(120_000));
    const seen = watch(page);
    await page.setViewportSize({ width, height });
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
    await layoutSettled(page, 'enabled_idle'); // ruling 170(a): the state's words are shown

    // The Points panel in view: its top at the top of the window.
    await page.getByTestId('panel-points').evaluate((el) => {
      el.scrollIntoView({ block: 'start' });
    });
    const list = page.getByTestId('point-list');
    await expect(list).toHaveClass(/points-list/);
    const sizes = await list.evaluate((el) => ({ client: el.clientHeight, scroll: el.scrollHeight }));
    expect(sizes.scroll, 'the list has more rows than its height').toBeGreaterThan(sizes.client);
    expect(sizes.client, 'the list is 24 em high at most').toBeLessThan(height * 0.75);
    for (const id of ['drag-toggle', 'point-save', 'goto-run', 'goto-status']) {
      const where = await fullyInWindow(page, id);
      expect(where.ok, `${id} is inside the ${String(height)} px window without scrolling the page (${where.box})`).toBe(true);
    }
    const noHScroll = (): Promise<number> =>
      page.evaluate(() => document.documentElement.scrollWidth - document.documentElement.clientWidth);
    expect(await noHScroll(), 'horizontal scroll').toBeLessThanOrEqual(0);
    await shot(page, testInfo, 'points-50');

    // The list scrolls by wheel and by keyboard.
    const box = (await list.boundingBox())!;
    await page.mouse.move(box.x + box.width / 2, box.y + box.height / 2);
    await page.mouse.wheel(0, 400);
    await expect.poll(async () => list.evaluate((el) => el.scrollTop), { timeout: slow(5_000) }).toBeGreaterThan(100);
    const afterWheel = await list.evaluate((el) => el.scrollTop);
    await list.focus();
    await page.keyboard.press('PageDown');
    await expect.poll(async () => list.evaluate((el) => el.scrollTop), { timeout: slow(5_000) }).toBeGreaterThan(afterWheel);
    await page.keyboard.press('End');
    await expect
      .poll(async () => list.evaluate((el) => el.scrollHeight - el.clientHeight - el.scrollTop), { timeout: slow(5_000) })
      .toBeLessThan(2);

    // Check the joint path to the last row: its plan card and Hold to run are visible.
    const lastRow = page.getByTestId('point-item').filter({ hasText: 'P50' });
    await lastRow.getByTestId('point-plan-joint').click();
    await expect(page.getByTestId('goto-plan')).toHaveAttribute('data-status', 'ready', { timeout: slow(15_000) });
    await expect(lastRow).toHaveAttribute('data-planned', 'true');
    for (const id of ['goto-plan', 'goto-run']) {
      await expect(page.getByTestId(id)).toBeVisible();
      const where = await fullyInWindow(page, id);
      expect(where.ok, `${id} is inside the window after Check joint path on the last row (${where.box})`).toBe(true);
    }
    await expect(page.getByTestId('goto-run')).toBeEnabled();
    expect(await noHScroll(), 'horizontal scroll after the plan').toBeLessThanOrEqual(0);

    // The drag section under a latched Stop.
    await page.getByTestId('stop-button').click();
    await expect(stateOf(page)).toHaveAttribute('data-state', 'stop_latched', { timeout: slow(10_000) });
    await page.getByTestId('drag-section').scrollIntoViewIfNeeded();
    await page.getByTestId('drag-section').screenshot({ path: testInfo.outputPath('drag-under-stop.png') });
    expect(seen.consoleErrors).toEqual([]);
  });
}
