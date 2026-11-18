import { expect, type Page } from '@playwright/test';

/**
 * Every `data-*` attribute of every element that has a `data-testid`, as one string, leaving out
 * the values that change by themselves while the page is open (readings, counters, staleness, log rows).
 */
export async function domState(page: Page): Promise<string> {
  return page.evaluate(() => {
    const skip = new Set([
      'data-testid',
      'data-value',
      'data-samples',
      'data-gaps',
      'data-lag-ms',
      'data-packet-rate-hz',
      'data-error-mm',
      'data-backlog-events',
      'data-resync-events',
      'data-reconnects',
      'data-seq',
      // Staleness is a function of the clock (core.md 4.3, F1: no packet for 100 ms): on a
      // starved machine the page or the server stalls for longer than that with no key pressed.
      'data-stale',
    ]);
    const lines: string[] = [];
    for (const el of document.querySelectorAll('[data-testid]')) {
      const id = el.getAttribute('data-testid') ?? '';
      if (id === 'log-entry' || el.closest('[data-testid="panel-log"]') !== null) continue;
      const attrs = el
        .getAttributeNames()
        .filter((n) => n.startsWith('data-') && !skip.has(n))
        .map((n) => `${n}=${el.getAttribute(n) ?? ''}`);
      lines.push(`${id} ${attrs.join(' ')}`);
    }
    return lines.join('\n');
  });
}

/** The elements on top of the Stop region (it must have none) at the current viewport. */
export async function coveringStopRegion(page: Page): Promise<string[]> {
  return page.evaluate(() => {
    const region = document.querySelector('[data-testid="stop-region"]');
    if (region === null) return ['no stop-region'];
    const r = region.getBoundingClientRect();
    const bad: string[] = [];
    for (let i = 0; i <= 4; i += 1) {
      for (let j = 0; j <= 2; j += 1) {
        const px = r.x + 1 + ((r.width - 2) * i) / 4;
        const py = r.y + 1 + ((r.height - 2) * j) / 2;
        const top = document.elementFromPoint(px, py);
        if (top === null || !region.contains(top)) {
          bad.push(`${px.toFixed(0)},${py.toFixed(0)}: ${top?.outerHTML.slice(0, 80) ?? 'null'}`);
        }
      }
    }
    return bad;
  });
}

/** True when the page text has a sentence that calls Stop a safety function. */
export async function stopCalledSafety(page: Page): Promise<string[]> {
  const text = await page.evaluate(() => document.body.innerText);
  const sentences = text.split(/(?<=[.!?])\s+|\n+/);
  // A sentence about the physical emergency stop ("The physical E-stop is the safety device.")
  // is the right way round; a sentence that joins the software Stop and safety, unless it denies
  // it, is the fault.
  return sentences.filter(
    (s) =>
      /\bstop\b/i.test(s) &&
      /\bsafety\b/i.test(s) &&
      !/e-stop|emergency|physical/i.test(s) &&
      !/\b(not|no)\b/i.test(s),
  );
}

/**
 * E16: the Stop region is present at each size, on top, holds no button except Stop itself, and
 * the page never calls Stop a safety function.
 */
export async function checkStopRegion(page: Page, sizes: [number, number][]): Promise<void> {
  for (const [width, height] of sizes) {
    const label = `${String(width)}x${String(height)}`;
    await page.setViewportSize({ width, height });
    const region = page.getByTestId('stop-region');
    await expect(region, label).toBeVisible();
    const box = await region.boundingBox();
    expect(box, `stop-region box at ${label}`).not.toBeNull();
    const b = box as { x: number; y: number; width: number; height: number };
    expect(b.x).toBeGreaterThanOrEqual(0);
    expect(b.y).toBeGreaterThanOrEqual(0);
    expect(b.x + b.width).toBeLessThanOrEqual(width + 0.5);
    expect(b.y + b.height).toBeLessThanOrEqual(height + 0.5);
    expect(await coveringStopRegion(page), `elements on top of the Stop region at ${label}`).toEqual(
      [],
    );
    const buttons = await region
      .locator('button, [role="button"], input[type="button"], input[type="submit"]')
      .evaluateAll((els) =>
        els.map((e) => e.getAttribute('data-testid') ?? e.outerHTML.slice(0, 60)),
      );
    expect(buttons.filter((id) => id !== 'stop-button'), `buttons in the region at ${label}`).toEqual(
      [],
    );
  }
  expect(await stopCalledSafety(page)).toEqual([]);
}

/** Every key E15 presses with focus on the body. */
export function everyKey(): string[] {
  const letters = 'abcdefghijklmnopqrstuvwxyz'.split('');
  const upper = letters.map((l) => `Shift+${l.toUpperCase()}`);
  const digits = '0123456789'.split('');
  return [
    ...letters,
    ...upper,
    ...digits,
    'Space',
    'Enter',
    'Escape',
    'ArrowUp',
    'ArrowDown',
    'ArrowLeft',
    'ArrowRight',
  ];
}

/** Take focus off every control, so key presses go to the body. */
export async function focusBody(page: Page): Promise<void> {
  await page.evaluate(() => {
    const active = document.activeElement;
    if (active instanceof HTMLElement) active.blur();
  });
}
