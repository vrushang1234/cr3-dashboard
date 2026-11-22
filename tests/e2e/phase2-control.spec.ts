import { expect, openLive, test, watch } from './fixtures.ts';
import { slow } from './slow.ts';
import {
  enableArm,
  receivedNames,
  settleControl,
  simSwitch,
  stateOf,
  stopButtonOnTop,
} from './helpers2.ts';

test('E20 enable and disable', async ({ page, server }) => {
  await openLive(page, server);
  await expect(stateOf(page)).toHaveAttribute('data-state', 'disabled');
  await expect(page.getByTestId('topbar-control')).toHaveAttribute('data-you-hold', 'true');
  await settleControl(page);
  await server.clearReceived();

  await page.getByTestId('enable').click();
  const text = page.getByTestId('confirm-enable');
  await expect(text).toBeVisible();
  await expect(text).toContainText('1.3 kg');
  await expect(text).toContainText('(0, 0, 60)');
  await page.getByTestId('confirm-dialog').getByRole('button', { name: 'Enable' }).click();
  await expect(stateOf(page)).toHaveAttribute('data-state', 'enabled_idle', { timeout: slow(10_000) });
  // The robot got exactly one EnableRobot, with the configured payload.
  const enables = (await server.received()).filter((c) => c.name === 'enablerobot');
  expect(enables.map((c) => c.text.replace(/\s/g, ''))).toEqual([
    'EnableRobot(1.300000,0.000000,0.000000,60.000000)',
  ]);
  expect((await server.snapshot()).enabled).toBe(true);

  await page.getByTestId('disable').click();
  await expect(stateOf(page)).toHaveAttribute('data-state', 'disabled', { timeout: slow(10_000) });
  expect((await server.snapshot()).enabled).toBe(false);
});

test('E21 Stop latches, and Clear Stop returns to enabled_idle', async ({ page, server }) => {
  await openLive(page, server);
  await enableArm(page);
  await page.getByTestId('stop-button').click();
  await expect(page.getByTestId('stop-status')).toHaveAttribute('data-phase', 'at_rest', {
    timeout: slow(5_000),
  });
  await expect(stateOf(page)).toHaveAttribute('data-state', 'stop_latched');
  // Rulings 9 and 14: Clear Stop, Enable, Disable, speed and payload follow the command table;
  // Power On and Clear Errors are disabled.
  await expect(page.getByTestId('enable')).toBeEnabled();
  await expect(page.getByTestId('disable')).toBeEnabled();
  for (const id of ['power-on', 'clear-errors']) {
    await expect(page.getByTestId(id), id).toBeDisabled();
  }
  // The speed setting and saving the payload are allowed as the command table says (ruling 14).
  await expect(page.getByTestId('payload-save')).toBeEnabled();
  await expect(page.getByTestId('speed-slider').locator('input')).toBeEnabled();
  await expect(page.getByTestId('clear-stop')).toBeEnabled();

  await page.getByTestId('clear-stop').click();
  await expect(stateOf(page)).toHaveAttribute('data-state', 'enabled_idle', { timeout: slow(5_000) });
  await expect(page.getByTestId('stop-status')).toHaveCount(0);
});

test('E22 Stop with drift and both ignore faults', async ({ page, server }) => {
  await openLive(page, server);
  await enableArm(page);
  await simSwitch(page, 'sim-drift');
  await simSwitch(page, 'sim-stop-ignored');
  await expect.poll(async () => (await server.snapshot()).joint_speeds_deg_s[0]).not.toBe(0);
  await server.clearReceived();

  await page.getByTestId('stop-button').click();
  // 4.0 s of escalation in the server (measured exactly in the Python tests) plus the redraw: exact
  // on a normal machine, scaled on a slow one.
  await expect(page.getByTestId('estop-overlay')).toBeVisible({ timeout: slow(5_000) });
  // The Stop button is still the element at its own centre, above the overlay.
  expect(await stopButtonOnTop(page)).toBe(true);
  await expect(page.getByTestId('stop-button')).toBeEnabled();
  // Each escalation command was sent once.
  const names = await receivedNames(server);
  expect(names.filter((n) => n === 'resetrobot')).toHaveLength(1);
  expect(names.filter((n) => n === 'disablerobot')).toHaveLength(1);
});

test('E23 two tabs: control, Stop and Take Over', async ({ page, server, context }) => {
  await openLive(page, server);
  await enableArm(page);
  const second = await context.newPage();
  await openLive(second, server);

  // The second tab sees who holds control and cannot command.
  const control = second.getByTestId('topbar-control');
  await expect(control).toContainText(/^Controlled by tab-/);
  await expect(control).toHaveAttribute('data-you-hold', 'false');
  for (const id of ['power-on', 'enable', 'disable', 'clear-errors']) {
    await expect(second.getByTestId(id), id).toBeDisabled();
  }
  await expect(second.getByTestId('control-hint')).toContainText('Another tab has control');
  await expect(second.getByTestId('lock-take-over')).toBeVisible();

  // Its Stop button works anyway.
  await second.getByTestId('stop-button').click();
  await expect(second.getByTestId('stop-status')).toHaveAttribute('data-phase', 'at_rest', {
    timeout: slow(5_000),
  });
  await expect(stateOf(second)).toHaveAttribute('data-state', 'stop_latched');
  await expect(stateOf(page)).toHaveAttribute('data-state', 'stop_latched');

  // Take Over moves control; the first tab's controls disable.
  await second.getByTestId('lock-take-over').click();
  await expect(control).toHaveText('You have control');
  await expect(control).toHaveAttribute('data-you-hold', 'true');
  await expect(page.getByTestId('topbar-control')).toContainText(/^Controlled by tab-/);
  await expect(page.getByTestId('topbar-control')).toHaveAttribute('data-you-hold', 'false');
  await expect(page.getByTestId('clear-stop')).toBeDisabled();
  for (const id of ['power-on', 'enable', 'disable', 'clear-errors']) {
    await expect(page.getByTestId(id), id).toBeDisabled();
  }
  await expect(second.getByTestId('clear-stop')).toBeEnabled();
  await second.close();
});

