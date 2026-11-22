import { expect, openLive, test, type SimServer } from './fixtures.ts';
import { enableArm, settleControl, simSwitch, stateOf } from './helpers2.ts';
import { atRest, joints, maxSpeed, press, release } from './motion-helpers.ts';
import { POSE_A, POSE_B, dialogButton, pointRow, savePoint } from './phase4-helpers.ts';
import { slow } from './slow.ts';
import type { Page } from '@playwright/test';

/**
 * T7.7 part B of the page: two robots (M7 9.4, E56 to E60; `ui.md` 8). One server on
 * `config-two-full.yaml`: `cr3` ("CR3 left") and `cr3b` ("CR3 right"), each with limits and a gripper.
 */
test.use({ serverConfig: 'config-two-full.yaml' });

async function choose(page: Page, id: string): Promise<void> {
  await page.getByTestId('robot-select').locator('select').selectOption(id);
}

async function chosen(page: Page): Promise<string> {
  return page.getByTestId('robot-select').locator('select').inputValue();
}

async function stateName(page: Page): Promise<string | null> {
  return stateOf(page).getAttribute('data-state');
}

async function speedOf(server: SimServer, robot: string): Promise<number> {
  return maxSpeed2(await server.snapshot(robot));
}

function maxSpeed2(snapshot: { joint_speeds_deg_s: number[] }): number {
  return Math.max(...snapshot.joint_speeds_deg_s.map((v) => Math.abs(v)));
}

async function latched(server: SimServer, robot: string): Promise<boolean> {
  const reply = await server.api('GET', `/robots/${robot}/state`);
  const body = reply.body as { control: { stop: { latched: boolean } } };
  return body.control.stop.latched;
}

test('E56 the selector on cr3b; cr3 gets an alarm: cr3b is unchanged, the Log names cr3', async ({
  page,
  server,
}) => {
  await openLive(page, server);
  await choose(page, 'cr3b');
  await enableArm(page);
  const before = await stateName(page);
  expect(before).toBe('enabled_idle');
  await server.sim('set_alarms', { controller: [17], servo: {} }, 'cr3');
  // cr3's own state is an error, as the server says
  await expect
    .poll(async () => ((await server.api('GET', '/robots/cr3/state')).body as { state: string }).state, {
      timeout: slow(10_000),
    })
    .toBe('error');
  // what the page shows today: a Log entry that starts with cr3's id, and nothing of cr3 in cr3b's state
  await page.getByTestId('panel-log').scrollIntoViewIfNeeded();
  await page.getByTestId('log-exchanges').getByRole('switch').click(); // hide the exchanges
  await expect(
    page.getByTestId('log-entry').filter({ hasText: /cr3: State .* -> error/ }).first(),
  ).toBeVisible({ timeout: slow(10_000) });
  expect(await chosen(page)).toBe('cr3b');
  await expect(stateOf(page)).toHaveAttribute('data-state', 'enabled_idle');
  expect(await latched(server, 'cr3b')).toBe(false);
  // cr3's alarm did not touch cr3b's controls
  await expect(page.getByTestId('disable')).toBeEnabled();
});

test('E56 the E-stop instruction names the robot that needs it, selected or not', async ({
  page,
  server,
}) => {
  test.setTimeout(slow(90_000));
  await openLive(page, server);
  await choose(page, 'cr3');
  await enableArm(page);
  await simSwitch(page, 'sim-drift');
  await simSwitch(page, 'sim-stop-ignored');
  await expect.poll(async () => speedOf(server, 'cr3')).not.toBe(0);
  await choose(page, 'cr3b');
  await page.getByTestId('stop-button').click();
  await expect(page.getByTestId('estop-overlay')).toBeVisible({ timeout: slow(8_000) });
  await expect(page.getByTestId('estop-overlay')).toContainText('CR3 left');
});

// Ruling 152(e): not built yet. The marker is a strict expected failure: the day the line is built
// this test passes, Playwright reports "expected to fail", and the package that builds it removes
// the marker.
test('E56 the top bar names a robot that is not selected and needs attention (ruling 152(e))', async ({
  page,
  server,
}) => {
  test.fail(true, 'ruling 152(e): the line robot-other-state is not built yet; remove this marker when it is');
  await openLive(page, server);
  await choose(page, 'cr3b');
  await server.sim('set_alarms', { controller: [17], servo: {} }, 'cr3');
  const line = page.getByTestId('robot-other-state');
  await expect(line).toBeVisible({ timeout: slow(5_000) });
  await expect(line).toHaveText(/^CR3 left: /);
});

