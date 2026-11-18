import { createServer, type Server } from 'node:http';
import { request as httpRequest } from 'node:http';
import { expect, openLive, pickPort, test, watch } from './fixtures.ts';
import { slow } from './slow.ts';
import { checkStopRegion, domState, everyKey, focusBody } from './helpers.ts';

test('E15 keys do nothing', async ({ page, server }) => {
  const seen = watch(page);
  await openLive(page, server);
  // Let the page settle: the first state, the first events.
  await expect(page.getByTestId('joint-1-angle')).toHaveAttribute('data-stale', 'false');
  await expect(page.getByTestId('health')).toHaveAttribute('data-stale', 'false');
  // The 3D model check changes by itself once the model has loaded.
  await expect(page.getByTestId('viewer-model-check')).toHaveAttribute('data-status', 'ok');
  await focusBody(page);
  const before = await domState(page);
  const requestsBefore = seen.requests.length;
  const controlBefore = seen.sent('/ws/control').filter((f) => f.data['type'] !== 'ping').length;
  const telemetryBefore = seen.sent('/ws/telemetry').length;

  for (const key of everyKey()) {
    await page.keyboard.press(key);
  }
  // Give the page time to react to anything it might have done.
  await page.waitForTimeout(500);
  expect(await domState(page)).toBe(before);
  expect(seen.requests.length, 'requests after the key presses').toBe(requestsBefore);
  expect(seen.writes()).toEqual([]);
  expect(seen.sent('/ws/control').filter((f) => f.data['type'] !== 'ping')).toHaveLength(
    controlBefore,
  );
  expect(seen.sent('/ws/telemetry')).toHaveLength(telemetryBefore);
});

test('E16 the Stop region', async ({ page, server }) => {
  await openLive(page, server);
  await checkStopRegion(page, [
    [1280, 720],
    [1920, 1080],
  ]);
});

test('E19 a page from another origin gets nothing', async ({ page, server }) => {
  const otherPort = await pickPort();
  const other: Server = createServer((_req, res) => {
    res.setHeader('Content-Type', 'text/html');
    res.end('<!doctype html><title>other origin</title><p>other</p>');
  });
  await new Promise<void>((r) => other.listen(otherPort, '127.0.0.1', r));
  try {
    const statuses: { url: string; status: number }[] = [];
    page.on('response', (response) => {
      statuses.push({ url: response.url(), status: response.status() });
    });
    await page.goto(`http://127.0.0.1:${String(otherPort)}/`);
    const target = `127.0.0.1:${String(server.port)}`;
    const outcome = await page.evaluate(async ({ host, limitMs }) => {
      const fetched = await fetch(`http://${host}/api/v1/bootstrap`).then(
        (r) => `answered ${String(r.status)}`,
        () => 'blocked',
      );
      const socket = await new Promise<string>((resolve) => {
        const ws = new WebSocket(`ws://${host}/ws/telemetry`);
        ws.onopen = () => {
          ws.close();
          resolve('opened');
        };
        ws.onerror = () => {
          resolve('refused');
        };
        ws.onmessage = () => {
          resolve('message');
        };
        setTimeout(() => {
          resolve('timeout');
        }, limitMs);
      });
      return { fetched, socket };
    }, { host: target, limitMs: slow(5_000) });
    expect(outcome.fetched, 'the cross-origin fetch of /api/v1/bootstrap').toBe('blocked');
    expect(outcome.socket, 'the cross-origin /ws/telemetry').toBe('refused');
    const apiAnswer = statuses.find((s) => s.url.endsWith('/api/v1/bootstrap'));
    if (apiAnswer !== undefined) expect(apiAnswer.status).toBe(403);

    // The same two requests as the browser sent them (Origin of the other page), seen at the
    // wire: both are 403.
    const origin = `http://127.0.0.1:${String(otherPort)}`;
    const token = await server.token();
    const get = await rawRequest(server.port, '/api/v1/bootstrap', {
      Origin: origin,
      'Sec-Fetch-Site': 'cross-site',
      'X-CR3-Token': token,
    });
    expect(get).toBe(403);
    const upgrade = await rawRequest(server.port, '/ws/telemetry', {
      Origin: origin,
      Connection: 'Upgrade',
      Upgrade: 'websocket',
      'Sec-WebSocket-Version': '13',
      'Sec-WebSocket-Key': 'dGhlIHNhbXBsZSBub25jZQ==',
    });
    expect(upgrade).toBe(403);
  } finally {
    await new Promise<void>((r) => other.close(() => r()));
  }
});

function rawRequest(port: number, path: string, headers: Record<string, string>): Promise<number> {
  return new Promise((resolve, reject) => {
    const req = httpRequest({ host: '127.0.0.1', port, path, method: 'GET', headers }, (res) => {
      res.resume();
      resolve(res.statusCode ?? 0);
    });
    req.on('error', reject);
    req.end();
  });
}
