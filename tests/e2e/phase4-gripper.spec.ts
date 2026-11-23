import { expect, openLive, test, watch, type SimServer } from './fixtures.ts';
import { enableArm, stateOf } from './helpers2.ts';
import { stopCalledSafety } from './helpers.ts';
import { dialogButton, shot } from './phase4-helpers.ts';
import { pressStill } from './motion-helpers.ts';
import { slow } from './slow.ts';
import type { Page } from '@playwright/test';

test.use({ serverConfig: 'config-motion.yaml' });

const NOT_CONNECTED =
  'The gripper is not connected. Nothing is sent to it until Connect gripper is pressed.';
const CONTROLS = ['gripper-home', 'gripper-open', 'gripper-close', 'gripper-force-apply'];
const MODBUS = /^(modbus|getholdregs|setholdregs)/;

/** Commands that reached the gripper through the robot's Modbus bridge. */
async function modbus(server: SimServer): Promise<string[]> {
  return (await server.received()).filter((c) => MODBUS.test(c.name)).map((c) => c.text);
}

async function writes(server: SimServer): Promise<string[]> {
  return (await modbus(server)).filter((t) => /^SetHoldRegs/i.test(t));
}

async function connect(page: Page): Promise<void> {
  await page.getByTestId('panel-gripper').scrollIntoViewIfNeeded();
  await expect(page.getByTestId('gripper-connect')).toBeEnabled();
  await page.getByTestId('gripper-connect').click();
  await expect(page.getByTestId('gripper-comms')).toHaveAttribute('data-comms', 'ok', {
    timeout: slow(15_000),
  });
  await expect(page.getByTestId('gripper-connect')).toHaveCount(0);
}

async function home(page: Page): Promise<void> {
  await expect(page.getByTestId('gripper-home')).toBeEnabled();
  await page.getByTestId('gripper-home').click();
  await expect(page.getByTestId('confirm-gripper-home')).toBeVisible();
  await dialogButton(page, 'Home the gripper').click();
  await expect(page.getByTestId('gripper-homed')).toHaveAttribute('data-value', 'true', {
    timeout: slow(30_000),
  });
}

async function setup(page: Page, server: SimServer): Promise<void> {
  await openLive(page, server);
  await expect(page.getByTestId('gripper-comms')).toBeVisible();
}

test('K1 before Connect nothing is sent; Connect sends; a dropped dashboard link needs Connect again (E54)', async ({
  page,
  server,
}, testInfo) => {
  test.setTimeout(slow(90_000));
  const seen = watch(page);
  await server.clearReceived();
  await setup(page, server);
  await expect(page.getByTestId('gripper-connect-note')).toHaveText(NOT_CONNECTED);
  await expect(page.getByTestId('gripper-comms')).toHaveAttribute('data-comms', 'not_connected');
  await expect(page.getByTestId('gripper-connect')).toBeEnabled();
  for (const id of CONTROLS) await expect(page.getByTestId(id), id).toBeDisabled();
  await expect(page.getByTestId('gripper-slider')).toBeDisabled();
  await expect(page.getByTestId('gripper-force')).toBeDisabled();
  await expect(page.getByTestId('gripper-force')).toHaveValue('');
  for (const id of ['gripper-homed', 'gripper-grasp', 'gripper-opening', 'gripper-target', 'gripper-force-now']) {
    await expect(page.getByTestId(id), id).toHaveText('-');
  }
  await expect(page.getByTestId('gripper-stop-note')).toHaveText(
    'Stop does not open or stop the gripper. Jaws that are moving finish their stroke.',
  );
  await shot(page, testInfo, 'gripper-not-connected');
  await page.waitForTimeout(2_500);
  expect(await modbus(server), 'a Modbus command before Connect').toEqual([]);
  expect(seen.writes().filter((w) => /end-effector/.test(w))).toEqual([]);

  await connect(page);
  expect((await modbus(server)).filter((t) => /^ModbusCreate/i.test(t))).toHaveLength(1);
  await expect(page.getByTestId('gripper-homed')).toHaveAttribute('data-value', 'false');
  await expect(page.getByTestId('gripper-hint')).toContainText('has not been homed');
  await expect(page.getByTestId('gripper-open')).toBeDisabled();
  await expect(page.getByTestId('gripper-close')).toBeDisabled();
  await expect(page.getByTestId('gripper-home')).toBeEnabled();
  expect(seen.writes().filter((w) => /end-effector\/connect/.test(w))).toHaveLength(1);
  await shot(page, testInfo, 'gripper-connected-not-homed');

  // The dashboard connection drops: the note says so, and nothing is sent until the button is pressed.
  await page.getByTestId('sim-drop-dashboard').click();
  await expect(page.getByTestId('gripper-comms')).toHaveAttribute('data-comms', 'not_connected', {
    timeout: slow(15_000),
  });
  await expect(page.getByTestId('gripper-connect-note')).toContainText(/interrupted/);
  await expect(page.getByTestId('gripper-connect')).toBeVisible();
  await server.clearReceived();
  await page.waitForTimeout(2_500);
  expect(await modbus(server), 'Modbus traffic after the link was lost, before Connect').toEqual([]);
  expect(seen.writes().filter((w) => /end-effector\/connect/.test(w))).toHaveLength(1);
  await expect(page.getByTestId('gripper-connect')).toBeEnabled({ timeout: slow(15_000) });
  await connect(page);
  expect(seen.consoleErrors).toEqual([]);
});

