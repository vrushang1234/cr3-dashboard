import { expect, openLive, test, watch } from './fixtures.ts';
import {
  POSE_A,
  POSE_B,
  dialogButton,
  openPoints,
  placeArm,
  pointRow,
  savePoint,
  shot,
} from './phase4-helpers.ts';
import type { Page } from '@playwright/test';
import { stopCalledSafety } from './helpers.ts';
import { stopButtonOnTop } from './helpers2.ts';

test.use({ serverConfig: 'config-motion.yaml' });

/** After the arm was placed from outside: the page no longer says "not at rest", for a second running. */
async function pageSeesArmAtRest(page: Page): Promise<void> {
  let since = 0;
  await expect
    .poll(async () => {
      const hint = (await page.getByTestId('points-hint').textContent().catch(() => '')) ?? '';
      if (/not at rest/.test(hint)) since = 0;
      else if (since === 0) since = performance.now();
      return since !== 0 && performance.now() - since > 1_000;
    }, { timeout: 15_000 })
    .toBe(true);
}

test('P1 save a point: the dialog shows the position, nothing is stored before confirming, the row shows flags', async ({
  page,
  server,
}, testInfo) => {
  const seen = watch(page);
  await placeArm(server, POSE_A);
  await openPoints(page, server);
  await expect(page.getByTestId('point-name')).toHaveValue('');
  await expect(page.getByTestId('point-empty')).toBeVisible();
  await expect(page.getByTestId('point-save')).toBeDisabled();
  await page.getByTestId('point-name').fill('Home shelf');
  await page.getByTestId('point-save').click();
  await expect(page.getByTestId('confirm-point-save')).toBeVisible();
  await expect(page.getByTestId('confirm-point-name')).toHaveText('Home shelf');
  for (let i = 0; i < 6; i += 1) {
    await expect(page.getByTestId(`point-present-j${String(i + 1)}`)).toHaveText(
      (POSE_A[i] as number).toFixed(2),
    );
  }
  await expect(page.getByTestId('point-present-pose')).toContainText('X ');
  await expect(page.getByTestId('point-present-frames')).toContainText('user frame 0, active tool 0');
  expect(seen.writes().filter((w) => /points/.test(w)), 'nothing sent before the confirmation').toEqual([]);
  expect(await stopButtonOnTop(page), 'Stop is on top of the save dialog').toBe(true);
  expect(await stopCalledSafety(page)).toEqual([]);
  await shot(page, testInfo, 'points-save-dialog');
  await page.getByTestId('confirm-dialog').getByRole('button', { name: /cancel/i }).click();
  await expect(page.getByTestId('point-empty')).toBeVisible();
  expect((await server.api('GET', '/robots/cr3/points')).body).toEqual([]);

  await page.getByTestId('point-save').click();
  await dialogButton(page, 'Save point').click();
  const row = pointRow(page, 'Home shelf');
  await expect(row).toBeVisible();
  await expect(row.getByTestId('point-item-joints')).toContainText('10.00, -20.00, 60.00, 5.00, 45.00, 0.00');
  await expect(row.getByTestId('point-here')).toHaveText('arm is here');
  await expect(page.getByTestId('point-name')).toHaveValue('');
  expect(seen.writes().filter((w) => /POST .*points/.test(w))).toHaveLength(1);
  await placeArm(server, POSE_B);
  await expect(row.getByTestId('point-here')).toHaveCount(0);
  await shot(page, testInfo, 'points-one-saved');
  expect(seen.consoleErrors).toEqual([]);
});

test('P2 name rules: empty is not sendable, too long and taken show the server message', async ({
  page,
  server,
}) => {
  await placeArm(server, POSE_A);
  await openPoints(page, server);
  await page.getByTestId('point-name').fill('   ');
  await expect(page.getByTestId('point-save')).toBeDisabled();
  await savePoint(page, 'dup');
  await page.getByTestId('point-name').fill('dup');
  await page.getByTestId('point-save').click();
  await dialogButton(page, 'Save point').click();
  await expect(page.getByTestId('point-error')).toBeVisible();
  console.log('TAKEN:', await page.getByTestId('point-error').textContent());
  await expect(page.getByTestId('point-error')).toContainText(/taken|already|exists|same name/i);
  await expect(page.getByTestId('point-item')).toHaveCount(1);
  await page.getByTestId('point-name').fill('x'.repeat(300));
  await page.getByTestId('point-save').click();
  await dialogButton(page, 'Save point').click();
  console.log('LONG:', await page.getByTestId('point-error').textContent());
  await expect(page.getByTestId('point-error')).toContainText(/long|characters/i);
  await expect(page.getByTestId('point-item')).toHaveCount(1);
});

