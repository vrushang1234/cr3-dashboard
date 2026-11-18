import type { Page } from '@playwright/test';
import { dataValue, expect, openLive, test, watch } from './fixtures.ts';
import { showPlots } from './helpers2.ts';
import { bound, slow } from './slow.ts';

test('E01 open the page', async ({ page, server }) => {
  const seen = watch(page);
  await page.goto(server.url);
  await expect(page.getByTestId('app')).toHaveAttribute('data-phase', 'live', { timeout: bound(5_000) });
  await expect(page.getByTestId('topbar-state')).toHaveAttribute('data-state', 'disabled');
  await expect(page.getByTestId('topbar-sim')).toBeVisible();
  // Let the sockets settle, then look at what the page did.
  await expect(page.getByTestId('topbar-server')).toHaveAttribute('data-state', 'open');
  expect(seen.consoleErrors).toEqual([]);
  const hosts = new Set(
    [...seen.requests.map((r) => r.url()), ...seen.sockets.map((s) => s.url())]
      .filter((u) => !u.startsWith('data:') && !u.startsWith('blob:'))
      .map((u) => new URL(u).host),
  );
  expect([...hosts]).toEqual([`127.0.0.1:${String(server.port)}`]);
});

test('E02 values equal the fake robot snapshot', async ({ page, server }) => {
  await server.sim('set_joints', { joints_deg: [10, -20, 30, -40, 50, 60] });
  await openLive(page, server);
  const snapshot = await server.snapshot();
  const joints = snapshot.joints_deg;
  expect(joints).toHaveLength(6);
  for (let n = 1; n <= 6; n += 1) {
    await expect
      .poll(() => dataValue(page, `joint-${String(n)}-angle`), { message: `joint ${String(n)}` })
      .toBeCloseTo(joints[n - 1] as number, 2);
    await expect(page.getByTestId(`joint-${String(n)}-angle`)).toHaveAttribute(
      'data-stale',
      'false',
    );
  }
  const names = ['x', 'y', 'z', 'rx', 'ry', 'rz'];
  for (const [i, name] of names.entries()) {
    const expected = snapshot.tool_pose[i] as number;
    await expect
      .poll(() => dataValue(page, `tcp-${name}`), { message: `tcp-${name}` })
      .toBeCloseTo(expected, 2);
  }
});

const PLOT_IDS = ['plot-angle', 'plot-speed', 'plot-current', 'plot-temperature'];

async function plotCounts(page: Page): Promise<{ samples: number; gaps: number }[]> {
  const out: { samples: number; gaps: number }[] = [];
  for (const id of PLOT_IDS) {
    const plot = page.getByTestId(id);
    out.push({
      samples: Number(await plot.getAttribute('data-samples')),
      gaps: Number(await plot.getAttribute('data-gaps')),
    });
  }
  return out;
}

async function allJoints(page: Page): Promise<number[]> {
  return Promise.all([1, 2, 3, 4, 5, 6].map((n) => dataValue(page, `joint-${String(n)}-angle`)));
}

test('E03 demo motion on @gpu', async ({ page, server }) => {
  await openLive(page, server);
  const before = await allJoints(page);
  // The 3D model has loaded when the model check has a number.
  await expect(page.getByTestId('viewer-model-check')).not.toHaveAttribute('data-error-mm', '');
  await server.sim('demo_motion', { enabled: true });
  // Within 3 s the joint values change.
  await expect
    .poll(async () => (await allJoints(page)).some((v, i) => Math.abs(v - (before[i] as number)) > 0.001), {
      timeout: bound(3_000),
    })
    .toBe(true);
  // Each plot takes every packet the robot sent over the 4 s window (about 125 a second on an
  // idle machine; a loaded one sends fewer, so the robot's own count is the reference), no gap.
  const canvas = page.getByTestId('panel-viewer').locator('canvas').first();
  const shotA = await canvas.screenshot();
  // Plots are fed only while their panel is on screen (M3 section 4.3): scroll to it, as a person
  // would, after the screenshot (which scrolls to the 3D view) and before counting.
  await showPlots(page);
  const start = await plotCounts(page);
  const sentStart = (await server.snapshot()).packets_sent_total;
  const t0 = performance.now();
  await expect
    .poll(() => performance.now() - t0, { timeout: slow(8_000), intervals: [100] })
    .toBeGreaterThan(4_000);
  const end = await plotCounts(page);
  const sent = (await server.snapshot()).packets_sent_total - sentStart;
  const shotB = await canvas.screenshot();
  for (const [i, id] of PLOT_IDS.entries()) {
    const samples =
      (end[i] as { samples: number }).samples - (start[i] as { samples: number }).samples;
    console.log(`E03 ${id}: ${String(samples)} samples, robot sent ${String(sent)}`);
    expect(samples, `${id} samples against packets sent`).toBeGreaterThanOrEqual(sent - 25);
    expect(samples, `${id} samples against packets sent`).toBeLessThanOrEqual(sent + 25);
    // No gap during the window. A gap can still be drawn once before it while the 3D model loads
    // on CPU-rendered WebGL (the main thread stalls past stale_after_ms); see the report.
    expect((end[i] as { gaps: number }).gaps, `${id} gaps`).toBe((start[i] as { gaps: number }).gaps);
  }
  expect(shotA.equals(shotB), 'the 3D canvas changed between two screenshots').toBe(false);
  await expect(page.getByTestId('viewer-model-check')).toHaveAttribute('data-status', 'ok');
});

test('E04 a feedback pause leaves nothing stale', async ({ page, server }) => {
  await openLive(page, server);
  const backlog = async (): Promise<number> =>
    Number(await page.getByTestId('health').getAttribute('data-backlog-events'));
  const before = await backlog();
  await server.fault('feedback_pause_s', 0.15);
  // core.md 4.3 step 6: a read cycle with three or more packets counts one backlog event. The
  // pause's burst counts one; on a starved machine the reader also falls behind by itself and
  // counts more, so the page must show at least one. That the burst counts exactly one is proven
  // against the fake robot in tests/integration/test_core_feedback.py.
  await expect.poll(backlog, { timeout: slow(5_000) }).toBeGreaterThanOrEqual(before + 1);
  // Nothing stays stale: every readout and the top bar carry data-stale="false".
  await expect
    .poll(
      () =>
        page.evaluate(
          () =>
            [...document.querySelectorAll('[data-stale]')].filter(
              (e) => e.getAttribute('data-stale') !== 'false',
            ).length,
        ),
      { timeout: slow(3_000) },
    )
    .toBe(0);
  await expect(page.getByTestId('viewer-stale')).toHaveCount(0);
  // And it stays that way.
  await expect(page.getByTestId('joint-1-angle')).toHaveAttribute('data-stale', 'false');
  expect(await backlog()).toBeGreaterThanOrEqual(before + 1);
});
