import { execFileSync } from 'node:child_process';
import { existsSync } from 'node:fs';
import { expect, test, watch } from './fixtures.ts';
import { inWindow, showPlots, stateOf } from './helpers2.ts';
import {
  countSent,
  hold,
  joints,
  motionSent,
  motionStates,
  press,
  readyToMove,
  recordStates,
  release,
  settled,
  statesSeen,
} from './motion-helpers.ts';
import { bound, slow } from './slow.ts';
import { readZip } from './zip.ts';

test.use({ serverConfig: 'config-motion.yaml', viewport: { width: 1280, height: 2400 } });

test('E38 4x CPU throttling, a 10 s jog with plots and the 3D view visible', async ({
  page,
  server,
  context,
}) => {
  test.setTimeout(slow(120_000));
  const seen = watch(page);
  await readyToMove(page, server, [-110, 2.88, 68.33, 16.65, -96.55, 78.71]);
  await expect(page.getByTestId('viewer-model-check')).toHaveAttribute('data-status', 'ok', {
    timeout: slow(30_000),
  });
  // The plots and the 3D view both in the window (the window is tall enough for part of each).
  await showPlots(page, 'end');
  expect(await inWindow(page, 'panel-viewer'), 'the 3D view is in the window').toBe(true);
  // Press the jog button where it is now (the page scrolls to it), then bring the plots back.
  const start = (await joints(server))[0] as number;
  const session = await context.newCDPSession(page);
  await session.send('Emulation.setCPUThrottlingRate', { rate: 4 });
  const mark = performance.now();
  try {
    await press(page, 'jog-j1-plus');
    await showPlots(page, 'end');
    await expect
      .poll(() => performance.now() - mark, { timeout: slow(30_000), intervals: [250] })
      .toBeGreaterThan(10_000);
    // Still held, still moving, plots still fed.
    expect(await inWindow(page, 'plot-angle')).toBe(true);
    expect(await inWindow(page, 'panel-viewer')).toBe(true);
    await release(page);
  } finally {
    await session.send('Emulation.setCPUThrottlingRate', { rate: 1 });
  }
  const frames = motionSent(seen);
  const beats = frames.filter((f) => f.type === 'motion_heartbeat').map((f) => f.t);
  expect(beats.length, 'heartbeats in a 10 s hold').toBeGreaterThan(70);
  let largest = 0;
  for (let i = 1; i < beats.length; i += 1) {
    largest = Math.max(largest, (beats[i] as number) - (beats[i - 1] as number));
  }
  console.log(`E38 ${String(beats.length)} heartbeats, largest gap ${largest.toFixed(1)} ms`);
  expect(largest, 'largest gap between heartbeats (ms)').toBeLessThanOrEqual(bound(250));
  await expect(page.getByTestId('motion-status')).toHaveAttribute('data-end-reason', 'released', {
    timeout: slow(10_000),
  });
  const ends = motionStates(seen).filter((s) => s.status === 'ended');
  expect(ends.map((e) => e.end_reason)).toEqual(['released']);
  await settled(page, server);
  expect((await joints(server))[0] as number).toBeGreaterThan(start + 5);
  expect(countSent(seen, 'motion_stop')).toBe(1);
  expect((await server.snapshot()).last_servoj_outcome).toBe('accepted');
});

/**
 * E40, the soak: jog back and forth. Not part of the normal run (it takes 10 minutes): set
 * CR3_E2E_SOAK=1; CR3_E2E_SOAK_S shortens it.
 */
test('E40 jog back and forth for ten minutes @slow', async ({ page, server }) => {
  test.skip(process.env['CR3_E2E_SOAK'] !== '1', 'the 10 minute soak runs only with CR3_E2E_SOAK=1');
  const seconds = Number(process.env['CR3_E2E_SOAK_S'] ?? '600');
  test.setTimeout(slow((seconds + 120) * 1000));
  const seen = watch(page);
  await readyToMove(page, server, [-20, 2.88, 68.33, 16.65, -96.55, 78.71]);
  await recordStates(page);
  const rss = (): number | null => {
    const pid = server.pid;
    if (pid === undefined || process.platform === 'win32') return null;
    try {
      // The server is the python child of the process that was started; take the largest RSS of its tree.
      const out = execFileSync('ps', ['-o', 'rss=', '--ppid', String(pid), '-p', String(pid)], {
        encoding: 'utf-8',
      });
      return Math.max(...out.split('\n').filter((l) => l.trim() !== '').map((l) => Number(l)));
    } catch {
      return null;
    }
  };
  const rssStart = rss();
  const t0 = performance.now();
  let rssMax = rssStart ?? 0;
  while (performance.now() - t0 < seconds * 1000) {
    await hold(page, 'jog-j1-plus', 2_000);
    await hold(page, 'jog-j1-minus', 2_000);
    rssMax = Math.max(rssMax, rss() ?? 0);
  }
  await settled(page, server);
  const states = await statesSeen(page);
  expect(states.filter((s) => s !== 'enabled_idle' && s !== 'streaming' && s !== 'stopping')).toEqual([]);
  expect(motionStates(seen).filter((s) => s.status === 'refused')).toEqual([]);
  expect(
    motionStates(seen)
      .filter((s) => s.status === 'ended')
      .map((s) => s.end_reason),
  ).not.toContain('fault');
  await expect(stateOf(page)).toHaveAttribute('data-state', 'enabled_idle');
  if (rssStart !== null) {
    const growthMb = (rssMax - rssStart) / 1024;
    console.log(`E40 server memory growth ${growthMb.toFixed(1)} MB`);
    expect(growthMb, 'server memory growth (MB)').toBeLessThanOrEqual(20);
  }
  // The loop's longest interval, from the diagnostics bundle (motion_health.json).
  await page.getByTestId('diagnostics-save').scrollIntoViewIfNeeded();
  await page.getByTestId('diagnostics-save').click();
  const path = (await page.getByTestId('diagnostics-path').textContent()) ?? '';
  expect(existsSync(path), path).toBe(true);
  const health = readZip(path).get('robots/cr3/motion_health.json');
  expect(health, 'motion_health.json in the bundle').toBeDefined();
  const text = (health as Buffer).toString('utf-8');
  const found = /"max_interval_s":\s*([0-9.eE+-]+)/.exec(text);
  expect(found, text.slice(0, 400)).not.toBeNull();
  const maxMs = Number(found?.[1]) * 1000;
  console.log(`E40 loop interval maximum ${maxMs.toFixed(1)} ms`);
  expect(maxMs, 'loop interval maximum (ms)').toBeLessThanOrEqual(45);
});