test('P3 rename, re-teach and delete, each after its own dialog; a second tab follows and cannot change', async ({
  page,
  server,
  context,
}, testInfo) => {
  const seen = watch(page);
  await placeArm(server, POSE_A);
  await openPoints(page, server);
  await savePoint(page, 'one');
  const second = await context.newPage();
  await openLive(second, server);
  await expect(pointRow(second, 'one')).toBeVisible();
  for (const id of ['point-rename', 'point-reteach', 'point-delete', 'point-plan-joint', 'point-plan-linear', 'point-save']) {
    await expect(second.getByTestId(id).first(), id).toBeDisabled();
  }
  await expect(second.getByTestId('points-hint')).toContainText(/another tab|control/i);
  await shot(second, testInfo, 'points-not-in-control');

  await pointRow(page, 'one').getByTestId('point-rename').click();
  await expect(page.getByTestId('point-rename-input')).toHaveValue('one');
  await dialogButton(page, 'Rename').click();
  await expect(page.getByTestId('point-rename-problem')).toBeVisible();
  await page.getByTestId('point-rename-input').fill('uno');
  await dialogButton(page, 'Rename').click();
  await expect(pointRow(page, 'uno')).toBeVisible();
  await expect(pointRow(second, 'uno')).toBeVisible();
  await expect(pointRow(second, 'one')).toHaveCount(0);

  await placeArm(server, POSE_B);
  await pageSeesArmAtRest(page);
  await pointRow(page, 'uno').getByTestId('point-reteach').click();
  await expect(page.getByTestId('point-stored-j1')).toHaveText('10.00');
  await expect(page.getByTestId('point-present-j1')).toHaveText('30.00');
  await dialogButton(page, 'Re-teach').click();
  await expect(pointRow(page, 'uno').getByTestId('point-item-joints')).toContainText('30.00, -10.00');
  await expect(pointRow(second, 'uno').getByTestId('point-item-joints')).toContainText('30.00, -10.00');

  await pointRow(page, 'uno').getByTestId('point-delete').click();
  await expect(page.getByTestId('confirm-point-delete')).toContainText('uno');
  await dialogButton(page, 'Delete point').click();
  await expect(page.getByTestId('point-empty')).toBeVisible();
  await expect(second.getByTestId('point-empty')).toBeVisible();
  expect(seen.writes().filter((w) => /PATCH/.test(w))).toHaveLength(2);
  expect(seen.writes().filter((w) => /DELETE/.test(w))).toHaveLength(1);
  expect(seen.consoleErrors).toEqual([]);
});

test('P4 layout: Points and Gripper share one row below jog and viewer, no horizontal scroll', async ({
  page,
  server,
}) => {
  await openLive(page, server);
  for (const [w, h] of [[1280, 720], [1920, 1080]] as const) {
    await page.setViewportSize({ width: w, height: h });
    const r = await page.evaluate(() => {
      const rect = (id: string) => {
        const b = document.querySelector(`[data-testid="${id}"]`)!.getBoundingClientRect();
        return { x: b.x, y: b.y + window.scrollY, w: b.width, h: b.height };
      };
      return {
        p: rect('panel-points'), g: rect('panel-gripper'), j: rect('panel-jog'), v: rect('panel-viewer'),
        s: rect('panel-status'),
        scroll: document.documentElement.scrollWidth - document.documentElement.clientWidth,
      };
    });
    const label = `${String(w)}px`;
    expect(r.scroll, `horizontal scroll at ${label}`).toBeLessThanOrEqual(0);
    if (w >= 1280) {
      expect(Math.abs(r.p.y - r.g.y), `points and gripper on one row at ${label}`).toBeLessThan(4);
      expect(r.p.x + r.p.w, 'no overlap').toBeLessThanOrEqual(r.g.x + 1);
      expect(r.p.y, 'below jog and viewer').toBeGreaterThanOrEqual(Math.max(r.j.y + r.j.h, r.v.y + r.v.h) - 1);
      expect(r.s.y, 'status panel below').toBeGreaterThanOrEqual(r.p.y + Math.min(r.p.h, r.g.h) - 1);
      expect(r.p.w).toBeGreaterThan(r.g.w * 1.6);
    }
  }
});

test.describe('limits not configured', () => {
  test.use({ serverConfig: 'config.yaml' });
  test('P5 points can be saved but a path cannot be checked, with the reason shown', async ({
    page,
    server,
  }, testInfo) => {
    await placeArm(server, POSE_A);
    await openPoints(page, server);
    await savePoint(page, 'nolimit');
    const row = pointRow(page, 'nolimit');
    await expect(row.getByTestId('point-plan-joint')).toBeDisabled();
    await expect(page.getByTestId('points-hint')).toBeVisible();
    console.log('HINT:', await page.getByTestId('points-hint').textContent());
    await shot(page, testInfo, 'points-no-limits');
  });
});
