import { dataValue, expect, openLive, test, watch } from './fixtures.ts';
import { inWindow, showPlots } from './helpers2.ts';
import { slow } from './slow.ts';

// The plots and the 3D view must both be on screen while the budget is measured: the window is
// tall enough for part of each (the status panel now sits between them, ruling 100 N4; the Points
// and Gripper row of Phase 4 made the page taller still), and the test scrolls so that both are in
// view and checks it.
test.use({ viewport: { width: 1280, height: 3200 } });

test('E18 rendering budget under 4x CPU throttling @gpu', async ({ page, server, context }) => {
  test.setTimeout(slow(90_000));
  const seen = watch(page);
  await openLive(page, server);
  await expect(page.getByTestId('viewer-model-check')).not.toHaveAttribute('data-error-mm', '');
  await server.sim('demo_motion', { enabled: true });
  await page.getByTestId('record-start').click();
  await expect(page.getByTestId('record-status')).toHaveAttribute('data-status', 'recording');
  await expect.poll(() => dataValue(page, 'joint-1-angle')).not.toBe(0);

  // The ping frames come every 100 ms only while a self-test runs (api.md 6.3: otherwise every
  // 1000 ms), so the 250 ms bound is measured during one that covers the 20 s window.
  expect((await server.api('POST', '/selftest', { duration_s: 30 })).status).toBe(202);
  await expect(page.getByTestId('selftest-progress')).toHaveAttribute('data-running', 'true');
  await page.waitForTimeout(1_500);
  // The clicks above scroll the page; bring the plots back in, with the 3D view still in view.
  await showPlots(page, 'end');
  expect(await inWindow(page, 'panel-viewer'), 'the 3D view is in the window').toBe(true);
  const session = await context.newCDPSession(page);
  await session.send('Emulation.setCPUThrottlingRate', { rate: 4 });
  const mark = performance.now();
  try {
    await expect
      .poll(() => performance.now() - mark, { timeout: slow(30_000), intervals: [250] })
      .toBeGreaterThan(20_000);
  } finally {
    await session.send('Emulation.setCPUThrottlingRate', { rate: 1 });
  }

  const pings = seen
    .sent('/ws/control')
    .filter((f) => f.data['type'] === 'ping' && f.t >= mark)
    .map((f) => f.t);
  expect(pings.length, 'pings sent during the 20 s').toBeGreaterThan(100);
  let largest = 0;
  for (let i = 1; i < pings.length; i += 1) {
    largest = Math.max(largest, (pings[i] as number) - (pings[i - 1] as number));
  }
  expect(largest, 'largest gap between ping frames (ms)').toBeLessThanOrEqual(250);
  const gapBatches = seen
    .frames('/ws/telemetry')
    .filter((f) => f.data['type'] === 'plot' && f.t >= mark && f.data['gap_before'] === true);
  expect(gapBatches, 'plot batches that arrived with gap_before').toHaveLength(0);

  await page.getByTestId('record-stop').click();
  await expect(page.getByTestId('record-status')).toHaveAttribute('data-status', 'idle');
});
