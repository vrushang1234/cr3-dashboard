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

const OPENERS: { name: string; confirm: string; testId: string; open: (page: Page) => Promise<void> }[] = [
  {
    name: 'save',
    confirm: 'Save point',
    testId: 'confirm-point-save',
    open: async (page) => {
      await page.getByTestId('point-name').fill('Another');
      await page.getByTestId('point-save').click();
    },
  },
  {
    name: 'rename',
    confirm: 'Rename',
    testId: 'confirm-point-rename',
    open: async (page) => {
      await pointRow(page, 'A').getByTestId('point-rename').click();
    },
  },
  {
    name: 're-teach',
    confirm: 'Re-teach',
    testId: 'confirm-point-reteach',
    open: async (page) => {
      await pointRow(page, 'A').getByTestId('point-reteach').click();
    },
  },
  {
    name: 'delete',
    confirm: 'Delete point',
    testId: 'confirm-point-delete',
    open: async (page) => {
      await pointRow(page, 'A').getByTestId('point-delete').click();
    },
  },
  {
    name: 'drag on',
    confirm: 'Turn on drag mode',
    testId: 'confirm-drag',
    open: async (page) => {
      await page.getByTestId('drag-toggle').scrollIntoViewIfNeeded();
      await page.getByTestId('drag-toggle').click();
    },
  },
  {
    name: 'gripper home',
    confirm: 'Home the gripper',
    testId: 'confirm-gripper-home',
    open: async (page) => {
      await page.getByTestId('gripper-home').scrollIntoViewIfNeeded();
      await page.getByTestId('gripper-home').click();
    },
  },
];

/** The panel's own words for a latched Stop (ruling 136(d): the Stop-set hint, in the dialog). */
const STOP_SET = 'Stop is set. Clear Stop before moving the arm.';

/** The four dialogs of the Points panel: a latched Stop does not disable them (ruling 152(b)). */
const POINTS_DIALOGS = ['save', 'rename', 're-teach', 'delete'];

