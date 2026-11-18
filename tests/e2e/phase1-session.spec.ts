import { expect, openLive, test, watch } from './fixtures.ts';
import { slow } from './slow.ts';

test('E11 the server is killed and restarted', async ({ page, server }) => {
  const seen = watch(page);
  await openLive(page, server);
  // One write before the outage, so "not re-sent" has something to be compared with.
  await page.getByTestId('diagnostics-save').click();
  await expect(page.getByTestId('diagnostics-path')).toBeVisible();
  const writesBefore = seen.writes();
  expect(writesBefore).toHaveLength(1);

  await server.kill();
  await expect(page.getByTestId('banner-connection')).toBeVisible({ timeout: slow(10_000) });

  await server.start();
  // Either the page shows the "server restarted" refusal (then Reload is pressed) or it reloaded
  // itself; either way it ends live.
  await expect
    .poll(
      async () => {
        if ((await page.getByTestId('refusal').count()) > 0) {
          const kind = await page.getByTestId('refusal').getAttribute('data-kind');
          if (kind !== 'server_restarted') return `refusal ${String(kind)}`;
          await page.getByTestId('refusal-reload').click();
          return 'reloading';
        }
        return (await page.getByTestId('app').getAttribute('data-phase')) ?? 'none';
      },
      { timeout: slow(30_000), intervals: [250] },
    )
    .toBe('live');
  await expect(page.getByTestId('topbar-state')).toHaveAttribute('data-state', 'disabled');
  // No POST, PUT or DELETE was sent again by the page.
  expect(seen.writes()).toEqual(writesBefore);
});

test('E12 build mismatch refuses the page', async ({ page, server }) => {
  const seen = watch(page);
  await page.route('**/api/v1/bootstrap', (route) =>
    route.fulfill({
      status: 409,
      contentType: 'application/json',
      body: JSON.stringify({
        error: {
          code: 'build_mismatch',
          message: 'The page is from another build.',
          robot_id: null,
          details: {},
        },
      }),
    }),
  );
  await page.goto(server.url);
  await expect(page.getByTestId('refusal')).toHaveAttribute('data-kind', 'build_mismatch');
  // Both sockets are closed (or were never opened) and none is opened within 5 s.
  const opened = (): number => seen.sockets.length;
  const count = opened();
  await page.waitForTimeout(5_000);
  expect(opened()).toBe(count);
  for (const socket of seen.sockets) expect(socket.isClosed(), socket.url()).toBe(true);
});

test('E13 the telemetry socket is broken and restored', async ({ page, server }) => {
  let broken = false;
  const live: { close: () => void }[] = [];
  await page.routeWebSocket('**/ws/telemetry', (ws) => {
    if (broken) {
      void ws.close({ code: 1011, reason: 'test: socket broken' });
      return;
    }
    const upstream = ws.connectToServer();
    live.push({
      close: () => {
        void ws.close({ code: 1011, reason: 'test: socket broken' });
        void upstream.close();
      },
    });
  });
  await openLive(page, server);
  await expect(page.getByTestId('log-entry').first()).toBeVisible();

  broken = true;
  for (const socket of live.splice(0)) socket.close();
  await expect(page.getByTestId('banner-connection')).toBeVisible({ timeout: slow(5_000) });
  // Events happen while the page cannot hear them.
  await server.sim('set_alarms', { controller: [17], servo: {} });
  await server.sim('set_alarms', { controller: [], servo: {} });
  await server.sim('drop_connections', { port: 'feedback' });
  await expect.poll(async () => (await server.api('GET', '/robots/cr3/state')).status).toBe(200);

  broken = false;
  await expect(page.getByTestId('banner-connection')).toHaveCount(0, { timeout: slow(10_000) });
  await expect(page.getByTestId('app')).toHaveAttribute('data-phase', 'live');
  // The log covers the outage: sequence numbers are contiguous, none twice.
  await expect
    .poll(
      async () => {
        const seqs = (
          await page.getByTestId('log-entry').evaluateAll((els) => els.map((e) => e.getAttribute('data-seq')))
        ).map(Number);
        const sorted = [...seqs].sort((a, b) => a - b);
        const unique = new Set(sorted);
        const duplicates = sorted.length - unique.size;
        let missing = 0;
        for (let i = 1; i < sorted.length; i += 1) {
          missing += (sorted[i] as number) - (sorted[i - 1] as number) > 1 ? 1 : 0;
        }
        return { duplicates, missing, count: sorted.length > 5 };
      },
      { timeout: slow(10_000) },
    )
    .toEqual({ duplicates: 0, missing: 0, count: true });
});

test('E14 a second tab', async ({ page, server, context }) => {
  await server.sim('set_joints', { joints_deg: [5, -15, 25, -35, 45, 55] });
  await openLive(page, server);
  const second = await context.newPage();
  await openLive(second, server);
  for (let n = 1; n <= 6; n += 1) {
    const id = `joint-${String(n)}-angle`;
    await expect
      .poll(async () => {
        const a = await page.getByTestId(id).getAttribute('data-value');
        const b = await second.getByTestId(id).getAttribute('data-value');
        return a !== null && a === b;
      })
      .toBe(true);
  }
  await expect(page.getByTestId('topbar-state')).toHaveAttribute('data-state', 'disabled');
  await expect(second.getByTestId('topbar-state')).toHaveAttribute('data-state', 'disabled');

  await second.close();
  // The first tab is undisturbed: still live, connected and fresh a moment later.
  await page.waitForTimeout(1_500);
  await expect(page.getByTestId('app')).toHaveAttribute('data-phase', 'live');
  await expect(page.getByTestId('topbar-server')).toHaveAttribute('data-state', 'open');
  await expect(page.getByTestId('joint-1-angle')).toHaveAttribute('data-stale', 'false');
  await expect(page.getByTestId('banner-connection')).toHaveCount(0);
});