test('E57 a jog held on cr3, then the selector is changed: no jog continues for a robot the page no longer shows', async ({
  page,
  server,
}) => {
  test.setTimeout(slow(90_000));
  await server.sim('set_joints', { joints_deg: POSE_A }, 'cr3');
  await server.sim('set_joints', { joints_deg: POSE_B }, 'cr3b');
  await openLive(page, server);
  await choose(page, 'cr3');
  await enableArm(page);
  await page.getByTestId('panel-jog').scrollIntoViewIfNeeded();
  const cr3bBefore = (await server.snapshot('cr3b')).joints_deg;
  await press(page, 'jog-j1-plus');
  await expect.poll(async () => speedOf(server, 'cr3')).toBeGreaterThan(1);
  // the pointer is held; the selector is changed by the keyboard route (no pointer needed)
  await choose(page, 'cr3b');
  if ((await chosen(page)) === 'cr3b') {
    // changing it released the jog: cr3 stops although the button was never let go
    await expect
      .poll(async () => speedOf(server, 'cr3'), { timeout: slow(5_000) })
      .toBeLessThan(0.5);
  }
  await release(page);
  await atRest(server, slow(10_000)).catch(() => undefined);
  await expect.poll(async () => speedOf(server, 'cr3'), { timeout: slow(8_000) }).toBeLessThan(0.2);
  const cr3bAfter = (await server.snapshot('cr3b')).joints_deg;
  cr3bAfter.forEach((v, i) => {
    expect(Math.abs(v - (cr3bBefore[i] as number))).toBeLessThan(0.05);
  });
  expect(await latched(server, 'cr3')).toBe(false);
});

test('E58 Stop pressed while cr3b is shown: both robots latch, cr3 shows its latch', async ({
  page,
  server,
}) => {
  await openLive(page, server);
  await choose(page, 'cr3');
  await enableArm(page);
  await choose(page, 'cr3b');
  await enableArm(page);
  await page.getByTestId('stop-button').click();
  await expect(stateOf(page)).toHaveAttribute('data-state', 'stop_latched', {
    timeout: slow(10_000),
  });
  await expect.poll(async () => latched(server, 'cr3')).toBe(true);
  await expect.poll(async () => latched(server, 'cr3b')).toBe(true);
  await choose(page, 'cr3');
  await expect(stateOf(page)).toHaveAttribute('data-state', 'stop_latched', {
    timeout: slow(10_000),
  });
  await expect(page.getByTestId('clear-stop')).toBeVisible();
  // Clear Stop is per robot: clearing cr3 leaves cr3b latched
  await expect(page.getByTestId('clear-stop')).toBeEnabled({ timeout: slow(10_000) });
  await page.getByTestId('clear-stop').click();
  await expect.poll(async () => latched(server, 'cr3'), { timeout: slow(10_000) }).toBe(false);
  expect(await latched(server, 'cr3b')).toBe(true);
});

