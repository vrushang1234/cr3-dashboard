import { execFileSync } from 'node:child_process';
import { appendFileSync, existsSync, mkdtempSync, readFileSync } from 'node:fs';
import { cpus, loadavg, tmpdir } from 'node:os';
import { join } from 'node:path';
import { expect, pickPort, SimServer, test } from './fixtures.ts';
import { removeFolder } from './processes.ts';
import { slow } from './slow.ts';
import type { BrowserContext, Page, TestInfo } from '@playwright/test';

/**
 * T7.11, the chase of ruling 128(d): on a fresh server with one tab the top bar once showed
 * "Controlled by tab-..." and the page never held control (seen once in about 12 runs, not
 * captured). `session.md` 5: the first control connection to complete `hello` gets the lock of
 * every robot whose lock is free.
 *
 * Each run: a fresh server process on the simulator (new data directory, new port pick), a fresh
 * browser context (so a fresh `sessionStorage`), one tab. The tab must say "You have control"
 * (`data-you-hold`) 2 s after the page went live. THE EVENT is: it does not.
 *
 * What a run records, so that one occurrence explains itself (all text has client ids replaced by
 * their label `tab-xxxx`; an id is a secret between a tab and the server, ruling 5):
 *  - the page's console and page errors, with times;
 *  - every frame of every WebSocket of the page, both directions, with the time, and each
 *    socket's open and close times (the hello, `welcome`, `control_state`, `lock_*`);
 *  - the id the page keeps in `sessionStorage` (as label) and whether every hello carried it;
 *  - the holder's label the server names in `control_state`, and when it changed;
 *  - the times of goto, page live, each socket's open, the first hello, the grant, the check;
 *  - the page's own stall measure (largest gap of a 10 ms timer, long tasks) and the machine's
 *    load (load average, cores), so "load" is never claimed without a measured stall;
 *  - the server's console and log file, and the other `backend.api` servers alive at the start;
 *  - after an event: whether and when the tab got control within the next 10 s.
 * Candidates the record tells apart are listed in `classify`.
 *
 * CR3_CHASE_RUNS: runs in all (default 25, one batch, for the gate; 300 for the chase), in tests of 25. CR3_CHASE_OUT: a file that gets one
 * JSON line per run (default none). A failing test attaches the record of every run that showed the event; the trace is the
 * config's own (`retain-on-failure`, a trace per context, kept when the test fails).
 */

// The gate runs one batch; the chase itself is `CR3_CHASE_RUNS=300` (BOARD.md ruling 154).
const RUNS = Number(process.env['CR3_CHASE_RUNS'] ?? '25');
const BATCH = 25;
const OUT = process.env['CR3_CHASE_OUT'] ?? '';
const UUID = /[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}/gi;
const CLIENT_ID_KEY = 'cr3-client-id';

function label(id: string): string {
  return `tab-${id.slice(0, 4)}`;
}

/** Replaces every UUID in `text` by its label. */
function redact(text: string): string {
  return text.replace(UUID, (id) => label(id));
}

interface SocketRecord {
  index: number;
  path: string;
  openedMs: number;
  closedMs: number | null;
  error: string | null;
  frames: { t: number; dir: 'in' | 'out'; text: string }[];
  helloLabels: string[];
  helloIds: string[];
}

interface Holder {
  t: number;
  robot: string;
  holder: string | null;
  youHold: boolean;
  code: string | null;
}

function otherServers(): string {
  try {
    const out = execFileSync('pgrep', ['-af', 'backend.api'], { encoding: 'utf-8' });
    const ports = [...out.matchAll(/--port (\d+)/g)].map((m) => m[1] ?? '?');
    return ports.length === 0 ? 'none' : ports.join(',');
  } catch {
    return 'none';
  }
}

