import { expect, openLive, test, watch, type SimServer } from './fixtures.ts';
import { enableArm, stateOf } from './helpers2.ts';
import { atRest, hold, joints, motionSent } from './motion-helpers.ts';
import {
  POSE_A,
  POSE_B,
  dialogButton,
  distance,
  names,
  pointRow,
  pressButton,
  shot,
  twoPointsAndEnable,
} from './phase4-helpers.ts';
import { bound, slow } from './slow.ts';
import type { Page } from '@playwright/test';

test.use({ serverConfig: 'config-motion.yaml' });

async function check(page: Page, point: string, path: 'joint' | 'linear'): Promise<void> {
  await pointRow(page, point).getByTestId(`point-plan-${path}`).click();
  await expect(page.getByTestId('goto-plan')).toHaveAttribute('data-status', 'ready', {
    timeout: slow(15_000),
  });
  await expect(page.getByTestId('goto-plan')).toHaveAttribute('data-path', path);
}

/** Within 0.7 s of the release the fastest joint is nearly still (the bound of E31). */
async function stoppedWithin700(server: SimServer, label = 'release'): Promise<void> {
  await expect
    .poll(async () => Math.max(...(await server.snapshot()).joint_speeds_deg_s.map(Math.abs)), {
      timeout: bound(700),
      message: `the arm stops within 0.7 s of: ${label}`,
    })
    .toBeLessThan(0.3);
}

/** Wait until the arm has left `from` by more than `deg` (a move in progress). */
async function movedBy(server: SimServer, from: number[], deg: number): Promise<void> {
  await expect.poll(async () => distance(await joints(server), from), { timeout: slow(10_000) }).toBeGreaterThan(deg);
}

/** Show the orientation verifier clearly different tool orientations by jogging the wrist (as phase3-steps does). */
async function verifyOrientation(page: Page, server: SimServer): Promise<void> {
  await page.getByTestId('panel-jog').scrollIntoViewIfNeeded();
  for (const joint of ['j4-plus', 'j5-minus', 'j6-plus', 'j4-minus', 'j5-plus', 'j6-minus']) {
    await hold(page, `jog-${joint}`, 1_500);
    await atRest(server);
    await page.waitForTimeout(700);
    await pointRow(page, 'A').getByTestId('point-plan-linear').click();
    await expect(page.getByTestId('goto-plan')).not.toHaveAttribute('data-status', 'planning', { timeout: slow(15_000) });
    if ((await page.getByTestId('goto-plan').getAttribute('data-status')) === 'ready') return;
  }
  throw new Error('the orientation convention was not verified by six wrist jogs');
}