test('K2 Home with its confirmation, Open, Close, the slider, the force; an object gives holding, its removal gives dropped (E48)', async ({
  page,
  server,
}, testInfo) => {
  test.setTimeout(slow(120_000));
  const seen = watch(page);
  await setup(page, server);
  await connect(page);
  await server.clearReceived();
  await page.getByTestId('gripper-home').click();
  await expect(page.getByTestId('confirm-gripper-home')).toContainText(/open fully|release/i);
  expect(await writes(server), 'a write before the confirmation').toEqual([]);
  await page.getByTestId('confirm-dialog').getByRole('button', { name: /cancel/i }).click();
  expect(await writes(server)).toEqual([]);
  await home(page);
  expect((await writes(server)).length).toBeGreaterThan(0);
  await expect(page.getByTestId('gripper-home-result')).toHaveCount(0);

  const opening = async (): Promise<number> =>
    Number(await page.getByTestId('gripper-opening').getAttribute('data-value'));
  await page.getByTestId('gripper-open').click();
  await expect.poll(opening, { timeout: slow(15_000) }).toBeGreaterThan(950);
  await page.getByTestId('gripper-close').click();
  await expect.poll(opening, { timeout: slow(15_000) }).toBeLessThan(50);

  // The slider: a drag sends few commands and ends at the released value.
  await server.clearReceived();
  const slider = page.getByTestId('gripper-slider');
  const box = (await slider.boundingBox())!;
  const y = box.y + box.height / 2;
  const at = (f: number): number => box.x + 8 + (box.width - 16) * f;
  const movesBefore = seen.writes().filter((w) => /end-effector\/move/.test(w)).length;
  // The wait for a still box is before t0: the held time is measured from the press.
  await pressStill(page, slider, 'the gripper slider', (b) => ({ x: b.x + 8 + (b.width - 16) * 0.05, y: b.y + b.height / 2 }));
  const t0 = performance.now();
  for (let i = 0; i <= 20; i += 1) {
    await page.mouse.move(at(0.05 + (0.6 * i) / 20), y);
    await page.waitForTimeout(40);
  }
  const heldS = (performance.now() - t0) / 1000;
  const heldMoves = seen.writes().filter((w) => /end-effector\/move/.test(w)).length - movesBefore;
  const heldWrites = (await writes(server)).length;
  console.log('SLIDER drag', heldS.toFixed(2), 's', heldMoves, 'move requests', heldWrites, 'writes');
  // The operator's value is read while the slider is still held: after the release the page may
  // show the gripper's reported target, which trails the coalesced writes for a moment.
  const released = Number(await page.getByTestId('gripper-slider-value').textContent());
  await page.mouse.up();
  await expect.poll(async () => Number(await page.getByTestId('gripper-target').getAttribute('data-value')), { timeout: slow(10_000) }).toBeGreaterThan(500);
  const moveRequests = seen.writes().filter((w) => /end-effector\/move/.test(w)).length;
  // Section 11: while dragged at most four moves a second, and the final value once on release.
  expect(heldMoves, 'move requests during the drag').toBeLessThanOrEqual(Math.ceil(heldS * 4) + 1);
  expect(moveRequests - movesBefore - heldMoves, 'the release sends at most the final value').toBeLessThanOrEqual(1);
  expect(heldWrites, 'register writes during the drag').toBeLessThanOrEqual(Math.ceil(heldS * 4) + 1);
  // The gripper ends at the released value (two-sided: an intermediate target is not the end).
  await expect
    .poll(async () => Math.abs((await opening()) - released), { timeout: slow(15_000) })
    .toBeLessThanOrEqual(25);
  await page.waitForTimeout(500);
  expect(Math.abs((await opening()) - released)).toBeLessThanOrEqual(25);

  // Force: shows the value read; Apply sends it once.
  await expect(page.getByTestId('gripper-force')).toHaveValue('50');
  await page.getByTestId('gripper-force').fill('150');
  await expect(page.getByTestId('gripper-force-apply')).toBeDisabled();
  await page.getByTestId('gripper-force').fill('35');
  await server.clearReceived();
  await page.getByTestId('gripper-force-apply').click();
  await expect(page.getByTestId('gripper-force-now')).toHaveAttribute('data-value', '35', { timeout: slow(10_000) });
  expect((await writes(server)).filter((t) => /,\{35\}/.test(t))).toHaveLength(1);

  // An object: closing on it shows holding; removing it shows dropped.
  await server.sim('set_gripper_object', { width_permille: 400 });
  await page.getByTestId('gripper-open').click();
  await expect.poll(opening, { timeout: slow(15_000) }).toBeGreaterThan(950);
  await page.getByTestId('gripper-close').click();
  await expect(page.getByTestId('gripper-grasp')).toHaveAttribute('data-value', 'holding', { timeout: slow(15_000) });
  await expect(page.getByTestId('gripper-grasp')).toHaveText('holding an object');
  await shot(page, testInfo, 'gripper-holding');
  await server.sim('set_gripper_object', { width_permille: null });
  await expect(page.getByTestId('gripper-grasp')).toHaveAttribute('data-value', 'dropped', { timeout: slow(15_000) });
  await expect(page.getByTestId('gripper-grasp')).toHaveText('the object was lost');
  await shot(page, testInfo, 'gripper-dropped');
  expect(await stopCalledSafety(page)).toEqual([]);
  expect(seen.consoleErrors).toEqual([]);
});

