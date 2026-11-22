import { slow } from './slow.ts';
import { expect, type Page, type TestInfo } from '@playwright/test';
import type { Watch } from './fixtures.ts';

/** The state name shown in the top bar. */
export function stateOf(page: Page): ReturnType<Page['getByTestId']> {
  return page.getByTestId('topbar-state');
}

/** Waits until the page says this tab holds control (the server says so only once it accepts actions). */
export async function settleControl(page: Page): Promise<void> {
  await expect(page.getByTestId('topbar-control')).toHaveAttribute('data-you-hold', 'true');
  await expect(page.getByText('Control is being set up for this tab.')).toHaveCount(0);
}

const CONTROL_ROW = ['power-on', 'enable', 'disable', 'clear-errors'] as const;

/**
 * What the Control panel's words show now against its buttons (`ui.md` 6.3): '' when they agree
 * with an arrived state, else what does not. With `control-hint` showing L words the four state
 * hints are absent; otherwise each button of the row is disabled exactly when its hint is shown,
 * and no hint says that no state has arrived yet.
 */
async function hintsDisagree(page: Page): Promise<string> {
  return page.evaluate((row) => {
    const text = (id: string): string | null => {
      const el = document.querySelector(`[data-testid="${id}"]`);
      return el === null ? null : (el.textContent ?? '').trim();
    };
    const general = text('control-hint');
    const out: string[] = [];
    for (const id of row) {
      const hint = text(`control-hint-${id}`);
      if (hint !== null && /not reporting fresh data/.test(hint)) out.push(`${id}: no state yet`);
      if (general !== null && general !== '') {
        if (hint !== null && hint !== '') out.push(`${id}: a hint beside the L words`);
        continue;
      }
      const button = document.querySelector<HTMLButtonElement>(`[data-testid="${id}"]`);
      const shown = hint !== null && hint !== '';
      if (button !== null && button.disabled !== shown) {
        out.push(`${id}: disabled ${String(button.disabled)}, hint ${shown ? 'shown' : 'absent'}`);
      }
    }
    return out.join('; ');
  }, CONTROL_ROW);
}

/**
 * BOARD.md ruling 170(a): a layout test measures only after the state its layout depends on has
 * arrived. The top bar shows `state` (any arrived state when not given) and the Control panel's
 * words are those of that state: the L words, or the hints of the buttons that the state
 * disables. Without this a test measured a page whose hints had not appeared yet.
 */
export async function layoutSettled(page: Page, state?: string): Promise<void> {
  await expect(stateOf(page)).toHaveAttribute('data-state', state ?? /^[a-z_]+$/, { timeout: slow(10_000) });
  await expect
    .poll(async () => hintsDisagree(page), {
      message: 'the Control panel shows the words of the arrived state',
      timeout: slow(10_000),
    })
    .toBe('');
}

/** Press Enable and confirm in the dialog; waits for the arm to be enabled. */
export async function enableArm(page: Page): Promise<void> {
  await settleControl(page);
  await page.getByTestId('enable').click();
  const dialog = page.getByTestId('confirm-enable');
  const refused = page.getByTestId('control-error');
  await expect(dialog.or(refused)).toBeVisible();
  if (await refused.isVisible()) {
    const holder = (await page.getByTestId('topbar-control').textContent()) ?? '';
    throw new Error(
      `Enable was refused: ${(await refused.textContent()) ?? ''} (top bar says: ${holder})`,
    );
  }
  await expect(dialog).toBeVisible();
  await page.getByTestId('confirm-dialog').getByRole('button', { name: 'Enable' }).click();
  await expect(stateOf(page)).toHaveAttribute('data-state', 'enabled_idle', { timeout: slow(10_000) });
  // The operation's own status line settles a moment after the state (on a slow machine E29 saw
  // it still pending); callers that compare the page before and after must not catch it changing.
  await expect(page.locator('[data-testid="operation-status"][data-pending="true"]')).toHaveCount(0, {
    timeout: slow(10_000),
  });
}

/** Flip one of the Simulator panel's switches. */
export async function simSwitch(page: Page, testId: string): Promise<void> {
  await page.getByTestId(testId).getByRole('switch').click();
}

/** True when the element on top at the centre of the Stop button is the button (or inside it). */
export async function stopButtonOnTop(page: Page): Promise<boolean> {
  return page.evaluate(() => {
    const button = document.querySelector('[data-testid="stop-button"]');
    if (button === null) return false;
    const r = button.getBoundingClientRect();
    const top = document.elementFromPoint(r.x + r.width / 2, r.y + r.height / 2);
    return top !== null && button.contains(top);
  });
}

