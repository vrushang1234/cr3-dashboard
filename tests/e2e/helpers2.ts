import { expect, type Page } from '@playwright/test';

/** The state name shown in the top bar. */
export function stateOf(page: Page): ReturnType<Page['getByTestId']> {
  return page.getByTestId('topbar-state');
}

/**
 * Known defect, reported: for about 1.5 s after the page loads the top bar already says "You have
 * control" and the buttons are enabled, but the server still refuses a lock-requiring request
 * ("Another browser tab holds control of this robot", seen in about half of the runs). A fixed
 * pause is the only way to avoid it here, because the page shows no sign that the lock has
 * settled. Remove it when the UI or server is fixed.
 */
export async function settleControl(page: Page): Promise<void> {
  await expect(page.getByTestId('topbar-control')).toHaveAttribute('data-you-hold', 'true');
  await page.waitForTimeout(2_000);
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
  await expect(stateOf(page)).toHaveAttribute('data-state', 'enabled_idle', { timeout: 10_000 });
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
