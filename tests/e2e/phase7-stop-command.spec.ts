import { expect, type LockedRig, startLocked, test } from './fixtures.ts';
import { stateOf } from './helpers2.ts';
import { slow } from './slow.ts';
import type { Page } from '@playwright/test';

/**
 * Ruling 167(b) and 168(a), `ui.md` 4.1, 6.1, 6.2, 6.6 and 8, `api.md` 8: the page offers Stop
 * only for a robot whose `power` is available. Every server here runs WITHOUT `--sim` on fake
 * robot processes of their own (`startLocked` in `fixtures.ts`), so the phase lock applies.
 *
 * A server with `--sim` simulates every configured robot (`core.md` 3.5), so one server cannot
 * have one robot simulated and one not: the robot that the dashboard commands in SC3 is a fake
 * robot at "Phase 1 passed", which has `power` available as a simulated robot has.
 *
 * Proven by breaking the product: the Stop button shown when a robot's `power` is IMPLEMENTED
 * instead of available (B203) fails SC1 and SC3.
 */

const MONITORING = 'Monitoring only. This dashboard is not controlling the robot. To stop the robot use the physical E-stop.';
const DRAG_STOP = 'The arm is in drag mode that this dashboard session did not start. Press Stop to turn drag mode off.';
const DRAG_AT_ROBOT = 'The arm is in drag mode that this dashboard session did not start. Turn drag mode off at the robot.';

let rig: LockedRig | null = null;

test.afterEach(async ({}, testInfo) => {
  await rig?.close(testInfo);
  rig = null;
});

function started(): LockedRig {
  if (rig === null) throw new Error('no rig');
  return rig;
}

async function open(page: Page, value: LockedRig): Promise<void> {
  await page.goto(value.server.url);
  await expect(page.getByTestId('app')).toHaveAttribute('data-phase', 'live', { timeout: slow(10_000) });
}

async function moveFromOutside(value: LockedRig, id: string): Promise<void> {
  const fake = value.robots[id];
  if (fake === undefined) throw new Error(`no fake robot ${id}`);
  await fake.control('set_power', { powered: true, enabled: true });
  await fake.control('demo_motion', { enabled: true });
}

async function selectRobot(page: Page, id: string): Promise<void> {
  await page.getByTestId('robot-select').locator('select').selectOption(id);
}

/** For `seconds`, every 100 ms: the E-stop instruction is not on the page. */
async function neverInstruction(page: Page, seconds: number): Promise<void> {
  const end = Date.now() + seconds * 1000;
  while (Date.now() < end) {
    expect(await page.getByTestId('estop-overlay').count(), 'the E-stop instruction appeared').toBe(0);
    await page.waitForTimeout(100);
  }
}

test('SC1 at "Phase 0 passed": the monitoring text, no Stop, and no instruction for an arm moved from outside', async ({
  page,
}) => {
  test.setTimeout(slow(90_000));
  rig = await startLocked([{ id: 'cr3', name: 'CR3', passed: 0 }]);
  const value = started();
  await open(page, value);
  await expect(stateOf(page)).toHaveAttribute('data-state', 'disabled', { timeout: slow(10_000) });
  const region = page.getByTestId('stop-region');
  await expect(region).toHaveText(MONITORING);
  await expect(page.getByTestId('stop-button')).toHaveCount(0);
  await expect(page.getByTestId('topbar-control')).toHaveText('Monitoring only');
  await moveFromOutside(value, 'cr3');
  await expect(stateOf(page)).toHaveAttribute('data-state', 'external_control', { timeout: slow(10_000) });
  // A Stop from somewhere else (no button here): the server answers and latches nothing.
  const answer = await value.server.api('POST', '/stop', { reason: 'SC1' });
  expect(answer.status).toBe(200);
  expect(answer.body).toEqual({
    robots: [{ robot_id: 'cr3', latched: false, state: 'external_control', sent_to_robot: false }],
  });
  const end = Date.now() + 10_000;
  while (Date.now() < end) {
    expect(await page.getByTestId('estop-overlay').count(), 'the E-stop instruction').toBe(0);
    expect(await page.getByTestId('stop-status').count(), 'a Stop status').toBe(0);
    expect(await page.getByTestId('clear-stop').count(), 'a Clear Stop').toBe(0);
    expect(await page.getByTestId('stop-button').count(), 'a Stop button').toBe(0);
    await page.waitForTimeout(100);
  }
  await expect(stateOf(page)).toHaveAttribute('data-state', 'external_control');
  await expect(region).toHaveText(MONITORING);
  await value.robots['cr3']?.control('demo_motion', { enabled: false });
});

