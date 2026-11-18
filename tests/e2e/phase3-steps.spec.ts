import { expect, test, watch } from './fixtures.ts';
import { stateOf } from './helpers2.ts';
import {
  KINEMATICS,
  commandNames,
  countSent,
  hold,
  motionStates,
  pickFrame,
  pickLinear,
  readyToMove,
  settled,
} from './motion-helpers.ts';
import { slow } from './slow.ts';

test.use({ serverConfig: 'config-motion.yaml' });

function plansPosted(seen: ReturnType<typeof watch>): number {
  return seen.requests.filter((r) => r.method() === 'POST' && /\/robots\/cr3\/plans$/.test(r.url()))
    .length;
}

test('E33 step +X 10 mm in the base frame moves the tool by 10 mm', async ({ page, server }) => {
  const seen = watch(page);
  await readyToMove(page, server);
  await pickLinear(page, 10);
  await expect(page.getByTestId('step-frame')).toHaveAttribute('data-value', 'base');
  const before = (await server.snapshot()).tool_pose;
  await page.getByTestId('step-x-plus').click();
  await expect(page.getByTestId('motion-status')).toHaveAttribute('data-end-reason', 'arrived', {
    timeout: slow(30_000),
  });
  await settled(page, server);
  const after = (await server.snapshot()).tool_pose;
  expect(after[0]! - before[0]!, 'x rose by').toBeCloseTo(10, 1);
  expect(Math.abs(after[0]! - before[0]! - 10), 'x error (mm)').toBeLessThanOrEqual(0.05);
  expect(Math.abs(after[1]! - before[1]!), 'y moved (mm)').toBeLessThanOrEqual(0.05);
  expect(Math.abs(after[2]! - before[2]!), 'z moved (mm)').toBeLessThanOrEqual(0.05);
  // The page shows it too.
  await expect
    .poll(async () => Number(await page.getByTestId('tcp-x').getAttribute('data-value')))
    .toBeCloseTo(after[0]!, 1);
  await expect(page.getByTestId('plan-status')).toHaveAttribute('data-status', 'ready');
  await expect(page.getByTestId('plan-status')).toContainText('tool speed');
  // One plan, one motion; the robot was asked kinematics and moved by ServoJ.
  expect(plansPosted(seen)).toBe(1);
  expect(countSent(seen, 'motion_start')).toBe(1);
  expect(motionStates(seen).filter((s) => s.status === 'started')).toHaveLength(1);
  const snapshot = await server.snapshot();
  expect(snapshot.servoj_total).toBeGreaterThan(10);
  expect(snapshot.last_servoj_outcome).toBe('accepted');
  const names = await commandNames(server);
  expect(names.some((n) => KINEMATICS.includes(n)), 'kinematics were asked').toBe(true);
  expect(seen.consoleErrors).toEqual([]);
});

test('E34 a step in the gripper frame is refused until the verifier has seen enough poses', async ({
  page,
  server,
}) => {
  test.setTimeout(slow(120_000));
  const seen = watch(page);
  await readyToMove(page, server);
  await pickLinear(page, 10);
  await pickFrame(page, 'Gripper');
  await expect(page.getByTestId('step-frame')).toHaveAttribute('data-value', 'gripper');
  const start = (await server.snapshot()).tool_pose;
  await page.getByTestId('step-x-plus').click();
  await expect(page.getByTestId('plan-refusal')).toHaveAttribute('data-code', 'orientation_unverified');
  await expect(page.getByTestId('plan-refusal')).toContainText(/more clearly different tool orientation/);
  await expect(page.getByTestId('plan-status')).toHaveAttribute('data-status', 'refused');
  // Refused: nothing moved, nothing started.
  expect(countSent(seen, 'motion_start')).toBe(0);
  expect((await server.snapshot()).servoj_total).toBe(0);
  expect((await server.snapshot()).tool_pose).toEqual(start);

  // Show the verifier different tool orientations by jogging the wrist, as a person would.
  let tries = 0;
  let beforeStep = start;
  for (const joint of ['j4-plus', 'j5-minus', 'j6-plus', 'j4-minus', 'j5-plus', 'j6-minus']) {
    await hold(page, `jog-${joint}`, 1_500);
    await settled(page, server);
    await page.waitForTimeout(700);
    tries += 1;
    beforeStep = (await server.snapshot()).tool_pose;
    await page.getByTestId('step-x-plus').click();
    const done = await Promise.race([
      page
        .getByTestId('motion-status')
        .and(page.locator('[data-end-reason="arrived"]'))
        .waitFor({ timeout: slow(8_000) })
        .then(() => true)
        .catch(() => false),
      page
        .getByTestId('plan-refusal')
        .waitFor({ timeout: slow(8_000) })
        .then(() => false)
        .catch(() => false),
    ]);
    if (done) break;
  }
  await settled(page, server);
  console.log(`E34: performed after ${String(tries)} wrist jog(s)`);
  await expect(page.getByTestId('motion-status')).toHaveAttribute('data-end-reason', 'arrived');
  const after = (await server.snapshot()).tool_pose;
  // The tool ends 10 mm from where it stood when the step that was performed began.
  const distance = Math.hypot(
    after[0]! - beforeStep[0]!,
    after[1]! - beforeStep[1]!,
    after[2]! - beforeStep[2]!,
  );
  expect(Math.abs(distance - 10), `step length ${distance.toFixed(3)} mm`).toBeLessThanOrEqual(0.05);
  expect(plansPosted(seen)).toBeGreaterThanOrEqual(2);
  await expect(page.getByTestId('plan-refusal')).toHaveCount(0);
  expect((await server.snapshot()).last_servoj_outcome).toBe('accepted');
});

test('E35 a step beyond reach is refused no_solution and nothing moves', async ({ page, server }) => {
  const seen = watch(page);
  // The arm stretched straight up: 10 mm higher is out of reach.
  await readyToMove(page, server, [0, 0, 0, 0, 0, 0]);
  await pickLinear(page, 10);
  const before = await server.snapshot();
  await page.getByTestId('step-z-plus').click();
  await expect(page.getByTestId('plan-refusal')).toHaveAttribute('data-code', 'no_solution', {
    timeout: slow(15_000),
  });
  await expect(page.getByTestId('plan-status')).toHaveAttribute('data-status', 'refused');
  await page.waitForTimeout(300);
  const after = await server.snapshot();
  expect(after.servoj_total).toBe(0);
  expect(after.joints_deg).toEqual(before.joints_deg);
  expect(countSent(seen, 'motion_start')).toBe(0);
  await expect(stateOf(page)).toHaveAttribute('data-state', 'enabled_idle');
});
