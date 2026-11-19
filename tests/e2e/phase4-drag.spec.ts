import { expect, openLive, test, watch } from './fixtures.ts';
import { enableArm, stateOf } from './helpers2.ts';
import { JOG_BUTTONS, atRest, changed, joints, motionSent } from './motion-helpers.ts';
import {
  POSE_A,
  dialogButton,
  names,
  openPoints,
  placeArm,
  pointRow,
  savePoint,
  shot,
} from './phase4-helpers.ts';
import { bound, slow } from './slow.ts';
import type { Page } from '@playwright/test';

test.use({ serverConfig: 'config-motion.yaml' });

async function dragOn(page: Page): Promise<string> {
  await page.getByTestId('drag-toggle').scrollIntoViewIfNeeded();
  await expect(page.getByTestId('drag-toggle')).toBeEnabled();
  await page.getByTestId('drag-toggle').click();
  const text = page.getByTestId('confirm-drag');
  await expect(text).toBeVisible();
  const words = (await text.textContent()) ?? '';
  await dialogButton(page, 'Turn on drag mode').click();
  await expect(stateOf(page)).toHaveAttribute('data-state', 'drag', { timeout: slow(10_000) });
  return words;
}

async function ready(page: Page, server: Parameters<typeof placeArm>[0]): Promise<void> {
  await placeArm(server, POSE_A);
  await openPoints(page, server);
  await enableArm(page);
}

test('D1 drag mode on: confirmation, page state, disabled controls, the hand moves the arm, save, off, jog from the new place (E45)', async ({
  page,
  server,
}, testInfo) => {
  test.setTimeout(slow(90_000));
  const seen = watch(page);
  await ready(page, server);
  await savePoint(page, 'before');
  await server.clearReceived();
  await page.getByTestId('drag-toggle').scrollIntoViewIfNeeded();
  await expect(page.getByTestId('drag-toggle')).toHaveAttribute('data-on', 'false');
  // Opening the dialog sends nothing to the robot.
  await page.getByTestId('drag-toggle').click();
  const dialog = page.getByTestId('confirm-drag');
  await expect(dialog).toBeVisible();
  console.log('DRAG TEXT:', await dialog.textContent());
  await expect(dialog).toContainText(/drag/i);
  expect(await names(server)).not.toContain('startdrag');
  await shot(page, testInfo, 'drag-confirm-dialog');
  await dialogButton(page, 'Turn on drag mode').click();
  await expect(stateOf(page)).toHaveAttribute('data-state', 'drag', { timeout: slow(10_000) });
  await expect(page.getByTestId('drag-toggle')).toHaveAttribute('data-on', 'true');
  await expect(page.getByTestId('drag-note')).toHaveText(
    'Drag mode is on: the arm moves freely under your hand. Stop turns it off.',
  );
  expect((await server.snapshot()).dragging).toBe(true);
  expect((await names(server)).filter((n) => n === 'startdrag')).toHaveLength(1);

  // Jog and go-to are disabled, with a reason; saving a point still works.
  for (const id of JOG_BUTTONS) await expect(page.getByTestId(id), id).toBeDisabled();
  await expect(page.getByTestId('jog-hint')).toBeVisible();
  console.log('JOG HINT:', await page.getByTestId('jog-hint').textContent());
  await expect(page.getByTestId('goto-run')).toBeDisabled();
  await expect(pointRow(page, 'before').getByTestId('point-plan-joint')).toBeDisabled();
  await expect(pointRow(page, 'before').getByTestId('point-plan-linear')).toBeDisabled();
  await shot(page, testInfo, 'drag-on');

  // The simulated hand moves the arm slowly; then save the point where it is.
  const start = await joints(server);
  await page.getByTestId('sim-hand-move').getByRole('switch').click();
  await expect
    .poll(async () => changed(start, await joints(server), 1).length, { timeout: slow(15_000) })
    .toBeGreaterThan(0);
  await page.getByTestId('sim-hand-move').getByRole('switch').click();
  await atRest(server);
  await expect(stateOf(page)).toHaveAttribute('data-state', 'drag');
  const moved = await joints(server);
  await page.getByTestId('point-name').fill('dragged');
  await expect(page.getByTestId('point-save')).toBeEnabled();
  await savePoint(page, 'dragged');
  const stored = (await pointRow(page, 'dragged').getByTestId('point-item-joints').textContent()) ?? '';
  expect(Number(/: (-?[\d.]+),/.exec(stored)?.[1]), 'the stored J1 is where the hand left the arm').toBeCloseTo(moved[0] as number, 0);
  expect(Number(/: (-?[\d.]+),/.exec(stored)?.[1])).toBeGreaterThan((start[0] as number) + 0.5);
  await expect(pointRow(page, 'dragged').getByTestId('point-here')).toBeVisible();

  // Off: one StopDrag, jog works again from the new position.
  await page.getByTestId('drag-toggle').click();
  await expect(stateOf(page)).toHaveAttribute('data-state', 'enabled_idle', { timeout: slow(10_000) });
  await expect(page.getByTestId('drag-toggle')).toHaveAttribute('data-on', 'false');
  expect((await names(server)).filter((n) => n === 'stopdrag')).toHaveLength(1);
  await page.getByTestId('panel-jog').scrollIntoViewIfNeeded();
  await expect(page.getByTestId('jog-j1-plus')).toBeEnabled();
  const before = await joints(server);
  const box = (await page.getByTestId('jog-j1-plus').boundingBox())!;
  await page.mouse.move(box.x + box.width / 2, box.y + box.height / 2);
  await page.mouse.down();
  await expect
    .poll(async () => ((await joints(server))[0] as number) - (before[0] as number), { timeout: slow(5_000) })
    .toBeGreaterThan(0.3);
  await page.mouse.up();
  await atRest(server);
  expect(motionSent(seen).filter((f) => f.type === 'motion_start')).toHaveLength(1);
  expect(seen.consoleErrors).toEqual([]);
});