test('G1 check a joint path, hold to run, release halfway, hold to continue, arrive (E41, E42)', async ({
  page,
  server,
}, testInfo) => {
  test.setTimeout(slow(90_000));
  const seen = watch(page);
  await twoPointsAndEnable(page, server); // the arm is at B
  await server.clearReceived();
  await check(page, 'A', 'joint');
  const summary = page.getByTestId('goto-summary');
  await expect(summary).toContainText('Path ready');
  await expect(summary).toContainText(/s, tool travel .* mm, tool speed .* mm\/s, largest joint travel .* deg, valid for \d+ s/);
  await shot(page, testInfo, 'goto-plan-ready');

  // A click without holding does not complete a move.
  await page.getByTestId('goto-run').click();
  await atRest(server);
  expect(distance(await joints(server), POSE_B), 'a click moved the arm').toBeLessThan(1.5);
  // The click used up the plan (a start is one use): a new check is needed.
  await check(page, 'A', 'joint');
  const before = await joints(server);

  await pressButton(page, 'goto-run');
  await expect(page.getByTestId('goto-status')).toHaveText('Moving.');
  await movedBy(server, before, 2);
  await page.mouse.up();
  await stoppedWithin700(server);
  await expect(page.getByTestId('goto-status')).toHaveAttribute('data-end-reason', 'released');
  await atRest(server);
  const stopped = await joints(server);
  expect(distance(stopped, POSE_A), 'stopped short of A').toBeGreaterThan(0.5);
  expect(distance(stopped, POSE_B), 'it did move').toBeGreaterThan(1);
  await page.waitForTimeout(300);
  expect(distance(await joints(server), stopped), 'motion continued after the release').toBeLessThan(0.05);
  expect(await stateOf(page).getAttribute('data-state')).toBe('enabled_idle');

  // A new plan for the same point and path appears once; the button says continue.
  const plans = (): number => seen.writes().filter((w) => /POST .*\/plans$/.test(w)).length;
  await expect(page.getByTestId('goto-plan')).toHaveAttribute('data-status', 'ready', { timeout: slow(15_000) });
  await expect(page.getByTestId('goto-run')).toContainText('Hold to continue');
  const plansAfterRelease = plans();
  await page.waitForTimeout(1_000); // nothing more is asked by itself
  expect(plans()).toBe(plansAfterRelease);

  await pressButton(page, 'goto-run');
  await expect
    .poll(async () => distance(await joints(server), POSE_A), { timeout: slow(20_000) })
    .toBeLessThan(0.5);
  await expect(page.getByTestId('goto-status')).toHaveAttribute('data-end-reason', 'arrived', { timeout: slow(10_000) });
  await page.mouse.up();
  await expect(page.getByTestId('goto-status')).toContainText(/Arrived \(within [\d.]+ deg\)\./);
  await atRest(server);
  await expect(pointRow(page, 'A').getByTestId('point-here')).toBeVisible();
  await shot(page, testInfo, 'goto-arrived');
  // One start and one stop per press; only the commands the allow-list of motion has.
  const sent = motionSent(seen);
  expect(sent.filter((f) => f.type === 'motion_start')).toHaveLength(3);
  expect(sent.filter((f) => f.type === 'motion_stop')).toHaveLength(3);
  const robotNames = await names(server);
  expect(robotNames.filter((n) => /^(movj|movl|runto|moveto)/.test(n))).toEqual([]);
  expect(seen.consoleErrors).toEqual([]);
});

test('G2 each way of ending a hold stops the arm: pointer leaving the window, blur, Stop from another tab', async ({
  page,
  server,
  context,
}) => {
  test.setTimeout(slow(120_000));
  await twoPointsAndEnable(page, server); // at B
  const second = await context.newPage();
  await openLive(second, server);

  const ways: { name: string; end: () => Promise<void> }[] = [
    { name: 'pointer leaves the window', end: () => page.mouse.move(-20, 300) },
    { name: 'window blur', end: () => page.evaluate(() => { window.dispatchEvent(new Event('blur')); }) },
    { name: 'Stop pressed in another tab', end: () => second.getByTestId('stop-button').click() },
  ];
  for (const way of ways) {
    const now = await joints(server);
    const target = distance(now, POSE_A) > distance(now, POSE_B) ? 'A' : 'B';
    await check(page, target, 'joint');
    const from = await joints(server);
    await pressButton(page, 'goto-run');
    await movedBy(server, from, 1);
    await way.end();
    await stoppedWithin700(server, way.name);
    await page.mouse.up();
    await atRest(server);
    const here = await joints(server);
    expect(distance(here, target === 'A' ? POSE_A : POSE_B), `${way.name}: stopped short`).toBeGreaterThan(0.3);
    await page.waitForTimeout(300);
    expect(distance(await joints(server), here), `${way.name}: still moving`).toBeLessThan(0.05);
    await expect(page.getByTestId('goto-status')).not.toHaveText('Moving.');
  }
  // After Stop nothing is asked for by itself and the state is latched.
  await expect(stateOf(page)).toHaveAttribute('data-state', 'stop_latched');
  await expect(page.getByTestId('goto-run')).toBeDisabled();
});