const STALL_PROBE = `
(() => {
  const w = window;
  w.__chase = { maxGapMs: 0, longTasks: 0, longTaskMaxMs: 0 };
  let last = performance.now();
  setInterval(() => {
    const now = performance.now();
    w.__chase.maxGapMs = Math.max(w.__chase.maxGapMs, now - last - 10);
    last = now;
  }, 10);
  try {
    new PerformanceObserver((list) => {
      for (const e of list.getEntries()) {
        w.__chase.longTasks += 1;
        w.__chase.longTaskMaxMs = Math.max(w.__chase.longTaskMaxMs, e.duration);
      }
    }).observe({ type: 'longtask', buffered: true });
  } catch (e) { /* no long task support */ }
})();
`;

interface RunResult {
  run: number;
  event: boolean;
  summary: Record<string, unknown>;
  record: string;
}

async function oneRun(
  run: number,
  browser: { newContext(): Promise<BrowserContext> },
  testInfo: TestInfo,
): Promise<RunResult> {
  const t0 = performance.now();
  const rel = (t: number): number => Math.round((t - t0) * 10) / 10;
  const dataDir = mkdtempSync(join(tmpdir(), 'cr3-e2e-chase-'));
  const port = await pickPort();
  const server = new SimServer(port, dataDir, 'config.yaml');
  const lines: string[] = [];
  const log = (text: string): void => {
    lines.push(`${String(rel(performance.now())).padStart(9)} ms  ${redact(text)}`);
  };
  const load = loadavg();
  const othersAtStart = otherServers();
  const sockets: SocketRecord[] = [];
  const holders: Holder[] = [];
  let context: BrowserContext | null = null;
  let page: Page | null = null;
  const summary: Record<string, unknown> = { run, port, load1: load[0], cores: cpus().length, othersAtStart };
  let event = false;
  let serverText = '';
  try {
    await server.start();
    summary['serverReadyMs'] = rel(performance.now());
    context = await browser.newContext();
    page = await context.newPage();
    await page.addInitScript(STALL_PROBE);
    page.on('console', (m) => {
      log(`console.${m.type()}: ${m.text()}`);
    });
    page.on('pageerror', (e) => {
      log(`pageerror: ${e.message}`);
    });
    page.on('requestfailed', (r) => {
      log(`requestfailed: ${r.method()} ${r.url()} ${r.failure()?.errorText ?? ''}`);
    });
    page.on('framenavigated', (f) => {
      if (f === page?.mainFrame()) log(`navigated: ${f.url()}`);
    });
    page.on('websocket', (ws) => {
      const rec: SocketRecord = {
        index: sockets.length,
        path: new URL(ws.url()).pathname,
        openedMs: rel(performance.now()),
        closedMs: null,
        error: null,
        frames: [],
        helloLabels: [],
        helloIds: [],
      };
      sockets.push(rec);
      log(`ws#${String(rec.index)} ${rec.path} created`);
      const take = (dir: 'in' | 'out', payload: string | Buffer): void => {
        const text = typeof payload === 'string' ? payload : payload.toString();
        const t = performance.now();
        rec.frames.push({ t, dir, text: redact(text) });
        log(`ws#${String(rec.index)} ${rec.path} ${dir === 'in' ? '<-' : '->'} ${text.slice(0, 400)}`);
        try {
          const data = JSON.parse(text) as Record<string, unknown>;
          if (dir === 'out' && data['type'] === 'hello' && typeof data['client_id'] === 'string') {
            rec.helloIds.push(data['client_id']);
            rec.helloLabels.push(label(data['client_id']));
          }
          if (dir === 'in' && data['type'] === 'control_state') {
            const lock = data['lock'] as Record<string, unknown>;
            holders.push({
              t,
              robot: String(data['robot_id']),
              holder: typeof lock['holder_label'] === 'string' ? lock['holder_label'] : null,
              youHold: data['you_hold'] === true,
              code: typeof data['code'] === 'string' ? data['code'] : null,
            });
          }
        } catch {
          // not JSON
        }
      };
      ws.on('framesent', (f) => {
        take('out', f.payload);
      });
      ws.on('framereceived', (f) => {
        take('in', f.payload);
      });
      ws.on('socketerror', (e) => {
        rec.error = e;
        log(`ws#${String(rec.index)} error ${e}`);
      });
      ws.on('close', () => {
        rec.closedMs = rel(performance.now());
        log(`ws#${String(rec.index)} ${rec.path} closed`);
      });
    });

    const tGoto = performance.now();
    log('goto');
    await page.goto(server.url);
    const tLoaded = performance.now();
    log('goto returned');
    await expect(page.getByTestId('app')).toHaveAttribute('data-phase', 'live', {
      timeout: slow(10_000),
    });
    const tLive = performance.now();
    log('page live');
    // The check: 2 s after the page went live the tab holds control.
    const deadline = tLive + 2000;
    while (performance.now() < deadline) await new Promise((r) => setTimeout(r, 25));
    const bar = page.getByTestId('topbar-control');
    const barText = (await bar.textContent()) ?? '';
    const youHold = (await bar.getAttribute('data-you-hold')) === 'true';
    const tCheck = performance.now();
    log(`check: top bar "${barText}" you-hold=${String(youHold)}`);
    event = !youHold;

    const stored = await page.evaluate((k) => {
      try {
        return window.sessionStorage.getItem(k);
      } catch {
        return null;
      }
    }, CLIENT_ID_KEY);
    const stall = await page.evaluate(
      () => (window as unknown as { __chase: Record<string, number> }).__chase,
    );
    const controlSockets = sockets.filter((s) => s.path === '/ws/control');
    const helloIdsAll = sockets.flatMap((s) => s.helloIds);
    const idsConsistent = stored !== null && helloIdsAll.every((id) => id === stored);
    const grant = holders.find((h) => h.youHold);
    const firstHello = controlSockets[0]?.frames.find((f) => f.dir === 'out');
    Object.assign(summary, {
      event,
      barText,
      storedLabel: stored === null ? null : label(stored),
      helloLabels: sockets.map((s) => `${s.path}:${s.helloLabels.join('|')}`),
      idsConsistent,
      controlSockets: controlSockets.length,
      telemetrySockets: sockets.filter((s) => s.path === '/ws/telemetry').length,
      socketsClosedBeforeCheck: sockets.filter((s) => s.closedMs !== null).length,
      loadMs: rel(tLoaded) - rel(tGoto),
      liveMs: rel(tLive) - rel(tGoto),
      firstHelloMs: firstHello === undefined ? null : rel(firstHello.t),
      grantMs: grant === undefined ? null : rel(grant.t),
      checkMs: rel(tCheck),
      holderSequence: holders.map((h) => `${h.robot}:${h.holder ?? '-'}:${h.youHold ? 'you' : 'other'}`),
      pageMaxTimerGapMs: Math.round((stall?.['maxGapMs'] ?? 0) * 10) / 10,
      pageLongTasks: stall?.['longTasks'] ?? 0,
      pageLongTaskMaxMs: Math.round((stall?.['longTaskMaxMs'] ?? 0) * 10) / 10,
    });

    if (event) {
      // Keep watching: does it resolve, and when (the grace time is 5 s)? Candidates differ here.
      const tWatch = performance.now();
      let resolved: number | null = null;
      while (performance.now() - tWatch < 10_000) {
        if ((await bar.getAttribute('data-you-hold')) === 'true') {
          resolved = rel(performance.now());
          break;
        }
        await new Promise((r) => setTimeout(r, 50));
      }
      log(`after the event: control ${resolved === null ? 'not held within 10 s' : `held at ${String(resolved)} ms`}`);
      summary['resolvedAtMs'] = resolved;
      summary['barTextAfter'] = (await bar.textContent()) ?? '';
      // What does the server say about the lock now? (REST, as the harness client.)
      const state = await server.api('GET', '/robots/cr3/state');
      log(`GET state -> ${String(state.status)}`);
      summary['candidate'] = classify(sockets, holders, summary);
    }
  } catch (error) {
    event = true;
    summary['event'] = true;
    summary['exception'] = redact(String(error));
    log(`EXCEPTION ${redact(String(error))}`);
  } finally {
    if (context !== null) {
      await context.close();
    }
    await server.stop();
    serverText = server.output;
    let logFile = '';
    for (const name of ['server.jsonl.1', 'server.jsonl']) {
      const path = join(dataDir, 'logs', name);
      if (existsSync(path)) logFile += `--- ${name}\n${readFileSync(path, 'utf-8')}\n`;
    }
    const clientEvents = (logFile.match(/"(connected|disconnected)"/g) ?? []).length;
    summary['serverLogClientEvents'] = clientEvents;
    lines.push(`--- server console (${String(serverText.length)} chars)\n${redact(serverText)}`);
    lines.push(`--- server log file\n${redact(logFile)}`);
    removeFolder(dataDir);
  }
  summary['event'] = event;
  return { run, event, summary, record: lines.join('\n') };
}