test('K3 Stop while connected and holding: the gripper is not touched; its controls wait for Clear Stop (E49)', async ({
  page,
  server,
}, testInfo) => {
  test.setTimeout(slow(120_000));
  await setup(page, server);
  await connect(page);
  await home(page);
  await server.sim('set_gripper_object', { width_permille: 400 });
  await page.getByTestId('gripper-close').click();
  await expect(page.getByTestId('gripper-grasp')).toHaveAttribute('data-value', 'holding', { timeout: slow(15_000) });
  await enableArm(page);
  const before = (await writes(server)).length;
  await page.getByTestId('stop-button').click();
  await expect(stateOf(page)).toHaveAttribute('data-state', 'stop_latched', { timeout: slow(10_000) });
  await expect(page.getByTestId('gripper-stop-note')).toBeVisible();
  await expect(page.getByTestId('gripper-grasp')).toHaveAttribute('data-value', 'holding');
  for (const id of CONTROLS) await expect(page.getByTestId(id), id).toBeDisabled();
  await expect(page.getByTestId('gripper-slider')).toBeDisabled();
  await expect(page.getByTestId('gripper-hint')).toBeVisible();
  await page.waitForTimeout(1_000);
  expect((await writes(server)).length, 'the gripper was written to by Stop').toBe(before);
  await shot(page, testInfo, 'gripper-stop-latched');
  await page.getByTestId('clear-stop').click();
  await expect(stateOf(page)).toHaveAttribute('data-state', 'enabled_idle', { timeout: slow(10_000) });
  await expect(page.getByTestId('gripper-open')).toBeEnabled();
  expect((await writes(server)).length).toBe(before);
});

test('K4 a silent gripper: the cable words, nothing sent by itself, Connect brings it back (E50)', async ({
  page,
  server,
}, testInfo) => {
  test.setTimeout(slow(90_000));
  await setup(page, server);
  await connect(page);
  await home(page);
  await page.getByTestId('sim-gripper-silent').getByRole('switch').click();
  await expect(page.getByTestId('gripper-comms')).toHaveAttribute('data-comms', 'failed', { timeout: slow(20_000) });
  const reason = await page.getByTestId('gripper-comms').getAttribute('data-reason');
  console.log('SILENT reason', reason);
  await expect(page.getByTestId('gripper-connect-note')).toContainText(/cable/);
  await expect(page.getByTestId('gripper-connect')).toBeVisible();
  for (const id of CONTROLS) await expect(page.getByTestId(id), id).toBeDisabled();
  await shot(page, testInfo, 'gripper-failed');
  // Connect is not pressed by itself.
  await server.clearReceived();
  await page.waitForTimeout(3_000);
  expect(await modbus(server), 'Modbus traffic after the failure').toEqual([]);
  await page.getByTestId('sim-gripper-silent').getByRole('switch').click();
  await page.getByTestId('gripper-connect').click();
  await expect(page.getByTestId('gripper-comms')).toHaveAttribute('data-comms', 'ok', { timeout: slow(20_000) });
});