test('G3 a plan made void by renaming its point is refused at the start, with the specified words', async ({
  page,
  server,
}, testInfo) => {
  const seen = watch(page);
  await twoPointsAndEnable(page, server);
  await check(page, 'A', 'joint');
  await pointRow(page, 'A').getByTestId('point-rename').click();
  await page.getByTestId('point-rename-input').fill('A2');
  await dialogButton(page, 'Rename').click();
  await expect(pointRow(page, 'A2')).toBeVisible();
  const before = await joints(server);
  const run = page.getByTestId('goto-run');
  if (await run.isEnabled()) {
    await pressButton(page, 'goto-run');
    await page.waitForTimeout(400);
    await page.mouse.up();
  }
  await atRest(server);
  expect(distance(await joints(server), before), 'the arm moved on a void plan').toBeLessThan(0.05);
  await expect(page.getByTestId('goto-refusal').or(page.getByTestId('goto-status'))).toContainText(
    'the point was changed after this path was checked',
  );
  await shot(page, testInfo, 'goto-void');
  expect(motionSent(seen).filter((f) => f.type === 'motion_start').length).toBeLessThanOrEqual(1);
});

test('G4 a linear path runs, is stopped by release and continues to the point', async ({ page, server }) => {
  test.setTimeout(slow(90_000));
  await twoPointsAndEnable(page, server);
  await verifyOrientation(page, server);
  await check(page, 'A', 'linear');
  const from = await joints(server);
  await pressButton(page, 'goto-run');
  await movedBy(server, from, 1.5);
  await page.mouse.up();
  await stoppedWithin700(server);
  await expect(page.getByTestId('goto-plan')).toHaveAttribute('data-path', 'linear');
  await expect(page.getByTestId('goto-run')).toContainText('Hold to continue', { timeout: slow(15_000) });
  await pressButton(page, 'goto-run');
  await expect(page.getByTestId('goto-status')).toHaveAttribute('data-end-reason', 'arrived', { timeout: slow(30_000) });
  await page.mouse.up();
  await atRest(server);
  expect(distance(await joints(server), POSE_A)).toBeLessThan(0.5);
});

test('G5 the keyboard cannot run a go-to, and the speed control has its limits', async ({ page, server }) => {
  await twoPointsAndEnable(page, server);
  await check(page, 'A', 'joint');
  const before = await joints(server);
  const run = page.getByTestId('goto-run');
  await run.focus();
  for (const key of ['Enter', 'Space', 'ArrowRight']) await page.keyboard.press(key);
  await page.keyboard.down('Space');
  await page.waitForTimeout(500);
  await page.keyboard.up('Space');
  await atRest(server);
  expect(distance(await joints(server), before)).toBeLessThan(0.05);
  const input = page.getByTestId('speed-slider').locator('input');
  console.log('SPEED', await input.getAttribute('min'), await input.getAttribute('max'));
  const min = Number(await input.getAttribute('min'));
  const max = Number(await input.getAttribute('max'));
  expect(min).toBeGreaterThan(0);
  expect(max).toBeLessThanOrEqual(100);
});

test('G6 changing the active tool frame: "frames differ", path buttons disabled (E44)', async ({ page, server }) => {
  await twoPointsAndEnable(page, server);
  await check(page, 'A', 'joint');
  await server.sim('select_frames', { user_index: 0, tool_index: 1 });
  await expect(pointRow(page, 'A').getByTestId('point-frames')).toBeVisible({ timeout: slow(10_000) });
  await expect(pointRow(page, 'A').getByTestId('point-plan-joint')).toBeDisabled();
  await expect(pointRow(page, 'A').getByTestId('point-plan-linear')).toBeDisabled();
  await expect(pointRow(page, 'A').getByTestId('point-plan-hint')).toBeVisible();
});

test('G7 a plan made before a frame change is refused at the start with the frames words (E44)', async ({ page, server }) => {
  await twoPointsAndEnable(page, server);
  await check(page, 'A', 'joint');
  const before = await joints(server);
  await server.sim('select_frames', { user_index: 0, tool_index: 1 });
  await page.waitForTimeout(500);
  const run = page.getByTestId('goto-run');
  if (await run.isEnabled()) {
    await pressButton(page, 'goto-run');
    await page.waitForTimeout(400);
    await page.mouse.up();
  }
  await atRest(server);
  expect(distance(await joints(server), before), 'the arm moved on a plan of other frames').toBeLessThan(0.05);
  await expect(page.getByTestId('goto-status')).toContainText(/active user or tool frame/);
});