/** Which candidate of the task the record fits (a hint: the record itself is the evidence). */
function classify(sockets: SocketRecord[], holders: Holder[], summary: Record<string, unknown>): string {
  const control = sockets.filter((s) => s.path === '/ws/control');
  const parts: string[] = [];
  if (control.length > 1) parts.push('a second control socket of the page (reconnect or double open)');
  if (summary['idsConsistent'] === false) parts.push('client id differs between hellos or from sessionStorage');
  const labels = new Set(sockets.flatMap((s) => s.helloLabels));
  if (labels.size > 1) parts.push('more than one client id used by this page');
  const first = holders[0];
  if (first !== undefined && first.holder !== null && !first.youHold) {
    parts.push('the first control_state already named another holder (lock taken before this hello: stale server, other client, or a first socket of this tab)');
  }
  if (control.length === 0) parts.push('no control socket was opened');
  if (control.length === 1 && control[0]?.frames.every((f) => f.dir === 'out')) {
    parts.push('hello sent but never answered');
  }
  if (summary['othersAtStart'] !== 'none') parts.push('other backend.api servers were alive (check the ports)');
  return parts.length === 0 ? 'none of the listed candidates fits: read the record' : parts.join('; ');
}

const batches = Math.ceil(RUNS / BATCH);
for (let b = 0; b < batches; b += 1) {
  const first = b * BATCH;
  const count = Math.min(BATCH, RUNS - first);
  test(`the lone tab on a fresh server holds control (runs ${String(first + 1)} to ${String(first + count)})`, async ({
    browser,
  }, testInfo) => {
    test.setTimeout(slow(60_000) * count);
    const events: RunResult[] = [];
    for (let i = 0; i < count; i += 1) {
      const result = await oneRun(first + i + 1, browser, testInfo);
      if (OUT !== '') appendFileSync(OUT, `${JSON.stringify(result.summary)}\n`, 'utf-8');
      if (result.event) {
        events.push(result);
        await testInfo.attach(`record-run-${String(result.run)}`, {
          body: result.record,
          contentType: 'text/plain',
        });
        await testInfo.attach(`summary-run-${String(result.run)}`, {
          body: JSON.stringify(result.summary, null, 2),
          contentType: 'application/json',
        });
        // The list reporter shortens attachments: print the record too.
        console.log(`--- THE EVENT, run ${String(result.run)} ---\n${result.record}\n${JSON.stringify(result.summary, null, 2)}`);
      }
    }
    expect(
      events.map((e) => `run ${String(e.run)}: ${JSON.stringify(e.summary['candidate'] ?? e.summary['exception'])}`),
      'runs in which the tab did not hold control 2 s after the page went live',
    ).toEqual([]);
  });
}