/** Names (lower case, as the fake robot records them) of every command it has received. */
export async function receivedNames(
  server: { received: () => Promise<{ name: string }[]> },
): Promise<string[]> {
  return (await server.received()).map((c) => c.name);
}

/** True when any part of the element with this test id is inside the window. */
export async function inWindow(page: Page, testId: string): Promise<boolean> {
  return page.evaluate((id) => {
    const el = document.querySelector(`[data-testid="${id}"]`);
    if (el === null) return false;
    const r = el.getBoundingClientRect();
    return r.bottom > 0 && r.top < window.innerHeight && r.right > 0 && r.left < window.innerWidth;
  }, testId);
}

/**
 * Scroll the plots panel into view, as a person would, and wait until the plots are being fed.
 * The plots are fed only while their panel is on screen, and where it sits depends on how tall the
 * page is, so no test may count on it being visible at load. `block: 'end'` leaves as much of the
 * page above it in view as the window allows (E18 needs the 3D view in view as well).
 */
export async function showPlots(page: Page, block: 'nearest' | 'end' = 'nearest'): Promise<void> {
  await page.getByTestId('panel-plots').evaluate((el, b) => {
    el.scrollIntoView({ block: b });
  }, block);
  await expect.poll(() => inWindow(page, 'plot-angle')).toBe(true);
  const samples = async (): Promise<number> =>
    Number(await page.getByTestId('plot-angle').getAttribute('data-samples'));
  const first = await samples();
  await expect.poll(samples, { timeout: slow(10_000) }).toBeGreaterThan(first + 1);
}

/**
 * What the page looked like when a test failed, attached as `page-state`: the document's and the
 * main region's scroll positions, the window's size, the box of the panel and of the plot named by
 * `ids`, whether each is inside the window, the plot's sample and gap counts, and the last frames of
 * every WebSocket of the page in both directions (the frame capture of `phase2-lock-chase.spec.ts`,
 * ruling 154(a)). Reads the page only; a page that has gone is reported as such.
 */
export async function attachPageState(
  page: Page,
  testInfo: TestInfo,
  seen: Watch,
  ids: { panel: string; plot: string } = { panel: 'panel-plots', plot: 'plot-angle' },
): Promise<void> {
  const lines: string[] = [];
  try {
    const state = await page.evaluate(({ panel, plot }) => {
      const box = (id: string): unknown => {
        const el = document.querySelector(`[data-testid="${id}"]`);
        if (el === null) return null;
        const r = el.getBoundingClientRect();
        return { top: r.top, bottom: r.bottom, left: r.left, right: r.right, width: r.width, height: r.height };
      };
      const main = document.querySelector('.app-shell__main');
      const scroller = document.scrollingElement;
      const plotEl = document.querySelector(`[data-testid="${plot}"]`);
      return {
        window: { innerWidth: window.innerWidth, innerHeight: window.innerHeight, scrollX: window.scrollX, scrollY: window.scrollY },
        document: {
          scrollTop: scroller?.scrollTop ?? null,
          scrollHeight: document.documentElement.scrollHeight,
          clientHeight: document.documentElement.clientHeight,
          scrollWidth: document.documentElement.scrollWidth,
          clientWidth: document.documentElement.clientWidth,
        },
        main:
          main === null
            ? null
            : { scrollTop: main.scrollTop, scrollHeight: main.scrollHeight, clientHeight: main.clientHeight },
        topbarTop: document.querySelector('.app-shell__topbar')?.getBoundingClientRect().top ?? null,
        panelBox: box(panel),
        plotBox: box(plot),
        plotSamples: plotEl?.getAttribute('data-samples') ?? null,
        plotGaps: plotEl?.getAttribute('data-gaps') ?? null,
        hasFocus: document.hasFocus(),
        visibility: document.visibilityState,
        topState: document.querySelector('[data-testid="topbar-state"]')?.getAttribute('data-state') ?? null,
      };
    }, ids);
    lines.push(JSON.stringify(state, null, 1));
  } catch (error) {
    lines.push(`the page could not be read: ${String(error)}`);
  }
  for (const socket of seen.sockets) {
    const path = new URL(socket.url()).pathname;
    const received = seen.frames(path);
    const sent = seen.sent(path);
    lines.push(`--- ${path}: ${String(received.length)} frames received, ${String(sent.length)} sent; the last 25 of each ---`);
    for (const f of received.slice(-25)) lines.push(`in  ${f.t.toFixed(0)} ${JSON.stringify(f.data).slice(0, 220)}`);
    for (const f of sent.slice(-25)) lines.push(`out ${f.t.toFixed(0)} ${JSON.stringify(f.data).slice(0, 220)}`);
  }
  await testInfo.attach('page-state', { body: lines.join('\n'), contentType: 'text/plain' });
}
