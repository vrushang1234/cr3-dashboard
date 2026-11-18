import { mkdtempSync } from 'node:fs';
import { tmpdir } from 'node:os';
import { join } from 'node:path';
import { expect, pickPort, SimServer, test } from './fixtures.ts';
import { slow } from './slow.ts';
import { removeFolder } from './processes.ts';

/**
 * Regression for the lock race: right after load the page used to offer Enable while the server
 * still refused lock-requiring requests ("Another browser tab holds control", about one load in
 * four). Each round loads the page on a fresh server and presses Enable the moment the page
 * offers it, with no pause.
 */
test('the first lock-requiring action, the moment it is offered, is accepted', async ({
  context,
}, testInfo) => {
  test.setTimeout(slow(120_000));
  const rounds = 24;
  for (let round = 0; round < rounds; round += 1) {
    const dir = mkdtempSync(join(tmpdir(), 'cr3-e2e-race-'));
    const server = new SimServer(await pickPort(), dir, 'config.yaml');
    const page = await context.newPage();
    try {
      await server.start();
      await page.goto(server.url);
      await expect(page.getByTestId('enable')).toBeEnabled({ timeout: slow(10_000) });
      await page.getByTestId('enable').click();
      const dialog = page.getByTestId('confirm-enable');
      const refused = page.getByTestId('control-error');
      await expect(dialog.or(refused), `round ${String(round)}`).toBeVisible();
      expect(await refused.count(), `round ${String(round)}: Enable refused`).toBe(0);
    } catch (error) {
      // The test body is still running, so its status is not set yet: attach on any exception.
      await server.attachDiagnostics(testInfo, true);
      throw error;
    } finally {
      await page.close();
      await server.stop();
      removeFolder(dir);
    }
  }
});