test('SC2 at "Phase 1 passed": the Stop button for all robots, and a press latches', async ({ page }) => {
  test.setTimeout(slow(90_000));
  rig = await startLocked([{ id: 'cr3', name: 'CR3', passed: 1 }]);
  const value = started();
  await open(page, value);
  await expect(stateOf(page)).toHaveAttribute('data-state', 'disabled', { timeout: slow(10_000) });
  const button = page.getByTestId('stop-button');
  await expect(button).toBeVisible();
  await expect(button).toContainText('STOP');
  await expect(button).toContainText('all robots');
  await expect(button).toHaveAccessibleName('Stop all robots');
  await expect(button).toHaveAccessibleDescription('Software stop. The physical E-stop is the safety device.');
  await expect(page.getByTestId('stop-region')).not.toContainText('Monitoring only');
  await button.click();
  await expect(page.getByTestId('stop-status')).toBeVisible({ timeout: slow(5_000) });
  const state = await value.server.api('GET', '/robots/cr3/state');
  expect((state.body as { control: { stop: { latched: boolean } } }).control.stop.latched).toBe(true);
  await expect(page.getByTestId('clear-stop')).toBeEnabled({ timeout: slow(5_000) });
  await page.getByTestId('clear-stop').click();
  await expect(page.getByTestId('stop-status')).toHaveCount(0, { timeout: slow(5_000) });
});

test('SC3 two robots, one at "Phase 0 passed" moved from outside: "1 of 2 robots", no instruction, the other robot\'s Clear Stop works', async ({
  page,
}) => {
  test.setTimeout(slow(120_000));
  rig = await startLocked([
    { id: 'cr3', name: 'CR3 left', passed: 0 },
    { id: 'cr3b', name: 'CR3 right', passed: 1 },
  ]);
  const value = started();
  await open(page, value);
  await expect(stateOf(page)).toHaveAttribute('data-state', 'disabled', { timeout: slow(10_000) });
  const button = page.getByTestId('stop-button');
  await expect(button).toBeVisible();
  await expect(button).toContainText('1 of 2 robots');
  await expect(button).not.toContainText('all robots');
  await expect(button).toHaveAccessibleName('Stop 1 of 2 robots');
  await expect(button).toHaveAccessibleDescription(
    'Software stop for CR3 right only; CR3 left can be stopped only with the physical E-stop. The physical E-stop is the safety device.',
  );
  await moveFromOutside(value, 'cr3');
  await expect(stateOf(page)).toHaveAttribute('data-state', 'external_control', { timeout: slow(10_000) });
  await button.click();
  // cr3 (selected): no Stop part at all, and its state is not hidden.
  await neverInstruction(page, 6);
  await expect(page.getByTestId('stop-status')).toHaveCount(0);
  await expect(page.getByTestId('clear-stop')).toHaveCount(0);
  await expect(stateOf(page)).toHaveAttribute('data-state', 'external_control');
  // cr3b: latched, its Clear Stop reachable and working.
  await selectRobot(page, 'cr3b');
  await expect(page.getByTestId('stop-status')).toBeVisible({ timeout: slow(5_000) });
  const clear = page.getByTestId('clear-stop');
  await expect(clear).toBeEnabled({ timeout: slow(5_000) });
  await clear.click();
  await expect(page.getByTestId('stop-status')).toHaveCount(0, { timeout: slow(5_000) });
  const state = await value.server.api('GET', '/robots/cr3b/state');
  expect((state.body as { control: { stop: { latched: boolean } } }).control.stop.latched).toBe(false);
  await neverInstruction(page, 1);
  await value.robots['cr3']?.control('demo_motion', { enabled: false });
});

for (const [passed, words] of [
  [1, DRAG_AT_ROBOT],
  [3, DRAG_STOP],
] as const) {
  test(`SC4 drag mode from outside at "Phase ${String(passed)} passed": drag-foreign says "${words.split('. ')[1] ?? ''}"`, async ({
    page,
  }) => {
    test.setTimeout(slow(90_000));
    rig = await startLocked([{ id: 'cr3', name: 'CR3', passed }]);
    const value = started();
    await open(page, value);
    await expect(stateOf(page)).toHaveAttribute('data-state', 'disabled', { timeout: slow(10_000) });
    await value.robots['cr3']?.control('set_power', { powered: true, enabled: true });
    await value.robots['cr3']?.control('set_dragging', { dragging: true });
    await expect(stateOf(page)).toHaveAttribute('data-state', 'external_control', { timeout: slow(10_000) });
    await page.getByTestId('panel-points').scrollIntoViewIfNeeded();
    await expect(page.getByTestId('drag-foreign')).toHaveText(words, { timeout: slow(10_000) });
    await expect(page.getByTestId('topbar-message')).toHaveText(words);
    await value.robots['cr3']?.control('set_dragging', { dragging: false });
  });
}
