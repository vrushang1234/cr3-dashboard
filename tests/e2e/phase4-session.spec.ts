import { expect, openLive, test, watch } from './fixtures.ts';
import { enableArm, settleControl, stateOf } from './helpers2.ts';
import { atRest, hold, joints } from './motion-helpers.ts';
import {
  POSE_A,
  allowedCommands,
  dialogButton,
  distance,
  placeArm,
  pointRow,
  pressButton,
  savePoint,
} from './phase4-helpers.ts';
import { slow } from './slow.ts';
import type { Page } from '@playwright/test';

test.use({ serverConfig: 'config-motion.yaml' });

/** Check a path to `point`, hold Go until the page says arrived, release. */
async function goTo(page: Page, point: string, path: 'joint' | 'linear'): Promise<void> {
  await pointRow(page, point).getByTestId(`point-plan-${path}`).click();
  await expect(page.getByTestId('goto-plan')).toHaveAttribute('data-status', 'ready', { timeout: slow(15_000) });
  await expect(page.getByTestId('goto-plan')).toHaveAttribute('data-path', path);
  await pressButton(page, 'goto-run');
  await expect(page.getByTestId('goto-status')).toHaveAttribute('data-end-reason', 'arrived', {
    timeout: slow(30_000),
  });
  await page.mouse.up();
  await expect(page.getByTestId('goto-status')).toContainText(/Arrived \(within [\d.]+ deg\)\./);
}

