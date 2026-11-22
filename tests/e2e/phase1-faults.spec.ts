import { expect, openLive, test, watch, type SimServer } from './fixtures.ts';
import { attachPageState, showPlots } from './helpers2.ts';
import { bound, slow } from './slow.ts';
import type { Page } from '@playwright/test';

test('E05 feedback connection dropped and the port closed', async ({ page, server }, testInfo) => {
  const seen = watch(page);
  try {
    await e05(page, server);
  } catch (error) {
    // A failure of this test was seen three times in the wave of T7.12 to T7.16 (in `showPlots`) and
    // never alone: the state of the page is what a later look needs (ruling 164(b)).
    await attachPageState(page, testInfo, seen);
    throw error;
  }
});

async function e05(page: Page, server: SimServer): Promise<void> {
  await openLive(page, server);
  await expect(page.getByTestId('joint-1-angle')).toHaveAttribute('data-stale', 'false');
  // Plots are fed only while their panel is on screen: scroll to it, as a person would.
  await showPlots(page);
  const gaps = async (): Promise<number> =>
    Number(await page.getByTestId('plot-angle').getAttribute('data-gaps'));
  // The 3D model loads on CPU-rendered WebGL and can stall the page for longer than the stale
  // limit (a return from stale draws a gap, M3 section on the plots panel), so wait for it and
  // count the outage's gaps from here.
  await expect(page.getByTestId('viewer-model-check')).toHaveAttribute('data-status', 'ok');
  const gapsBefore = await gaps();

  await server.sim('set_listening', { port: 'feedback', listening: false });
  await server.sim('drop_connections', { port: 'feedback' });
  // Within 1 s: stale readouts, the stale badge, state disconnected with the status-packets text.
  await expect(page.getByTestId('joint-1-angle')).toHaveAttribute('data-stale', 'true', {
    timeout: bound(1_000),
  });
  await expect(page.getByTestId('tcp-x')).toHaveAttribute('data-stale', 'true', { timeout: bound(1_000) });
  await expect(page.getByTestId('viewer-stale')).toBeVisible({ timeout: bound(1_000) });
  await expect(page.getByTestId('topbar-state')).toHaveAttribute('data-state', 'disconnected', {
    timeout: bound(1_000),
  });
  // M3 E05 names "the status-packets message", but a dropped connection on a closed port is the
  // link reason `closed_by_robot` or `refused` of core.md 4.2; the status-packets text
  // (`stream_stalled`) is for a stream that goes silent on an open connection (see the report).
  await expect(page.getByTestId('topbar-message')).toHaveText(
    /The robot closed the connection on port \d+|refused a connection on port \d+|Status packets from the robot stopped/,
    { timeout: bound(1_000) },
  );

  // After listening again everything recovers within 5 s and the plots show one more gap.
  await server.sim('set_listening', { port: 'feedback', listening: true });
  await expect(page.getByTestId('topbar-state')).toHaveAttribute('data-state', 'disabled', {
    timeout: bound(5_000),
  });
  await expect(page.getByTestId('joint-1-angle')).toHaveAttribute('data-stale', 'false', {
    timeout: bound(5_000),
  });
  await expect(page.getByTestId('viewer-stale')).toHaveCount(0);
  // M3 E05: "one more gap". Every return from stale, every gap_before and every break in
  // first_packet_seq draws one, so a page or server that is itself stalled for longer than the
  // stale limit during the five seconds draws more; the outage must draw at least one.
  await expect.poll(gaps, { timeout: bound(5_000) }).toBeGreaterThanOrEqual(gapsBefore + 1);
  // On a machine that is not starved (not a shared CI runner) one outage draws exactly one gap.
  if (process.env['CI'] === undefined) expect(await gaps()).toBe(gapsBefore + 1);
}

test('E06 the robot leaves TCP mode, in both forms', async ({ page, server }) => {
  await openLive(page, server);
  const state = page.getByTestId('topbar-state');
  const banner = page.getByTestId('banner-robot');

  // Form 1: the dashboard connection is accepted and closed at once.
  await server.fault('tcp_mode', 'close_on_connect');
  await server.sim('drop_connections', { port: 'dashboard' });
  await expect(state).toHaveAttribute('data-state', 'not_in_tcp_mode', { timeout: slow(10_000) });
  await expect(banner).toContainText('DobotStudio Pro');
  await server.fault('tcp_mode', 'none');
  await expect(state).toHaveAttribute('data-state', 'disabled', { timeout: bound(5_000) });
  await expect(banner).toHaveCount(0);

  // Form 2: every command is answered with the "not tcp mode" error on the open connection.
  await server.fault('tcp_mode', 'error_reply');
  await expect(state).toHaveAttribute('data-state', 'not_in_tcp_mode', { timeout: slow(10_000) });
  await expect(banner).toContainText('DobotStudio Pro');
  await server.fault('tcp_mode', 'none');
  await expect(state).toHaveAttribute('data-state', 'disabled', { timeout: bound(5_000) });
  await expect(banner).toHaveCount(0);
});

test('E07 alarms', async ({ page, server }) => {
  await openLive(page, server);
  await server.sim('set_alarms', { controller: [17], servo: { '3': [10] } });
  const refresh = page.getByTestId('alarm-refresh');
  // The list is refreshed on a timer; pressing Refresh asks for it at once.
  await expect(async () => {
    await refresh.click();
    await expect(page.getByTestId('alarm-controller-17')).toBeVisible({ timeout: slow(1_000) });
  }).toPass({ timeout: slow(15_000) });
  const servo = page.getByTestId('alarm-servo-10');
  await expect(servo).toBeVisible();
  await expect(servo).toContainText(/J3|joint 3/i);
  await expect(page.getByTestId('alarm-controller-17')).not.toHaveText('');
  await expect(page.getByTestId('alarm-list')).toHaveAttribute('data-count', '2');
  await expect(page.getByTestId('topbar-state')).toHaveAttribute('data-state', 'error', {
    timeout: slow(5_000),
  });

  await server.sim('set_alarms', { controller: [], servo: {} });
  await expect(async () => {
    await refresh.click();
    await expect(page.getByTestId('alarm-list')).toHaveAttribute('data-count', '0', {
      timeout: slow(1_000),
    });
  }).toPass({ timeout: slow(15_000) });
  await expect(page.getByTestId('alarm-list')).toContainText('No alarms.');
  await expect(page.getByTestId('topbar-state')).toHaveAttribute('data-state', 'disabled', {
    timeout: slow(5_000),
  });
});