test('D2 a second tab: Take Over is refused in drag mode with the ruled words, Stop from it ends drag mode (E55, E47)', async ({
  page,
  server,
  context,
}) => {
  await ready(page, server);
  await dragOn(page);
  const second = await context.newPage();
  await openLive(second, server);
  await expect(second.getByTestId('lock-take-over')).toBeEnabled();
  await server.clearReceived();
  await second.getByTestId('lock-take-over').click();
  await expect(second.getByTestId('lock-message')).toHaveText(
    'drag mode is on: end it in the tab that has control, or press Stop',
    { ignoreCase: true },
  );
  await expect(second.getByTestId('topbar-control')).toHaveAttribute('data-you-hold', 'false');
  await expect(page.getByTestId('topbar-control')).toHaveAttribute('data-you-hold', 'true');
  await expect(stateOf(second)).toHaveAttribute('data-state', 'drag');
  // Nothing is sent on the refusal; the server's own read-only polls do not count.
  const READ_ONLY = new Set(['robotmode', 'geterrorid']);
  expect((await names(server)).filter((n) => !READ_ONLY.has(n))).toEqual([]);
  // The second tab sees drag mode and cannot toggle it.
  await expect(second.getByTestId('drag-toggle')).toHaveAttribute('data-on', 'true');
  await expect(second.getByTestId('drag-toggle')).toBeDisabled();

  await second.getByTestId('stop-button').click();
  await expect(stateOf(second)).toHaveAttribute('data-state', 'stop_latched', { timeout: slow(10_000) });
  await expect(stateOf(page)).toHaveAttribute('data-state', 'stop_latched');
  await expect(page.getByTestId('drag-toggle')).toHaveAttribute('data-on', 'false');
  expect((await server.snapshot()).dragging).toBe(false);
  await page.getByTestId('clear-stop').click();
  await expect(stateOf(page)).toHaveAttribute('data-state', 'enabled_idle', { timeout: slow(10_000) });
});

