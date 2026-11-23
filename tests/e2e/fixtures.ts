import type { ChildProcess } from 'node:child_process';
import { existsSync, mkdirSync, mkdtempSync, readFileSync, writeFileSync } from 'node:fs';
import { createServer } from 'node:net';
import { tmpdir } from 'node:os';
import { isAbsolute, join, resolve } from 'node:path';
import {
  currentParallelIndex,
  MAX_START_TRIES,
  nextInSlice,
  pickPort,
  portIsFree,
  sliceFor,
} from './ports.ts';
import { FrameCapture, setCurrentCapture, wrapBrowser } from './framecapture.ts';
import { removeFolder, spawnTree, stopTree } from './processes.ts';
import { slow } from './slow.ts';
import {
  expect,
  test as base,
  type Page,
  type Request,
  type TestInfo,
  type WebSocket,
} from '@playwright/test';

/**
 * Shared harness: a real `python -m backend.api --sim` server per test on a port of its worker's own slice of 8200-8299 (`ports.ts`),
 * its data directory in a temporary folder, the fake robot steered through the simulator route.
 * Every process started here is stopped when the test ends, whatever its result.
 */

const ROOT = resolve(import.meta.dirname, '..', '..');
const PYTHON = process.env['CR3_PYTHON'] ?? 'python';

const LINK_LINE = /link|down|\bup\b|reconnect|stream_|reply_timeout|closed_by_robot/i;

/** The last 150 lines of `text`, preceded by every earlier line that mentions a link going down or up. */
export function tailWithLinkLines(text: string, tail = 150): string {
  const lines = text.split(/\r?\n/);
  const cut = Math.max(0, lines.length - tail);
  const earlier = lines.slice(0, cut).filter((line) => LINK_LINE.test(line));
  return [
    `--- ${String(earlier.length)} earlier line(s) about links (of ${String(cut)} before the tail) ---`,
    ...earlier,
    `--- last ${String(lines.length - cut)} line(s) ---`,
    ...lines.slice(cut),
  ].join('\n');
}

export type Json = null | boolean | number | string | Json[] | { [key: string]: Json };

export interface ApiResponse {
  status: number;
  body: Json;
}

export interface FakeSnapshot {
  joints_deg: number[];
  joint_speeds_deg_s: number[];
  tool_pose: number[];
  robot_mode: number;
  powered: boolean;
  enabled: boolean;
  dragging: boolean;
  queue_running: boolean;
  paused: boolean;
  controller_alarms: number[];
  speed_ratio: number;
  payload: number[];
  connections_open: Record<string, number>;
  connections_total: Record<string, number>;
  packets_sent_total: number;
  unmodelled_commands: string[];
  /** The ServoJ follower (M5 9.1). */
  servo_target_deg: number[] | null;
  servoj_total: number;
  servoj_accepted_total: number;
  servoj_ignored_total: number;
  last_servoj_outcome: string;
}

export interface ReceivedCommand {
  port: string;
  connection_id: number;
  text: string;
  name: string;
}

/** The server's own child exited because its port was taken. */
class PortTakenError extends Error {}

export class SimServer {
  port: number;
  /** Every port this server was started on, in order (the last one is the one it has). */
  readonly portsTried: number[] = [];
  readonly dataDir: string;
  private child: ChildProcess | null = null;
  private log = '';
  private tokenValue: string | null = null;

  constructor(
    port: number,
    dataDir: string,
    private readonly config: string,
    /** false: no --sim; the server talks to an external fake robot (config is an absolute path). */
    private readonly useSim = true,
  ) {
    this.port = port;
    this.dataDir = dataDir;
  }

  get url(): string {
    return `http://127.0.0.1:${String(this.port)}`;
  }

  get output(): string {
    return this.log;
  }

  get pid(): number | undefined {
    return this.child?.pid;
  }

  /**
   * Start the server. When the port is taken (the server's own child says "is in use" and exits)
   * the next port of this worker's slice is tried, at most `MAX_START_TRIES` times in all.
   */
  async start(): Promise<void> {
    const slice = sliceFor(currentParallelIndex());
    for (let attempt = 1; ; attempt += 1) {
      this.portsTried.push(this.port);
      try {
        await this.startOnce();
        return;
      } catch (error) {
        const taken = error instanceof PortTakenError;
        await this.end(false, false);
        if (!taken || attempt >= MAX_START_TRIES) {
          if (taken) {
            throw new Error(
              `no server could start: ${String(attempt)} port(s) tried (${this.portsTried.join(', ')}), all taken. Last: ${error.message}`,
            );
          }
          throw error;
        }
        this.port = nextInSlice(slice, this.port);
        this.log = '';
      }
    }
  }