test('E24 the holding tab closes', async ({ page, server, context }) => {
  await openLive(page, server);
  await expect(page.getByTestId('topbar-control')).toHaveAttribute('data-you-hold', 'true');
  const second = await context.newPage();
  await openLive(second, server);
  await expect(second.getByTestId('topbar-control')).toContainText(/^Controlled by tab-/);

  await page.close();
  // The 5 s grace runs in the server from the moment it sees the tab's connection close (its log
  // showed exactly 5 s on a Windows CI runner where this check still missed 6 s: closing the page
  // and redrawing the other tab took the rest). So the 6 s here is exact on a normal machine and
  // scaled on a slow one; the grace itself is measured exactly in tests/integration/test_ws_lock.py.
  await expect(second.getByTestId('topbar-control')).toHaveText('Nobody has control', {
    timeout: slow(6_000),
  });
  await expect(second.getByTestId('lock-request')).toBeVisible();
  await expect(second.getByTestId('lock-request')).toBeEnabled();
});

test('E25 E-stop recovery from the page alone', async ({ page, server }) => {
  await openLive(page, server);
  await enableArm(page);
  await page.getByTestId('sim-estop-press').click();
  await expect(stateOf(page)).toHaveAttribute('data-state', 'error', { timeout: slow(10_000) });
  await expect(page.getByTestId('alarm-controller-116')).toBeVisible({ timeout: slow(10_000) });

  // Clear Errors fails while the button is pressed.
  await page.getByTestId('clear-errors').click();
  const operation = page.getByTestId('operation-status');
  await expect(operation).toHaveAttribute('data-result', 'failed', { timeout: slow(15_000) });
  await expect(operation).toHaveAttribute('data-code', 'alarm');
  await expect(stateOf(page)).toHaveAttribute('data-state', 'error');

  // Release it; then Clear Errors, Power On and Enable end in enabled_idle.
  await page.getByTestId('sim-estop-release').click();
  await expect(page.getByTestId('clear-errors')).toBeEnabled();
  await page.getByTestId('clear-errors').click();
  await expect(operation).toHaveAttribute('data-result', 'succeeded', { timeout: slow(15_000) });
  await expect(stateOf(page)).toHaveAttribute('data-state', 'powered_off', { timeout: slow(10_000) });
  await expect(page.getByTestId('power-on')).toBeEnabled();
  await page.getByTestId('power-on').click();
  await expect(stateOf(page)).toHaveAttribute('data-state', 'disabled', { timeout: slow(20_000) });
  await expect(page.getByTestId('enable')).toBeEnabled();
  await enableArm(page);
});

test('E26 external disable', async ({ page, server }) => {
  await openLive(page, server);
  await enableArm(page);
  await page.getByTestId('sim-external-disable').click();
  const banner = page.getByTestId('banner-external');
  await expect(banner).toBeVisible({ timeout: slow(10_000) });
  await expect(stateOf(page)).toHaveAttribute('data-state', 'external_control');

  await page.getByTestId('external-acknowledge').click();
  await expect(banner).toHaveCount(0, { timeout: slow(10_000) });
  // The arm is not enabled again by itself; Enable is needed.
  await expect(stateOf(page)).toHaveAttribute('data-state', 'disabled', { timeout: slow(10_000) });
  expect((await server.snapshot()).enabled).toBe(false);
  await expect(page.getByTestId('enable')).toBeEnabled();
  await enableArm(page);
});

test('E27 an enable confirmation left open for 31 s expires', async ({ page, server }) => {
  test.setTimeout(slow(60_000));
  const seen = watch(page);
  await openLive(page, server);
  await settleControl(page);
  await server.clearReceived();
  await page.getByTestId('enable').click();
  await expect(page.getByTestId('confirm-enable')).toBeVisible();
  const opened = performance.now();
  // The server's confirmation lives 30 s (session.md 7): wait it out, in real time.
  await expect
    .poll(() => performance.now() - opened, { timeout: slow(40_000), intervals: [500] })
    .toBeGreaterThan(31_000);
  // Rulings 152(a), 136(d), 138(c): a dialog whose action is no longer possible STAYS, its confirm
  // disabled, with the reason; only Cancel closes it. Nothing can be sent from it.
  const dialog = page.getByTestId('confirm-dialog');
  await expect(dialog.getByTestId('confirm-unavailable')).toHaveText(
    'The confirmation has expired. Cancel and ask again.',
    { timeout: slow(10_000) },
  );
  await expect(dialog.getByRole('button', { name: 'Enable' })).toBeDisabled();
  await expect(page.getByTestId('confirm-enable')).toBeVisible();
  await dialog.getByRole('button', { name: 'Cancel' }).click();
  await expect(page.getByTestId('confirm-enable')).toHaveCount(0);
  await expect(stateOf(page)).toHaveAttribute('data-state', 'disabled');
  // Nothing was re-sent: one request for the confirmation, none for the enable, no EnableRobot.
  const posts = seen.writes().filter((w) => /confirmations|\/enable/.test(w));
  expect(posts.filter((w) => w.includes('/confirmations'))).toHaveLength(1);
  expect(posts.filter((w) => w.includes('/enable'))).toHaveLength(0);
  expect((await receivedNames(server)).filter((n) => n === 'enablerobot')).toHaveLength(0);
  expect((await server.snapshot()).enabled).toBe(false);
});
