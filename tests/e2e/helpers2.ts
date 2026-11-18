import { expect, type Page } from '@playwright/test';

/** The state name shown in the top bar. */
export function stateOf(page: Page): ReturnType<Page['getByTestId']> {
  return page.getByTestId('topbar-state');
}

/** Press Enable and confirm in the dialog; waits for the arm to be enabled. */
export async function enableArm(page: Page): Promise<void> {
  await page.getByTestId('enable').click();
  await expect(page.getByTestId('confirm-enable')).toBeVisible();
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