  private async startOnce(): Promise<void> {
    const uiDir = process.env['CR3_E2E_UI_DIR'];
    if (uiDir === undefined || uiDir === '') throw new Error('CR3_E2E_UI_DIR is not set');
    this.tokenValue = null;
    const child = spawnTree(
      PYTHON,
      [
        '-m',
        'backend.api',
        ...(this.useSim ? ['--sim'] : []),
        '--port',
        String(this.port),
        '--config',
        isAbsolute(this.config) ? this.config : join('tests', 'e2e', this.config),
        '--data-dir',
        this.dataDir,
        '--ui-dir',
        uiDir,
      ],
      { cwd: ROOT, env: { ...process.env, PYTHONUNBUFFERED: '1' }, stdio: ['pipe', 'pipe', 'pipe'] },
    );
    this.child = child;
    child.stdout.on('data', (chunk: Buffer) => {
      this.log += chunk.toString('utf-8');
    });
    child.stderr.on('data', (chunk: Buffer) => {
      this.log += chunk.toString('utf-8');
    });
    const deadline = Date.now() + slow(30_000);
    for (;;) {
      if (child.exitCode !== null) {
        if (/is in use by another program|address already in use|10048/i.test(this.log)) {
          throw new PortTakenError(this.log);
        }
        throw new Error(`server exited with ${String(child.exitCode)}:\n${this.log}`);
      }
      try {
        const reply = await fetch(`${this.url}/api/v1/health`, { signal: AbortSignal.timeout(2_000) });
        // The answer must be OUR server's: if the port was taken by another process between the
        // free check and the bind, ours exits and that process answers the health route.
        if (reply.ok && this.log.includes('Application startup complete')) break;
      } catch {
        // not listening yet
      }
      if (Date.now() > deadline) throw new Error(`server did not start:\n${this.log}`);
      await new Promise((r) => setTimeout(r, 50));
    }
    // The robot links come up a moment after the port opens: wait for the first live state.
    await expect
      .poll(async () => (await this.api('GET', '/robots/cr3/state')).status, { timeout: slow(15_000) })
      .toBe(200);
  }

  /** Stop (Ctrl+C equivalent where possible), then force; confirmed gone. Safe to call twice. */
  async stop(): Promise<void> {
    await this.end(true);
  }

  /** Kill without any shutdown sequence (a crash). */
  async kill(): Promise<void> {
    await this.end(false);
  }

  private async end(graceful: boolean, waitForPort = true): Promise<void> {
    const child = this.child;
    if (child === null) return;
    this.child = null;
    await stopTree(child, graceful);
    if (!waitForPort) return;
    // The port must be free again: a surviving real server would still hold it.
    const deadline = Date.now() + slow(10_000);
    while (!(await portIsFree(this.port))) {
      if (Date.now() > deadline) {
        throw new Error(`port ${String(this.port)} is still bound after the server was stopped`);
      }
      await new Promise((r) => setTimeout(r, 100));
    }
  }

  /**
   * When the test did not end as expected: attach the tail of this server's console output and of
   * its log file (the last 150 lines each, plus every line about a link going down or up), so a
   * failure on a CI machine can be diagnosed from the report alone. Passing tests stay quiet.
   */
  async attachDiagnostics(testInfo: TestInfo, force = false): Promise<void> {
    if (!force && testInfo.status === testInfo.expectedStatus) return;
    await testInfo.attach('server-port', {
      body: `port ${String(this.port)}; ${String(this.portsTried.length)} start(s) tried (limit ${String(MAX_START_TRIES)}): ${this.portsTried.join(', ')}; worker slice ${JSON.stringify(sliceFor(currentParallelIndex()))}`,
      contentType: 'text/plain',
    });
    const files: [string, string][] = [['server-console', this.log]];
    for (const name of ['server.jsonl.1', 'server.jsonl']) {
      const path = join(this.dataDir, 'logs', name);
      try {
        if (existsSync(path)) files.push([`server-log-${name}`, readFileSync(path, 'utf-8')]);
      } catch (error) {
        files.push([`server-log-${name}`, `unreadable: ${String(error)}`]);
      }
    }
    for (const [name, text] of files) {
      await testInfo.attach(name, { body: tailWithLinkLines(text), contentType: 'text/plain' });
    }
    // The list reporter shortens text attachments to a few lines, and a CI run keeps no report.
    // So on CI the server's console is also printed in full to the job log.
    if (process.env['CI'] !== undefined) {
      const lines = this.log.split(/\r?\n/).filter((line) => line.trim() !== '');
      console.log(
        `--- server console of failed test "${testInfo.title}" (last ${String(Math.min(lines.length, 120))} of ${String(lines.length)} lines) ---`,
      );
      for (const line of lines.slice(-120)) console.log(`  | ${line.slice(0, 300)}`);
    }
  }

