import { createServer, type Server, type Socket } from 'node:net';
import {
  FIRST_PORT,
  MAX_START_TRIES,
  MAX_WORKERS,
  currentParallelIndex,
  PORT_COUNT,
  SLICE_SIZE,
  nextInSlice,
  pickPortInSlice,
  portIsFree,
  sliceFor,
} from './ports.ts';
import { SimServer } from './fixtures.ts';
import { mkdtempSync } from 'node:fs';
import { tmpdir } from 'node:os';
import { join } from 'node:path';
import { removeFolder } from './processes.ts';
import { expect, test } from '@playwright/test';

/**
 * The helper that gives each worker its own ports (ruling 166(a)). Pure tests: no server, no
 * browser.
 *
 * Proven by breaking the product: `sliceFor` in `ports.ts` made to ignore the worker index (the
 * first port is `FIRST_PORT` for every index) fails P1 (two workers share ports); `nextInSlice`
 * made to return the same port fails P3 (a taken port is not skipped).
 */
test.describe('browser suite ports', () => {
  test('P1 two workers never get the same port: slices are disjoint and inside the range', async () => {
    const seen = new Map<number, number>();
    for (let worker = 0; worker < MAX_WORKERS; worker += 1) {
      const slice = sliceFor(worker);
      expect(slice.count).toBe(SLICE_SIZE);
      for (let k = 0; k < slice.count; k += 1) {
        const port = slice.first + k;
        expect(port).toBeGreaterThanOrEqual(FIRST_PORT);
        expect(port).toBeLessThan(FIRST_PORT + PORT_COUNT);
        expect(
          seen.has(port),
          `port ${String(port)} in the slices of workers ${String(seen.get(port))} and ${String(worker)}`,
        ).toBe(false);
        seen.set(port, worker);
      }
    }
    expect(seen.size).toBe(MAX_WORKERS * SLICE_SIZE);
    expect(MAX_WORKERS).toBe(5);
    // Whatever the random start, a picked port lies in its own worker's slice only.
    for (let worker = 0; worker < MAX_WORKERS; worker += 1) {
      for (const r of [0, 0.3, 0.999999]) {
        const port = await pickPortInSlice(
          sliceFor(worker),
          () => Promise.resolve(true),
          () => r,
        );
        expect(seen.get(port)).toBe(worker);
      }
    }
  });

  test('P2 beyond the workers the range allows the failure says so', () => {
    expect(() => sliceFor(MAX_WORKERS)).toThrow(/allow 5 workers.*--workers=5 at most/);
    expect(() => sliceFor(-1)).toThrow(/no slice/);
  });

  test('P3 a taken port is skipped, wrapping round the slice', async () => {
    const slice = sliceFor(1);
    const taken = new Set([slice.first + 19, slice.first]);
    const port = await pickPortInSlice(
      slice,
      (p) => Promise.resolve(!taken.has(p)),
      () => 0.999,
    );
    expect(port).toBe(slice.first + 1);
    expect(nextInSlice(slice, slice.first + 19)).toBe(slice.first);
  });

  test('P4 a really taken port is skipped; a full slice is reported', async () => {
    const slice = sliceFor(4);
    const holders: Server[] = [];
    try {
      const start = slice.first + 7;
      const holder = createServer();
      await new Promise<void>((r) => holder.listen(start, '127.0.0.1', r));
      holders.push(holder);
      expect(await portIsFree(start)).toBe(false);
      const next = await pickPortInSlice(slice, undefined, () => 7 / slice.count);
      expect(next).toBe(start + 1);
      await expect(pickPortInSlice(slice, () => Promise.resolve(false))).rejects.toThrow(
        /no free port in this worker's slice/,
      );
    } finally {
      await release(holders);
    }
  });

  test('P5 the bound on start attempts is stated and fits the slice', () => {
    expect(MAX_START_TRIES).toBe(5);
    expect(MAX_START_TRIES).toBeLessThanOrEqual(SLICE_SIZE);
  });

  // The start's health probe connects to a holder, which never answers: those sockets are ended
  // with the holders, or `close` would wait for them.
  const sockets = new Set<Socket>();
  async function release(holders: Server[]): Promise<void> {
    for (const socket of sockets) socket.destroy();
    sockets.clear();
    for (const holder of holders) await new Promise((r) => holder.close(r));
  }

  async function hold(ports: number[]): Promise<Server[]> {
    const holders: Server[] = [];
    for (const port of ports) {
      const holder = createServer((socket) => {
        sockets.add(socket);
        socket.on('error', () => undefined);
      });
      await new Promise<void>((r) => holder.listen(port, '127.0.0.1', r));
      holders.push(holder);
    }
    return holders;
  }

  test('P6 a server whose port is taken moves to the next port of the slice and says so', async ({}, testInfo) => {
    const slice = sliceFor(currentParallelIndex());
    const holders = await hold([slice.first + 3, slice.first + 4]);
    const dataDir = mkdtempSync(join(tmpdir(), 'cr3-e2e-data-'));
    const server = new SimServer(slice.first + 3, dataDir, 'config.yaml');
    try {
      await server.start();
      expect(server.portsTried).toEqual([slice.first + 3, slice.first + 4, slice.first + 5]);
      expect(server.port).toBe(slice.first + 5);
      expect((await server.api('GET', '/health')).status).toBe(200);
      await server.attachDiagnostics(testInfo, true);
      const note = testInfo.attachments.find((a) => a.name === 'server-port');
      expect(note?.body?.toString()).toContain(`3 start(s) tried (limit ${String(MAX_START_TRIES)})`);
    } finally {
      await server.stop();
      removeFolder(dataDir);
      await release(holders);
    }
  });

  test('P7 the bound: when every try finds its port taken the start fails and reports how many', async () => {
    const slice = sliceFor(currentParallelIndex());
    const ports = Array.from({ length: MAX_START_TRIES }, (_, i) => slice.first + 10 + i);
    const holders = await hold(ports);
    const dataDir = mkdtempSync(join(tmpdir(), 'cr3-e2e-data-'));
    const server = new SimServer(ports[0] ?? 0, dataDir, 'config.yaml');
    try {
      await expect(server.start()).rejects.toThrow(
        new RegExp(`${String(MAX_START_TRIES)} port\\(s\\) tried \\(${ports.join(', ')}\\)`),
      );
      expect(server.portsTried).toEqual(ports);
    } finally {
      await server.stop();
      removeFolder(dataDir);
      await release(holders);
    }
  });
});