test('E52 Stop is above every Phase 4 dialog; the dialog STAYS, only Cancel closes it; the drag and gripper-home confirms are disabled with the Stop-set words, the four Points dialogs are not (R4C-N5, rulings 136(d), 152(b))', async ({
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

  for (const { name, confirm, testId, open } of OPENERS) {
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
    // The dialog stays, with its backdrop, the reason in words and a confirm button that is off.
    const dialog = page.getByTestId('confirm-dialog');
    await expect(dialog, `the ${name} dialog stays`).toBeVisible();
    await expect(page.getByTestId(testId), `the ${name} dialog keeps its content`).toBeVisible();
    await expect(page.locator('.confirm-dialog__backdrop'), `the ${name} dialog keeps its backdrop`).toHaveCount(1);
    if (POINTS_DIALOGS.includes(name)) {
      // Ruling 152(b): a latched Stop does NOT disable the four Points dialogs (they send nothing to
      // the robot; the server's answer decides). Only lost control does (E52c).
      await expect(dialog.getByTestId('confirm-unavailable'), `the ${name} dialog has no reason`).toHaveCount(0);
      await expect(dialogButton(page, confirm), `the ${name} confirm stays enabled under a latch`).toBeEnabled();
    } else {
      await expect(dialog.getByTestId('confirm-unavailable'), `the ${name} dialog says why`).toHaveText(STOP_SET);
      await expect(dialog.getByTestId('confirm-unavailable')).toHaveAttribute('role', 'alert');
      await expect(dialogButton(page, confirm), `the ${name} confirm is disabled`).toBeDisabled();
      // A real click on the disabled confirm: Playwright's `force` skips its own enabled check, the
      // mouse still goes down and up on the button, and the browser delivers nothing to it.
      await dialogButton(page, confirm).click({ force: true, timeout: slow(5_000) });
      await expect(dialog, `a click on the disabled ${name} confirm changes nothing`).toBeVisible();
    }
    await expect(dialogButton(page, 'Cancel')).toBeEnabled();
    expect(await stopButtonOnTop(page), `Stop is still on top of the ${name} dialog`).toBe(true);
    // The dialog does not close by itself: it is still there after a moment of the page's life.
    await expect(stateOf(page)).toHaveAttribute('data-state', 'stop_latched');
    await expect(dialog).toBeVisible();
    await dialogButton(page, 'Cancel').click();
    await expect(dialog, `Cancel closes the ${name} dialog`).toHaveCount(0, { timeout: slow(5_000) });
    // Nothing the dialog was for has been sent, as of now.
    expect(await names(server), `${name}: nothing was sent to the robot`).not.toContain('startdrag');
    await page.getByTestId('clear-stop').click();
    await expect(stateOf(page)).toHaveAttribute('data-state', 'enabled_idle', { timeout: slow(10_000) });
  }

  // Stop, the disabled click and Cancel sent nothing of what the dialog was for.
  const sent = await names(server);
  expect(sent.filter((n) => n === 'startdrag')).toEqual([]);
  expect(sent.filter((n) => /^(setholdregs)/.test(n)), 'the gripper was written to').toEqual([]);
  expect((await server.api('GET', '/robots/cr3/points')).body).toEqual(pointsBefore);
  expect(seen.writes().filter((w) => /points|drag\/start|end-effector\/home/.test(w)).map((w) => w.split('/api/v1')[1]), 'only the first save').toEqual(['/robots/cr3/points']);
  expect(seen.consoleErrors).toEqual([]);
});

for (const dialogName of ['drag on', 'gripper home'] as const) {
  test(`E52b a ${dialogName} dialog open when the state stops allowing its action stays, disabled, with the state's words (ruling 136(d))`, async ({
    page,
    server,
  }) => {
    test.setTimeout(slow(90_000));
    const { confirm, testId, open } = OPENERS.find((o) => o.name === dialogName) as (typeof OPENERS)[number];
    await placeArm(server, POSE_A);
    await openLive(page, server);
    await page.getByTestId('panel-gripper').scrollIntoViewIfNeeded();
    await page.getByTestId('gripper-connect').click();
    await expect(page.getByTestId('gripper-comms')).toHaveAttribute('data-comms', 'ok', { timeout: slow(15_000) });
    await enableArm(page);
    await open(page);
    await expect(page.getByTestId(testId)).toBeVisible();
    // The simulated E-stop (not the page's Stop) takes the state away from enabled_idle.
    await server.sim('press_estop');
    await server.clearReceived();
    await expect(stateOf(page)).not.toHaveAttribute('data-state', 'enabled_idle', { timeout: slow(15_000) });
    const dialog = page.getByTestId('confirm-dialog');
    // The panel's own hint for the state: the drag toggle's refusal is the session one (the simulated
    // E-stop is not a Stop of this dashboard), the gripper's names the state.
    await expect(dialog.getByTestId('confirm-unavailable')).toHaveText(
      dialogName === 'drag on'
        ? 'The arm was not enabled by this dashboard session. Enable it here first.'
        : 'The robot is error. The gripper cannot be used in this state of the robot.',
      { timeout: slow(10_000) },
    );
    await expect(dialog).toBeVisible();
    await expect(page.getByTestId(testId)).toBeVisible();
    await expect(dialogButton(page, confirm)).toBeDisabled();
    await dialogButton(page, confirm).click({ force: true, timeout: slow(5_000) });
    await expect(dialog).toBeVisible();
    await dialogButton(page, 'Cancel').click();
    await expect(dialog).toHaveCount(0, { timeout: slow(5_000) });
    expect(await names(server)).not.toContain('startdrag');
    expect((await names(server)).filter((n) => n === 'setholdregs')).toEqual([]);
  });
}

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
  // Ruling 136(e): an alert replaces the hint, the toggle says drag mode is on and does not offer it.
  await expect(page.getByTestId('drag-other-state')).toHaveText(
    'Drag mode is on while the robot is stop latched: keep a hand on the arm. If it does not turn off, use the physical E-stop.',
  );
  await expect(page.getByTestId('drag-other-state')).toHaveAttribute('role', 'alert');
  await expect(page.getByTestId('drag-toggle')).toHaveText('Drag mode is on');
  await expect(page.getByTestId('drag-toggle')).toBeDisabled();
  await expect(page.getByTestId('drag-toggle')).toHaveAttribute('aria-pressed', 'true');
  await expect(page.getByTestId('drag-hint')).toHaveCount(0);
  await page.waitForTimeout(1_500); // it must stay so while the robot still shows drag mode
  expect((await server.snapshot()).dragging).toBe(true);
  await expect(page.getByTestId('drag-state')).toHaveText(/^Drag mode is on\./);
  await shot(page, testInfo, 'drag-under-stop-ignored');
  // Drag mode ends at the robot (the hand-held enable is released): the page now says off.
  await server.sim('set_dragging', { dragging: false });
  await expect(page.getByTestId('drag-state')).toHaveText(/^Drag mode is off\./, { timeout: slow(10_000) });
  await expect(page.getByTestId('drag-other-state')).toHaveCount(0);
  await expect(page.getByTestId('drag-toggle')).toHaveText('Turn drag mode on');
});