  async token(): Promise<string> {
    if (this.tokenValue !== null) return this.tokenValue;
    const html = await (await fetch(`${this.url}/`)).text();
    const match = /<meta name="cr3-token" content="([^"]+)"/.exec(html);
    if (match?.[1] === undefined) throw new Error('no token in the page');
    this.tokenValue = match[1];
    return this.tokenValue;
  }

  /** A request to `/api/v1` + path with the server's token (as a tab would send it). */
  async api(method: string, path: string, body?: Json, client = 'e2e-harness'): Promise<ApiResponse> {
    const reply = await fetch(`${this.url}/api/v1${path}`, {
      method,
      headers: {
        'X-CR3-Token': await this.token(),
        'X-CR3-Client': client,
        'Content-Type': 'application/json',
      },
      ...(body === undefined ? {} : { body: JSON.stringify(body) }),
    });
    const text = await reply.text();
    return { status: reply.status, body: text === '' ? null : (JSON.parse(text) as Json) };
  }

  /** One operation of the fake robot's control protocol, through the simulator route. */
  async sim(op: string, args: Record<string, Json> = {}, robot = 'cr3'): Promise<Json> {
    const reply = await this.api('POST', `/sim/${robot}/control`, { op, args });
    expect(reply.status, `sim ${op}`).toBe(200);
    const body = reply.body as { ok: boolean; result: Json; error: string | null };
    expect(body.ok, `sim ${op}: ${String(body.error)}`).toBe(true);
    return body.result;
  }

  async snapshot(robot = 'cr3'): Promise<FakeSnapshot> {
    return (await this.sim('snapshot', {}, robot)) as unknown as FakeSnapshot;
  }

  async received(robot = 'cr3'): Promise<ReceivedCommand[]> {
    return (await this.sim('received', {}, robot)) as unknown as ReceivedCommand[];
  }

  async fault(name: string, value: Json, robot = 'cr3'): Promise<void> {
    await this.sim('set_fault', { name, value }, robot);
  }

  async clearReceived(robot = 'cr3'): Promise<void> {
    await this.sim('clear_received', {}, robot);
  }
}

/** What a page did on the network and in its console, collected from the moment of `watch`. */
export interface Watch {
  consoleErrors: string[];
  requests: Request[];
  sockets: WebSocket[];
  /** Frames received on the websocket whose URL ends with `path`, parsed. */
  frames(path: string): { t: number; data: Record<string, unknown> }[];
  /** Frames sent by the page on the websocket whose URL ends with `path`, parsed. */
  sent(path: string): { t: number; data: Record<string, unknown> }[];
  /** Methods and URLs of every non-GET request to /api. */
  writes(): string[];
}

export function watch(page: Page): Watch {
  const consoleErrors: string[] = [];
  const requests: Request[] = [];
  const sockets: WebSocket[] = [];
  const received = new Map<string, { t: number; data: Record<string, unknown> }[]>();
  const sentFrames = new Map<string, { t: number; data: Record<string, unknown> }[]>();
  page.on('console', (message) => {
    if (message.type() === 'error') {
      consoleErrors.push(`${message.text()} (${message.location().url})`);
    }
  });
  page.on('pageerror', (error) => {
    consoleErrors.push(`pageerror: ${error.message}`);
  });
  page.on('request', (request) => requests.push(request));
  page.on('websocket', (socket) => {
    sockets.push(socket);
    const path = new URL(socket.url()).pathname;
    const list = received.get(path) ?? [];
    received.set(path, list);
    const out = sentFrames.get(path) ?? [];
    sentFrames.set(path, out);
    socket.on('framesent', (frame) => {
      try {
        const text = typeof frame.payload === 'string' ? frame.payload : frame.payload.toString();
        out.push({ t: performance.now(), data: JSON.parse(text) as Record<string, unknown> });
      } catch {
        // not JSON
      }
    });
    socket.on('framereceived', (frame) => {
      try {
        const text = typeof frame.payload === 'string' ? frame.payload : frame.payload.toString();
        list.push({ t: performance.now(), data: JSON.parse(text) as Record<string, unknown> });
      } catch {
        // not JSON
      }
    });
  });
  return {
    consoleErrors,
    requests,
    sockets,
    frames: (path) => received.get(path) ?? [],
    sent: (path) => sentFrames.get(path) ?? [],
    writes: () =>
      requests
        .filter((r) => r.url().includes('/api/') && r.method() !== 'GET')
        .map((r) => `${r.method()} ${r.url()}`),
  };
}

