import { createServer } from 'node:net';

/**
 * The browser suite's ports, collision-free by construction (BOARD.md ruling 166(a)).
 *
 * The range 8200 to 8299 is cut into slices of `SLICE_SIZE` ports, one per Playwright worker (by
 * the worker's parallel index), so two workers of one run can never choose the same port. A run
 * of another checkout on the same machine may still hold a port inside a slice: a worker starts
 * at a random place in its slice and the server's start moves on to the next port of the slice,
 * at most `MAX_START_TRIES` times, when the port turns out to be taken.
 */
export const FIRST_PORT = 8200;
export const PORT_COUNT = 100;
export const SLICE_SIZE = 20;
/** Workers the range allows: 100 ports in slices of 20. */
export const MAX_WORKERS = PORT_COUNT / SLICE_SIZE;
/** Starts of one server that may fail because its port is taken, before the test fails. */
export const MAX_START_TRIES = 5;

export interface Slice {
  first: number;
  count: number;
}

/** The slice of the worker with this parallel index; throws a clear error beyond `MAX_WORKERS`. */
export function sliceFor(parallelIndex: number): Slice {
  if (!Number.isInteger(parallelIndex) || parallelIndex < 0 || parallelIndex >= MAX_WORKERS) {
    throw new Error(
      `the browser suite's ports (${String(FIRST_PORT)} to ${String(FIRST_PORT + PORT_COUNT - 1)}) ` +
        `allow ${String(MAX_WORKERS)} workers (slices of ${String(SLICE_SIZE)}); ` +
        `worker index ${String(parallelIndex)} has no slice: run with --workers=${String(MAX_WORKERS)} at most`,
    );
  }
  return { first: FIRST_PORT + parallelIndex * SLICE_SIZE, count: SLICE_SIZE };
}

/** This worker's parallel index (0 when the tests run in the main process). */
export function currentParallelIndex(): number {
  const raw = process.env['TEST_PARALLEL_INDEX'];
  return raw === undefined || raw === '' ? 0 : Number(raw);
}

/** The port after `port` in its slice, wrapping round. */
export function nextInSlice(slice: Slice, port: number): number {
  return slice.first + ((port - slice.first + 1) % slice.count);
}

export async function portIsFree(port: number): Promise<boolean> {
  return new Promise((resolvePort) => {
    const probe = createServer();
    probe.once('error', () => {
      resolvePort(false);
    });
    probe.listen(port, '127.0.0.1', () => {
      probe.close(() => {
        resolvePort(true);
      });
    });
  });
}

/**
 * A port of the slice that is free now, found from a random start; throws when every port of the
 * slice is taken. `random` and `isFree` are parameters so that the helper's own tests can steer them.
 */
export async function pickPortInSlice(
  slice: Slice,
  isFree: (port: number) => Promise<boolean> = portIsFree,
  random: () => number = Math.random,
): Promise<number> {
  let port = slice.first + Math.floor(random() * slice.count);
  for (let i = 0; i < slice.count; i += 1) {
    if (await isFree(port)) return port;
    port = nextInSlice(slice, port);
  }
  throw new Error(
    `no free port in this worker's slice ${String(slice.first)} to ${String(slice.first + slice.count - 1)}`,
  );
}

/** A free port in the slice of the current worker. */
export async function pickPort(): Promise<number> {
  return pickPortInSlice(sliceFor(currentParallelIndex()));
}