test('K5 a failed home shows its words and leaves homed false', async ({ page, server }, testInfo) => {
  test.setTimeout(slow(90_000));
  await setup(page, server);
  await connect(page);
  await server.fault('gripper_home_stops_at', 500);
  await page.getByTestId('gripper-home').click();
  await dialogButton(page, 'Home the gripper').click();
  const result = page.getByTestId('gripper-home-result');
  await expect(result).toBeVisible({ timeout: slow(30_000) });
  console.log('HOME FAILED', await result.getAttribute('data-reason'), await result.textContent());
  await expect(result).toHaveAttribute('data-reason', 'no_end');
  await expect(result).toContainText('Remove anything between the jaws and home again.');
  await expect(page.getByTestId('gripper-homed')).toHaveAttribute('data-value', 'false');
  await expect(page.getByTestId('gripper-open')).toBeDisabled();
  await shot(page, testInfo, 'gripper-home-failed');
  // The operator can home again once the fault is gone.
  await server.fault('gripper_home_stops_at', null);
  await home(page);
  await expect(result).toHaveCount(0);
});

test('K6 while homing every gripper control is disabled and the page says so (ruling 125c)', async ({ page, server }) => {
  await setup(page, server);
  await connect(page);
  await server.fault('gripper_home_never_finishes', true);
  await page.getByTestId('gripper-home').click();
  await dialogButton(page, 'Home the gripper').click();
  await expect(page.getByTestId('gripper-homing')).toHaveText('Homing.');
  for (const id of CONTROLS) await expect(page.getByTestId(id), id).toBeDisabled();
  await expect(page.getByTestId('gripper-slider')).toBeDisabled();
});

test('K7 a second tab sees the gripper and cannot command it', async ({ page, server, context }) => {
  await setup(page, server);
  await connect(page);
  await home(page);
  const second = await context.newPage();
  await openLive(second, server);
  await expect(second.getByTestId('gripper-comms')).toHaveAttribute('data-comms', 'ok');
  await expect(second.getByTestId('gripper-homed')).toHaveAttribute('data-value', 'true');
  for (const id of CONTROLS) await expect(second.getByTestId(id), id).toBeDisabled();
  await expect(second.getByTestId('gripper-slider')).toBeDisabled();
  await expect(second.getByTestId('gripper-hint')).toBeVisible();
  // Its state follows the first tab's commands.
  await page.getByTestId('gripper-open').click();
  await expect
    .poll(async () => Number(await second.getByTestId('gripper-opening').getAttribute('data-value')), { timeout: slow(15_000) })
    .toBeGreaterThan(950);
  // Not connected from the second tab's side either: no Connect button once connected.
  await expect(second.getByTestId('gripper-connect')).toHaveCount(0);
});

test('K8 no key operates a gripper control (E51)', async ({ page, server }) => {
  await setup(page, server);
  await connect(page);
  await home(page);
  await server.clearReceived();
  for (const id of ['gripper-open', 'gripper-close', 'gripper-force-apply']) {
    const el = page.getByTestId(id);
    await el.focus();
    await page.keyboard.press('Enter');
    await page.keyboard.press('Space');
    await el.evaluate((e) => {
      (e as HTMLElement).click();
    });
  }
  const slider = page.getByTestId('gripper-slider');
  await slider.focus();
  for (const k of ['ArrowRight', 'ArrowLeft', 'Home', 'End', 'PageUp', 'PageDown']) await page.keyboard.press(k);
  await page.getByTestId('gripper-home').focus();
  await page.keyboard.press('Enter');
  await expect(page.getByTestId('confirm-gripper-home')).toHaveCount(0);
  await page.waitForTimeout(500);
  expect(await writes(server), 'a key moved the gripper').toEqual([]);
  expect(await slider.inputValue()).toBe(await page.getByTestId('gripper-target').getAttribute('data-value'));
});
