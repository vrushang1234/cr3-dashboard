import { expect, openLive, test, watch } from './fixtures.ts';
import { enableArm, stateOf, stopButtonOnTop } from './helpers2.ts';
import {
  POSE_A,
  dialogButton,
  names,
  placeArm,
  pointRow,
  savePoint,
  shot,
} from './phase4-helpers.ts';
import { slow } from './slow.ts';
import type { Page } from '@playwright/test';

test.use({ serverConfig: 'config-motion.yaml' });

const OPENERS: { name: string; testId: string; open: (page: Page) => Promise<void> }[] = [
  {
    name: 'save',
    testId: 'confirm-point-save',
    open: async (page) => {
      await page.getByTestId('point-name').fill('Another');
      await page.getByTestId('point-save').click();
    },
  },
  {
    name: 'rename',
    testId: 'confirm-point-rename',
    open: async (page) => {
      await pointRow(page, 'A').getByTestId('point-rename').click();
    },
  },
  {
    name: 're-teach',
    testId: 'confirm-point-reteach',
    open: async (page) => {
      await pointRow(page, 'A').getByTestId('point-reteach').click();
    },
  },
  {
    name: 'delete',
    testId: 'confirm-point-delete',
    open: async (page) => {
      await pointRow(page, 'A').getByTestId('point-delete').click();
    },
  },
  {
    name: 'drag on',
    testId: 'confirm-drag',
    open: async (page) => {
      await page.getByTestId('drag-toggle').scrollIntoViewIfNeeded();
      await page.getByTestId('drag-toggle').click();
    },
  },
  {
    name: 'gripper home',
    testId: 'confirm-gripper-home',
    open: async (page) => {
      await page.getByTestId('gripper-home').scrollIntoViewIfNeeded();
      await page.getByTestId('gripper-home').click();
    },
  },
];

test('E52 Stop is on top of, visible and clickable through every Phase 4 dialog, and closes it (R4C-N5)', async ({
  page,
  server,
}, testInfo) => {
  test.setTimeout(slow(180_000));
  const seen = watch(page);
  await placeArm(server, POSE_A);
  await openLive(page, server);
  await page.getByTestId('panel-gripper').scrollIntoViewIfNeeded();
  await expect(page.getByTestId('gripper-connect')).toBeEnabled();
  await page.getByTestId('gripper-connect').click();
  await expect(page.getByTestId('gripper-comms')).toHaveAttribute('data-comms', 'ok', { timeout: slow(15_000) });
  await enableArm(page);
  await savePoint(page, 'A');
  const pointsBefore = (await server.api('GET', '/robots/cr3/points')).body as unknown[];
  await server.clearReceived();

  for (const { name, testId, open } of OPENERS) {
    await open(page);
    await expect(page.getByTestId(testId), `${name} dialog opens`).toBeVisible();
    expect(await stopButtonOnTop(page), `Stop is on top of the ${name} dialog`).toBe(true);
    await expect(page.getByTestId('stop-button')).toBeVisible();
    await expect(page.getByTestId('stop-button')).toBeEnabled();
    if (name === 'drag on') await shot(page, testInfo, 'dialog-drag-on');
    // A real click: Playwright refuses it when anything covers the button.
    await page.getByTestId('stop-button').click({ timeout: slow(5_000) });
    await expect(stateOf(page), `Stop latches under the ${name} dialog`).toHaveAttribute('data-state', 'stop_latched', {
      timeout: slow(10_000),
    });
    await expect(page.getByTestId('confirm-dialog'), `the ${name} dialog closes`).toHaveCount(0, {
      timeout: slow(5_000),
    });
    await page.getByTestId('clear-stop').click();
    await expect(stateOf(page)).toHaveAttribute('data-state', 'enabled_idle', { timeout: slow(10_000) });
  }

  // Closing a dialog by Stop sent nothing of what the dialog was for.
  const sent = await names(server);
  expect(sent.filter((n) => n === 'startdrag')).toEqual([]);
  expect(sent.filter((n) => /^(setholdregs)/.test(n)), 'the gripper was written to').toEqual([]);
  expect((await server.api('GET', '/robots/cr3/points')).body).toEqual(pointsBefore);
  expect(seen.writes().filter((w) => /points|drag\/start|end-effector\/home/.test(w)).map((w) => w.split('/api/v1')[1]), 'only the first save').toEqual(['/robots/cr3/points']);
  expect(seen.consoleErrors).toEqual([]);
});

test('E52b a dialog open when the state stops allowing its action closes without sending (gripper home, drag on)', async ({
  page,
  server,
}) => {
  test.setTimeout(slow(90_000));
  await placeArm(server, POSE_A);
  await openLive(page, server);
  await page.getByTestId('panel-gripper').scrollIntoViewIfNeeded();
  await page.getByTestId('gripper-connect').click();
  await expect(page.getByTestId('gripper-comms')).toHaveAttribute('data-comms', 'ok', { timeout: slow(15_000) });
  await enableArm(page);
  await page.getByTestId('drag-toggle').scrollIntoViewIfNeeded();
  await page.getByTestId('drag-toggle').click();
  await expect(page.getByTestId('confirm-drag')).toBeVisible();
  // The simulated E-stop (not the page's Stop) takes the state away from enabled_idle.
  await server.sim('press_estop');
  await server.clearReceived();
  await expect(page.getByTestId('confirm-dialog')).toHaveCount(0, { timeout: slow(15_000) });
  expect(await names(server)).not.toContain('startdrag');
});

test('D8 Stop pressed in drag mode while the robot ignores StopDrag(): the page says drag mode is on, then off once it ended (ruling 131(b))', async ({
  page,
  server,
}, testInfo) => {
  test.setTimeout(slow(90_000));
  await placeArm(server, POSE_A);
  await openLive(page, server);
  await enableArm(page);
  await page.getByTestId('drag-toggle').scrollIntoViewIfNeeded();
  await page.getByTestId('drag-toggle').click();
  await dialogButton(page, 'Turn on drag mode').click();
  await expect(stateOf(page)).toHaveAttribute('data-state', 'drag', { timeout: slow(10_000) });
  await expect(page.getByTestId('drag-state')).toContainText('Drag mode is on.');
  await server.fault('stop_drag_ignored', true);
  await page.getByTestId('stop-button').click();
  await expect(stateOf(page)).toHaveAttribute('data-state', 'stop_latched', { timeout: slow(10_000) });
  // The fake ignores StopDrag(): its feedback still shows drag mode.
  expect((await server.snapshot()).dragging).toBe(true);
  await expect(page.getByTestId('drag-state')).toHaveText(/^Drag mode is on\./);
  await expect(page.getByTestId('drag-toggle')).toHaveAttribute('data-on', 'false');
  await page.waitForTimeout(1_500); // it must stay so while the robot still shows drag mode
  expect((await server.snapshot()).dragging).toBe(true);
  await expect(page.getByTestId('drag-state')).toHaveText(/^Drag mode is on\./);
  await shot(page, testInfo, 'drag-under-stop-ignored');
  // Drag mode ends at the robot (the hand-held enable is released): the page now says off.
  await server.sim('set_dragging', { dragging: false });
  await expect(page.getByTestId('drag-state')).toHaveText(/^Drag mode is off\./, { timeout: slow(10_000) });
});