export interface Options {
  /** Server configuration file inside tests/e2e. */
  serverConfig: string;
}

export interface Fixtures {
  server: SimServer;
  frameCapture: FrameCapture;
}

export const test = base.extend<Fixtures & Options>({
  // Ruling 154(a): every test's pages, sockets, frames and stalls are recorded, and the record is
  // attached to the report of a test that did not end as expected (`framecapture.ts`).
  frameCapture: [
    async ({}, use, testInfo) => {
      const capture = new FrameCapture();
      setCurrentCapture(capture);
      try {
        await use(capture);
      } finally {
        setCurrentCapture(null);
        await capture.readOpenPages();
        await capture.attachIfFailed(testInfo);
      }
    },
    { auto: true },
  ],
  context: async ({ context, frameCapture }, use) => {
    await frameCapture.watchContext(context);
    await use(context);
    await frameCapture.readOpenPages();
  },
  browser: [
    async ({ browser }, use) => {
      wrapBrowser(browser);
      await use(browser);
    },
    { scope: 'worker' },
  ],
  serverConfig: ['config.yaml', { option: true }],
  server: async ({ serverConfig }, use, testInfo) => {
    const dataDir = mkdtempSync(join(tmpdir(), 'cr3-e2e-data-'));
    const server = new SimServer(await pickPort(), dataDir, serverConfig);
    try {
      await server.start();
      await use(server);
    } finally {
      await server.stop();
      await server.attachDiagnostics(testInfo);
      removeFolder(dataDir);
    }
  },
});

export { expect, pickPort };

/** Open the dashboard and wait for it to be live. */
export async function openLive(page: Page, server: SimServer): Promise<void> {
  await page.goto(server.url);
  await expect(page.getByTestId('app')).toHaveAttribute('data-phase', 'live', { timeout: slow(5_000) });
}

/** A number from a `data-value` attribute. */
export async function dataValue(page: Page, testId: string): Promise<number> {
  const raw = await page.getByTestId(testId).getAttribute('data-value');
  return Number(raw);
}

// -- servers on fake robots that are NOT simulated (ruling 167's page tests, T7.16d) ------------

interface ControlReply {
  ok: boolean;
  result: Json;
  error: string | null;
}

/**
 * One fake robot in a process of its own (`python -m backend.sim --control-stdin`, every port
 * taken from the system), steered through its standard input by the line protocol of
 * `fake-robot.md` 1. A server started without `--sim` treats it as a real robot, so the phase
 * lock applies to it.
 */
export class FakeRobotProcess {
  private readonly waiting = new Map<number, (reply: ControlReply) => void>();
  private nextId = 1;
  private buffer = '';

  private constructor(
    private readonly child: ChildProcess,
    readonly ports: { host: string; dashboard_port: number; motion_port: number; feedback_port: number },
  ) {}

  static async start(): Promise<FakeRobotProcess> {
    const child = spawnTree(
      PYTHON,
      ['-m', 'backend.sim', '--control-stdin', '--dashboard-port', '0', '--motion-port', '0', '--feedback-port', '0'],
      { cwd: ROOT, env: { ...process.env, PYTHONUNBUFFERED: '1' }, stdio: ['pipe', 'pipe', 'inherit'] },
    );
    let pending = '';
    const first = await new Promise<string>((resolveLine, reject) => {
      const onData = (chunk: Buffer): void => {
        pending += chunk.toString('utf-8');
        const end = pending.indexOf('\n');
        if (end >= 0) {
          child.stdout?.off('data', onData);
          resolveLine(pending.slice(0, end));
          pending = pending.slice(end + 1);
        }
      };
      child.stdout?.on('data', onData);
      child.once('exit', () => {
        reject(new Error('the fake robot exited before it printed its ports'));
      });
    });
    const robot = new FakeRobotProcess(child, JSON.parse(first) as FakeRobotProcess['ports']);
    robot.read(pending);
    child.stdout?.on('data', (chunk: Buffer) => {
      robot.read(chunk.toString('utf-8'));
    });
    return robot;
  }