test('D3 the holding tab closes in drag mode: the other tab sees drag mode end, with the notice (E46)', async ({
  page,
  server,
  context,
}) => {
  await ready(page, server);
  await dragOn(page);
  const second = await context.newPage();
  await openLive(second, server);
  await expect(stateOf(second)).toHaveAttribute('data-state', 'drag');
  await page.close();
  await expect(second.getByTestId('drag-toggle')).toHaveAttribute('data-on', 'false', { timeout: slow(8_000) });
  await expect(second.getByText('Drag mode was turned off because no browser tab holds control.')).toBeVisible({
    timeout: bound(slow(2_000)),
  });
  expect((await server.snapshot()).dragging).toBe(false);
  await second.getByTestId('lock-request').click();
  await expect(second.getByTestId('topbar-control')).toHaveAttribute('data-you-hold', 'true');
});

test('D4 releasing control in drag mode ends it with the notice', async ({
  page,
  server,
}) => {
  test.setTimeout(slow(90_000));
  await ready(page, server);
  await dragOn(page);
  await page.getByTestId('lock-release').click();
  await expect(page.getByText('Drag mode was turned off because no browser tab holds control.')).toBeVisible({
    timeout: slow(8_000),
  });
  expect((await server.snapshot()).dragging).toBe(false);
  await page.getByTestId('lock-request').click();
  await expect(page.getByTestId('topbar-control')).toHaveAttribute('data-you-hold', 'true');
});

test('D5 drag mode started elsewhere: the page says so and offers Stop', async ({ page, server }) => {
  await ready(page, server);
  await server.sim('set_dragging', { dragging: true });
  await expect(page.getByTestId('drag-foreign')).toBeVisible({ timeout: slow(10_000) });
  await expect(page.getByTestId('drag-foreign')).toHaveText(
    'The arm is in drag mode that this dashboard session did not start. Press Stop to turn drag mode off.',
  );
  await expect(page.getByTestId('drag-toggle')).toBeDisabled();
});

test('D6 the keyboard and an untrusted click cannot toggle drag mode or confirm it', async ({ page, server }) => {
  await ready(page, server);
  const toggle = page.getByTestId('drag-toggle');
  await toggle.scrollIntoViewIfNeeded();
  await toggle.focus();
  await page.keyboard.press('Enter');
  await page.keyboard.press('Space');
  await toggle.evaluate((el) => {
    (el as HTMLElement).click();
  });
  await expect(page.getByTestId('confirm-drag')).toHaveCount(0);
  expect((await server.snapshot()).dragging).toBe(false);
  // With the dialog open, keys on the confirm button do not confirm.
  await toggle.click();
  await expect(page.getByTestId('confirm-drag')).toBeVisible();
  const confirm = page.getByTestId('confirm-dialog').getByRole('button', { name: 'Turn on drag mode' });
  await confirm.focus();
  await page.keyboard.press('Enter');
  await page.keyboard.press('Space');
  await confirm.evaluate((el) => {
    (el as HTMLElement).click();
  });
  await page.waitForTimeout(500);
  expect((await server.snapshot()).dragging).toBe(false);
  expect((await server.received()).filter((c) => c.name === 'startdrag')).toEqual([]);
});

test('D7 moving the arm by hand faster than allowed ends drag mode with Stop and its words', async ({ page, server }) => {
  test.setTimeout(slow(60_000));
  await ready(page, server);
  await dragOn(page);
  await page.getByTestId('sim-hand-fast').getByRole('switch').click();
  await expect(stateOf(page)).toHaveAttribute('data-state', 'stop_latched', { timeout: slow(15_000) });
  await expect(page.getByTestId('stop-status')).toHaveAttribute('data-cause', 'drag_speed');
  await expect(page.getByText(/moved by hand faster than/).first()).toBeVisible();
  await expect(page.getByTestId('drag-toggle')).toHaveAttribute('data-on', 'false');
});
