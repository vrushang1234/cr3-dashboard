import { cpus, loadavg } from 'node:os';
import type { Browser, BrowserContext, Page, TestInfo, WebSocket } from '@playwright/test';

/**
 * The frame capture of every browser test (BOARD.md ruling 154(a)): what the chase of the tab that
 * never held control recorded (`phase2-lock-chase.spec.ts`), kept for every test and attached to
 * the report of every test that did not end as expected, so that the next occurrence of a rare
 * failure anywhere explains itself. Passing tests attach nothing.
 *
 * Recorded from the start of the test, with the time in ms since then:
 *  - every page of every browser context the test used (the `context` fixture, `context.newPage`,
 *    `browser.newContext`, `browser.newPage`): created, navigated, closed, crashed;
 *  - every frame of every WebSocket of those pages, both directions, and each socket's creation,
 *    close and error; the client ids in them replaced by their label `tab-xxxx` (an id is a secret
 *    between a tab and the server, ruling 5);
 *  - the label each hello carried, and every `control_state`'s holder for each robot;
 *  - the page's console messages, page errors and failed requests;
 *  - the page's own stalls (a 10 ms timer that notes every gap over 40 ms, and long tasks), and
 *    the machine's load average and cores at the start and at the end, so that "load" is never
 *    claimed without a measured stall (ruling 82).
 *
 * Bounded: at most `MAX_LINES` lines are kept (the oldest dropped, and counted), each at most
 * `MAX_TEXT` characters.
 */

const MAX_LINES = 6000;
const MAX_TEXT = 600;
const STALL_MS = 40;
const UUID = /[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}/gi;
const STALL_TAG = 'cr3-frame-capture-stall';
// The server's token and a confirmation's token are secrets too: their values are not recorded.
const TOKEN = /("(?:token|confirm_token)"\s*:\s*")[^"]*"/g;

/** The label of a client id, as the chase names it. */
export function label(id: string): string {
  return `tab-${id.slice(0, 4)}`;
}

/** `text` with every UUID replaced by its label and the value of every token removed. */
export function redact(text: string): string {
  return text.replace(UUID, (id) => label(id)).replace(TOKEN, '$1(token)"');
}

/**
 * Runs in every page before its own scripts: notes every gap of a 10 ms timer above `STALL_MS`
 * and every long task, on the console at debug level (so it reaches the capture even from a page
 * the test closed) and in `window.__cr3Stall` (read at the end where the page is still open).
 */
export const STALL_PROBE = `
(() => {
  const w = window;
  if (w.__cr3Stall) return;
  const s = { maxGapMs: 0, gaps: 0, longTasks: 0, longTaskMaxMs: 0 };
  w.__cr3Stall = s;
  let last = performance.now();
  setInterval(() => {
    const now = performance.now();
    const gap = now - last - 10;
    last = now;
    if (gap > s.maxGapMs) s.maxGapMs = gap;
    if (gap > ${String(STALL_MS)}) {
      s.gaps += 1;
      console.debug('${STALL_TAG} timer ' + gap.toFixed(1) + ' ms late');
    }
  }, 10);
  try {
    new PerformanceObserver((list) => {
      for (const e of list.getEntries()) {
        s.longTasks += 1;
        if (e.duration > s.longTaskMaxMs) s.longTaskMaxMs = e.duration;
        console.debug('${STALL_TAG} long task ' + e.duration.toFixed(1) + ' ms');
      }
    }).observe({ type: 'longtask', buffered: true });
  } catch (e) { /* no long task support */ }
})();
`;

interface Holder {
  robot: string;
  holder: string | null;
  youHold: boolean;
}

export class FrameCapture {
  private readonly t0 = performance.now();
  private readonly lines: string[] = [];
  private dropped = 0;
  private readonly contexts = new WeakSet<BrowserContext>();
  private readonly pages = new WeakSet<Page>();
  private readonly openPages: { page: Page; name: string }[] = [];
  private pageCount = 0;
  private socketCount = 0;
  private readonly helloLabels: string[] = [];
  private readonly holders: { t: number; page: string; holder: Holder }[] = [];
  private pageStalls = 0;
  private readonly loadAtStart = loadavg();

  private rel(): string {
    return (Math.round((performance.now() - this.t0) * 10) / 10).toFixed(1).padStart(9);
  }

  private log(text: string): void {
    if (this.lines.length >= MAX_LINES) {
      this.lines.shift();
      this.dropped += 1;
    }
    this.lines.push(`${this.rel()} ms  ${redact(text).slice(0, MAX_TEXT)}`);
  }

  /** Watch a context: its pages now and every page it opens later. */
  async watchContext(context: BrowserContext): Promise<void> {
    if (this.contexts.has(context)) return;
    this.contexts.add(context);
    context.on('page', (page) => {
      this.watchPage(page);
    });
    for (const page of context.pages()) this.watchPage(page);
    try {
      await context.addInitScript(STALL_PROBE);
    } catch (error) {
      this.log(`stall probe not installed in a context: ${String(error)}`);
    }
  }