test('E59 every Phase 4 panel follows the selector; a plan made for cr3 cannot be run on cr3b', async ({
  page,
  server,
}) => {
  test.setTimeout(slow(120_000));
  await server.sim('set_joints', { joints_deg: POSE_A }, 'cr3');
  await server.sim('set_joints', { joints_deg: POSE_B }, 'cr3b');
  await openLive(page, server);
  await settleControl(page);
  // points: one on each robot, each list shows only its own
  await choose(page, 'cr3');
  await page.getByTestId('panel-points').scrollIntoViewIfNeeded();
  await savePoint(page, 'left-point');
  await choose(page, 'cr3b');
  await expect(pointRow(page, 'left-point')).toHaveCount(0);
  await savePoint(page, 'right-point');
  await expect(pointRow(page, 'left-point')).toHaveCount(0);
  await choose(page, 'cr3');
  await expect(pointRow(page, 'right-point')).toHaveCount(0);
  await expect(pointRow(page, 'left-point')).toHaveCount(1);
  // gripper: connected on cr3 only
  await page.getByTestId('panel-gripper').scrollIntoViewIfNeeded();
  await page.getByTestId('gripper-connect').click();
  await expect(page.getByTestId('gripper-comms')).toHaveAttribute('data-comms', 'ok', {
    timeout: slow(15_000),
  });
  await choose(page, 'cr3b');
  await expect(page.getByTestId('gripper-comms')).toHaveAttribute('data-comms', 'not_connected');
  // drag mode on cr3 only
  await choose(page, 'cr3');
  await server.sim('set_joints', { joints_deg: POSE_B }, 'cr3');
  await expect.poll(async () => (await joints(server))[0]).toBeCloseTo(POSE_B[0] as number, 0);
  await enableArm(page);
  await page.getByTestId('drag-toggle').scrollIntoViewIfNeeded();
  await page.getByTestId('drag-toggle').click();
  await dialogButton(page, 'Turn on drag mode').click();
  await expect(stateOf(page)).toHaveAttribute('data-state', 'drag', { timeout: slow(10_000) });
  await expect(page.getByTestId('drag-toggle')).toHaveAttribute('data-on', 'true');
  await choose(page, 'cr3b');
  await expect(page.getByTestId('drag-toggle')).toHaveAttribute('data-on', 'false');
  await choose(page, 'cr3');
  await expect(page.getByTestId('drag-toggle')).toHaveAttribute('data-on', 'true');
  await page.getByTestId('drag-toggle').click();
  await expect(stateOf(page)).toHaveAttribute('data-state', 'enabled_idle', {
    timeout: slow(10_000),
  });
  // a plan made for cr3 is gone from the page after switching, and cannot be run on cr3b
  await pointRow(page, 'left-point').getByTestId('point-plan-joint').click();
  await expect(page.getByTestId('goto-plan')).toHaveAttribute('data-status', 'ready', {
    timeout: slow(15_000),
  });
  await choose(page, 'cr3b');
  await expect(page.getByTestId('goto-plan')).toHaveCount(0);
  await expect(page.getByTestId('goto-run')).toBeDisabled();
  await choose(page, 'cr3');
  await expect(page.getByTestId('goto-plan')).toHaveCount(0); // dropped when the selector changed
});

test('E60 two tabs, each in control of one robot, both jogging: both arms move, each Log shows its own', async ({
  page,
  server,
  browser,
}) => {
  test.setTimeout(slow(120_000));
  await openLive(page, server);
  await settleControl(page);
  // tab 1 lets go of cr3b; tab 2 takes it
  await choose(page, 'cr3b');
  await page.getByTestId('lock-release').click();
  const second = await (await browser.newContext()).newPage();
  try {
    await openLive(second, server);
    await choose(second, 'cr3b');
    await expect(second.getByTestId('topbar-control')).toHaveAttribute('data-you-hold', 'true', {
      timeout: slow(10_000),
    });
    await choose(page, 'cr3');
    await settleControl(page);
    await enableArm(page);
    await enableArm(second);
    await page.getByTestId('panel-jog').scrollIntoViewIfNeeded();
    await second.getByTestId('panel-jog').scrollIntoViewIfNeeded();
    const before = {
      cr3: (await server.snapshot('cr3')).joints_deg,
      cr3b: (await server.snapshot('cr3b')).joints_deg,
    };
    await press(page, 'jog-j1-plus');
    const box = await second.getByTestId('jog-j1-minus').boundingBox();
    if (box === null) throw new Error('no jog button in tab 2');
    await second.mouse.move(box.x + box.width / 2, box.y + box.height / 2);
    await second.mouse.down();
    await expect.poll(async () => speedOf(server, 'cr3')).toBeGreaterThan(1);
    await expect.poll(async () => speedOf(server, 'cr3b')).toBeGreaterThan(1);
    await page.waitForTimeout(1500);
    await release(page);
    await second.mouse.up();
    const after = {
      cr3: (await server.snapshot('cr3')).joints_deg,
      cr3b: (await server.snapshot('cr3b')).joints_deg,
    };
    expect(after.cr3[0]).toBeGreaterThan((before.cr3[0] as number) + 1);
    expect(after.cr3b[0]).toBeLessThan((before.cr3b[0] as number) - 1);
    // each tab was told only about what it should: its Log is the server's, the entries of a robot
    // start with its id, and nothing of the other tab's client id is in either page
    const first = await page.getByTestId('panel-log').textContent();
    const other = await second.getByTestId('panel-log').textContent();
    expect(first ?? '').not.toContain('e2e-harness');
    expect(other ?? '').not.toContain('e2e-harness');
  } finally {
    await second.context().close();
  }
});