  private read(text: string): void {
    this.buffer += text;
    for (let end = this.buffer.indexOf('\n'); end >= 0; end = this.buffer.indexOf('\n')) {
      const line = this.buffer.slice(0, end);
      this.buffer = this.buffer.slice(end + 1);
      if (line.trim() === '') continue;
      const reply = JSON.parse(line) as ControlReply & { id: number };
      this.waiting.get(reply.id)?.(reply);
      this.waiting.delete(reply.id);
    }
  }

  /** One operation of the control protocol; fails the test if the fake robot refuses it. */
  async control(op: string, args: Record<string, Json> = {}): Promise<Json> {
    const id = this.nextId;
    this.nextId += 1;
    const reply = new Promise<ControlReply>((resolveReply) => {
      this.waiting.set(id, resolveReply);
    });
    this.child.stdin?.write(`${JSON.stringify({ id, op, args })}\n`);
    const answer = await reply;
    expect(answer.ok, `fake robot ${op}: ${String(answer.error)}`).toBe(true);
    return answer.result;
  }

  async received(): Promise<ReceivedCommand[]> {
    return (await this.control('received')) as unknown as ReceivedCommand[];
  }

  async stop(): Promise<void> {
    await stopTree(this.child);
  }
}

/** A robot of a server on fake robots that are not simulated: its id, its name, and the highest
 * phase passed in the phase-lock file written before the start (null: no record). */
export interface LockedRobot {
  id: string;
  name: string;
  passed: number | null;
}

export interface LockedRig {
  server: SimServer;
  robots: Record<string, FakeRobotProcess>;
  close(testInfo: TestInfo): Promise<void>;
}

/**
 * A server WITHOUT `--sim` on one fake robot process per entry, with a configuration that names
 * their ports and a phase-lock file (`session.md` 8.1, as `backend/tools/phase.py` writes it)
 * written before the start. The first robot must be `cr3` (the start waits for its state).
 */
export async function startLocked(robots: LockedRobot[]): Promise<LockedRig> {
  const dir = mkdtempSync(join(tmpdir(), 'cr3-e2e-locked-'));
  const fakes: Record<string, FakeRobotProcess> = {};
  let server: SimServer | null = null;
  const close = async (testInfo: TestInfo): Promise<void> => {
    try {
      if (server !== null) {
        await server.stop();
        await server.attachDiagnostics(testInfo);
      }
    } finally {
      for (const fake of Object.values(fakes)) await fake.stop();
      removeFolder(dir);
    }
  };
  try {
    for (const robot of robots) fakes[robot.id] = await FakeRobotProcess.start();
    const config = {
      config_version: 1,
      server: { host: '127.0.0.1', port: 8200, idle_disable_s: 600 },
      limits: { joint_speed_cap_deg_s: 18.0, tool_speed_cap_mm_s: 250.0 },
      robots: robots.map((robot) => {
        const ports = fakes[robot.id]?.ports;
        if (ports === undefined) throw new Error(`no fake robot for ${robot.id}`);
        return {
          id: robot.id,
          name: robot.name,
          driver: 'dobot_cr_v3',
          model: 'CR3',
          address: {
            host: ports.host,
            dashboard_port: ports.dashboard_port,
            motion_port: ports.motion_port,
            feedback_port: ports.feedback_port,
          },
          joint_limits_deg: null,
          payload: { mass_kg: 1.3, center_mm: [0.0, 0.0, 60.0] },
        };
      }),
    };
    const configPath = join(dir, 'config.yaml');
    writeFileSync(configPath, JSON.stringify(config), { encoding: 'utf-8' });
    const dataDir = join(dir, 'data');
    mkdirSync(join(dataDir, 'state'), { recursive: true });
    const records = robots
      .filter((robot) => robot.passed !== null)
      .map((robot) => ({
        robot_id: robot.id,
        host: fakes[robot.id]?.ports.host ?? '127.0.0.1',
        passed: robot.passed,
        history: Array.from({ length: (robot.passed ?? 0) + 1 }, (_, phase) => ({
          action: 'pass',
          phase,
          utc: '2026-11-17T00:00:00Z',
          server_version: '0.1.0',
          note: 'e2e fixture',
        })),
      }));
    writeFileSync(
      join(dataDir, 'state', 'phase-lock.json'),
      JSON.stringify({ format_version: 1, robots: records }),
      { encoding: 'utf-8' },
    );
    server = new SimServer(await pickPort(), dataDir, configPath, false);
    await server.start();
    return { server, robots: fakes, close };
  } catch (error) {
    await close(test.info());
    throw error;
  }
}
