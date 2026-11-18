import { slow } from './slow.ts';
import { expect, type Page } from '@playwright/test';

/** The state name shown in the top bar. */
export function stateOf(page: Page): ReturnType<Page['getByTestId']> {
  return page.getByTestId('topbar-state');
}

/** Waits until the page says this tab holds control (the server says so only once it accepts actions). */
export async function settleControl(page: Page): Promise<void> {
  await expect(page.getByTestId('topbar-control')).toHaveAttribute('data-you-hold', 'true');
  await expect(page.getByText('Control is being set up for this tab.')).toHaveCount(0);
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