  /** Watch one page (also called for a page whose context is watched). */
  watchPage(page: Page): void {
    if (this.pages.has(page)) return;
    this.pages.add(page);
    const name = `page#${String(this.pageCount)}`;
    this.pageCount += 1;
    this.openPages.push({ page, name });
    if (!this.contexts.has(page.context())) {
      // a page of a context made before the capture: its init script is added here
      void page.addInitScript(STALL_PROBE).catch(() => undefined);
    }
    this.log(`${name} created`);
    page.on('framenavigated', (frame) => {
      if (frame === page.mainFrame()) this.log(`${name} navigated: ${frame.url()}`);
    });
    page.on('close', () => {
      this.log(`${name} closed`);
    });
    page.on('crash', () => {
      this.log(`${name} CRASHED`);
    });
    page.on('console', (message) => {
      const text = message.text();
      if (text.startsWith(STALL_TAG)) {
        this.pageStalls += 1;
        this.log(`${name} STALL ${text.slice(STALL_TAG.length + 1)}`);
        return;
      }
      this.log(`${name} console.${message.type()}: ${text}`);
    });
    page.on('pageerror', (error) => {
      this.log(`${name} pageerror: ${error.message}`);
    });
    page.on('requestfailed', (request) => {
      this.log(`${name} requestfailed: ${request.method()} ${request.url()} ${request.failure()?.errorText ?? ''}`);
    });
    page.on('websocket', (socket) => {
      this.watchSocket(name, socket);
    });
  }

  private watchSocket(pageName: string, socket: WebSocket): void {
    const name = `${pageName} ws#${String(this.socketCount)} ${new URL(socket.url()).pathname}`;
    this.socketCount += 1;
    this.log(`${name} created`);
    const take = (dir: 'in' | 'out', payload: string | Buffer): void => {
      const text = typeof payload === 'string' ? payload : payload.toString();
      this.log(`${name} ${dir === 'in' ? '<-' : '->'} ${text}`);
      try {
        const data = JSON.parse(text) as Record<string, unknown>;
        if (dir === 'out' && data['type'] === 'hello' && typeof data['client_id'] === 'string') {
          this.helloLabels.push(`${name}:${label(data['client_id'])}`);
        }
        if (dir === 'in' && data['type'] === 'control_state') {
          const lock = (data['lock'] ?? {}) as Record<string, unknown>;
          this.holders.push({
            t: performance.now() - this.t0,
            page: pageName,
            holder: {
              robot: String(data['robot_id']),
              holder: typeof lock['holder_label'] === 'string' ? lock['holder_label'] : null,
              youHold: data['you_hold'] === true,
            },
          });
        }
      } catch {
        // not JSON: logged as text above
      }
    };
    socket.on('framesent', (frame) => {
      take('out', frame.payload);
    });
    socket.on('framereceived', (frame) => {
      take('in', frame.payload);
    });
    socket.on('socketerror', (error) => {
      this.log(`${name} error ${error}`);
    });
    socket.on('close', () => {
      this.log(`${name} closed`);
    });
  }

  /** Read the stall summary of every page still open (before the contexts are closed). */
  async readOpenPages(): Promise<void> {
    for (const { page, name } of this.openPages) {
      if (page.isClosed()) continue;
      try {
        const stall = await page.evaluate(
          () => (window as unknown as { __cr3Stall?: Record<string, number> }).__cr3Stall ?? null,
        );
        this.log(`${name} stall summary: ${JSON.stringify(stall)}`);
      } catch (error) {
        this.log(`${name} stall summary not readable: ${String(error)}`);
      }
    }
  }

  /** The record as text: a summary, then every line. */
  text(): string {
    const loadAtEnd = loadavg();
    const holderLines = this.holders.map(
      (h) =>
        `${(Math.round(h.t * 10) / 10).toFixed(1).padStart(9)} ms  ${h.page} ${h.holder.robot}: holder ${h.holder.holder ?? '-'}${h.holder.youHold ? ' (you)' : ''}`,
    );
    return [
      `pages ${String(this.pageCount)}, sockets ${String(this.socketCount)}, page stalls over ${String(STALL_MS)} ms: ${String(this.pageStalls)}`,
      `load average at start ${this.loadAtStart.map((v) => v.toFixed(2)).join(' ')}, at end ${loadAtEnd.map((v) => v.toFixed(2)).join(' ')}, cores ${String(cpus().length)}`,
      `hello labels: ${this.helloLabels.length === 0 ? 'none' : this.helloLabels.join(', ')}`,
      '--- control_state holders ---',
      ...(holderLines.length === 0 ? ['none'] : holderLines),
      `--- every line (${String(this.lines.length)} kept, ${String(this.dropped)} oldest dropped) ---`,
      ...this.lines,
    ].join('\n');
  }

  /** Attach the record when the test did not end as expected; passing tests attach nothing. */
  async attachIfFailed(testInfo: TestInfo): Promise<void> {
    if (testInfo.status === testInfo.expectedStatus) return;
    const body = this.text();
    await testInfo.attach('frame-capture', { body, contentType: 'text/plain' });
    // The list reporter shortens attachments, and a CI run keeps no report: print the tail there.
    if (process.env['CI'] !== undefined) {
      const lines = body.split('\n');
      console.log(`--- frame capture of failed test "${testInfo.title}" (last ${String(Math.min(lines.length, 300))} of ${String(lines.length)} lines) ---`);
      for (const line of lines.slice(-300)) console.log(`  | ${line}`);
    }
  }
}

/** The capture of the running test (one test at a time per worker). */
let current: FrameCapture | null = null;

export function setCurrentCapture(capture: FrameCapture | null): void {
  current = capture;
}

const wrapped = new WeakSet<Browser>();

/** Make every context and page the browser opens during a test part of that test's capture. */
export function wrapBrowser(browser: Browser): void {
  if (wrapped.has(browser)) return;
  wrapped.add(browser);
  const newContext = browser.newContext.bind(browser);
  const newPage = browser.newPage.bind(browser);
  browser.newContext = async (...args: Parameters<Browser['newContext']>): Promise<BrowserContext> => {
    const context = await newContext(...args);
    await current?.watchContext(context);
    return context;
  };
  browser.newPage = async (...args: Parameters<Browser['newPage']>): Promise<Page> => {
    const page = await newPage(...args);
    current?.watchPage(page);
    return page;
  };
}