test('E53 a whole work session through the page only: every command the robot received is on the allow-lists', async ({
  page,
  server,
}) => {
  test.setTimeout(slow(240_000));
  const seen = watch(page);
  const failedResponses: string[] = [];
  page.on('response', (response) => {
    if (response.url().includes('/api/') && response.status() >= 400) {
      failedResponses.push(`${String(response.status())} ${response.request().method()} ${response.url()}`);
    }
  });

  // The arm is placed before the page opens (set-up, not a command); from here the page does it all.
  await placeArm(server, POSE_A);
  await server.clearReceived();
  await openLive(page, server);
  await settleControl(page); // take control: the page asks for it by itself
  await expect(page.getByTestId('topbar-control')).toHaveAttribute('data-you-hold', 'true');

  // Connect the gripper while the arm is disabled: the page refuses it once the arm is enabled.
  await page.getByTestId('panel-gripper').scrollIntoViewIfNeeded();
  await expect(page.getByTestId('gripper-connect')).toBeEnabled();
  await page.getByTestId('gripper-connect').click();
  await expect(page.getByTestId('gripper-comms')).toHaveAttribute('data-comms', 'ok', { timeout: slow(15_000) });

  await enableArm(page);

  // Two points: A where the arm is, B after a jog of joint 1.
  await page.getByTestId('panel-points').scrollIntoViewIfNeeded();
  await savePoint(page, 'A');
  await hold(page, 'jog-j1-plus', 2_000);
  await atRest(server);
  await expect(stateOf(page)).toHaveAttribute('data-state', 'enabled_idle', { timeout: slow(10_000) });
  const atB = await joints(server);
  expect(distance(atB, POSE_A), 'the jog moved the arm').toBeGreaterThan(1);
  await page.getByTestId('panel-points').scrollIntoViewIfNeeded();
  await savePoint(page, 'B');

  // Joint go-to to A and back to B, each held to arrival; then a linear go-to to A.
  await goTo(page, 'A', 'joint');
  await atRest(server);
  expect(distance(await joints(server), POSE_A)).toBeLessThan(0.5);
  await goTo(page, 'B', 'joint');
  await atRest(server);
  expect(distance(await joints(server), atB)).toBeLessThan(0.5);
  await goTo(page, 'A', 'linear');
  await atRest(server);
  await expect(stateOf(page)).toHaveAttribute('data-state', 'enabled_idle', { timeout: slow(10_000) });

  // Drag mode on, the simulated hand moves the arm, a point is saved, drag mode off.
  await page.getByTestId('drag-toggle').scrollIntoViewIfNeeded();
  await expect(page.getByTestId('drag-toggle')).toBeEnabled();
  await page.getByTestId('drag-toggle').click();
  await expect(page.getByTestId('confirm-drag')).toBeVisible();
  await dialogButton(page, 'Turn on drag mode').click();
  await expect(stateOf(page)).toHaveAttribute('data-state', 'drag', { timeout: slow(10_000) });
  await expect(page.getByTestId('drag-state')).toContainText('Drag mode is on.');
  const beforeHand = await joints(server);
  await page.getByTestId('sim-hand-move').getByRole('switch').click();
  await expect
    .poll(async () => distance(await joints(server), beforeHand), { timeout: slow(15_000) })
    .toBeGreaterThan(1);
  await page.getByTestId('sim-hand-move').getByRole('switch').click();
  await atRest(server);
  await savePoint(page, 'dragged');
  await page.getByTestId('drag-toggle').click();
  await expect(stateOf(page)).toHaveAttribute('data-state', 'enabled_idle', { timeout: slow(10_000) });
  await expect(page.getByTestId('drag-state')).toContainText('Drag mode is off.');

  // The gripper: Home, open, close on an object, a go-to holding it.
  await page.getByTestId('panel-gripper').scrollIntoViewIfNeeded();
  await expect(page.getByTestId('gripper-home')).toBeEnabled();
  await page.getByTestId('gripper-home').click();
  await expect(page.getByTestId('confirm-gripper-home')).toBeVisible();
  await dialogButton(page, 'Home the gripper').click();
  await expect(page.getByTestId('gripper-homed')).toHaveAttribute('data-value', 'true', { timeout: slow(30_000) });
  await expect(page.getByTestId('gripper-open')).toBeEnabled();
  await page.getByTestId('gripper-open').click();
  await expect(page.getByTestId('gripper-opening')).toHaveAttribute('data-value', '1000', { timeout: slow(15_000) });
  await server.sim('set_gripper_object', { width_permille: 400 }); // the object between the open jaws
  await page.getByTestId('gripper-close').click();
  await expect(page.getByTestId('gripper-grasp')).toHaveAttribute('data-value', 'holding', { timeout: slow(15_000) });
  await page.getByTestId('panel-points').scrollIntoViewIfNeeded();
  await goTo(page, 'B', 'joint');
  await atRest(server);

  // Stop, Clear Stop, open, Disable, release control.
  await page.getByTestId('stop-button').click();
  await expect(stateOf(page)).toHaveAttribute('data-state', 'stop_latched', { timeout: slow(10_000) });
  await page.getByTestId('clear-stop').click();
  await expect(stateOf(page)).toHaveAttribute('data-state', 'enabled_idle', { timeout: slow(10_000) });
  await page.getByTestId('panel-gripper').scrollIntoViewIfNeeded();
  await expect(page.getByTestId('gripper-open')).toBeEnabled();
  await page.getByTestId('gripper-open').click();
  await expect(page.getByTestId('gripper-opening')).toHaveAttribute('data-value', '1000', { timeout: slow(15_000) });
  await page.getByTestId('disable').click();
  await expect(stateOf(page)).toHaveAttribute('data-state', 'disabled', { timeout: slow(10_000) });
  await page.getByTestId('lock-release').click();
  await expect(page.getByTestId('topbar-control')).toHaveAttribute('data-you-hold', 'false', { timeout: slow(10_000) });

  // What the robot received.
  const allowed = allowedCommands();
  const received = await server.received();
  const outside = received.filter((c) =>
    c.port === 'motion' ? !allowed.motion.has(c.name) : !allowed.dashboard.has(c.name),
  );
  expect(outside.map((c) => `${c.port}:${c.text}`), 'commands outside the allow-lists').toEqual([]);
  const used = new Set(received.map((c) => c.name));
  for (const name of ['enablerobot', 'disablerobot', 'startdrag', 'stopdrag', 'modbuscreate', 'servoj']) {
    expect(used.has(name), `the session sent ${name}`).toBe(true);
  }
  const snapshot = await server.snapshot();
  expect(snapshot.unmodelled_commands).toEqual([]);
  expect((snapshot as unknown as { gripper_forbidden_writes: number }).gripper_forbidden_writes).toBe(0);
  expect(seen.consoleErrors).toEqual([]);
  expect(failedResponses, 'requests answered 4xx or 5xx').toEqual([]);
});
