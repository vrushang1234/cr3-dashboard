import { existsSync, readdirSync, readFileSync } from 'node:fs';
import { basename, dirname } from 'node:path';
import { expect, openLive, test, watch } from './fixtures.ts';
import { slow } from './slow.ts';
import { readZip } from './zip.ts';

// Plots and the 3D view must be on screen for the self-test to count them (E10).
test.use({ viewport: { width: 1280, height: 1500 } });

test('E08 record 6 s with a label', async ({ page, server }) => {
  await openLive(page, server);
  await page.getByTestId('record-label').fill('e2e-run');
  const tClick = performance.now();
  await page.getByTestId('record-start').click();
  const status = page.getByTestId('record-status');
  await expect(status).toHaveAttribute('data-status', 'recording');
  const path = (await page.getByTestId('record-path').textContent()) ?? '';
  expect(path).toContain('e2e-run');

  // Rows rise while the robot sends. The robot's own packet count is the reference: a loaded
  // machine may send fewer than 125 a second, and the test must not depend on that rate.
  const rows = async (): Promise<number> =>
    Number((await page.getByTestId('record-rows').textContent()) ?? '0');
  await expect.poll(rows, { timeout: slow(15_000) }).toBeGreaterThan(20);
  const sentAtStart = (await server.snapshot()).packets_sent_total;
  await expect(page.getByTestId('record-dropped')).toHaveAttribute('data-count', '0');

  // Stop 6 s after the click on Start.
  await expect
    .poll(() => performance.now() - tClick, { timeout: slow(10_000), intervals: [50] })
    .toBeGreaterThan(6_000);
  const sentBeforeStop = (await server.snapshot()).packets_sent_total;
  await page.getByTestId('record-stop').click();
  await expect(status).toHaveAttribute('data-status', 'idle');
  const sentAfterStop = (await server.snapshot()).packets_sent_total;

  // The CSV exists with the 56-column header. Every packet the product received while recording
  // is in the file and none was dropped: the row count lies between what the robot sent from
  // the moment recording was seen running to just before Stop (less a margin for packets in
  // flight) and what it sent from the click on Start to after Stop.
  expect(existsSync(path), path).toBe(true);
  const lines = readFileSync(path, { encoding: 'utf-8' }).split(/\r?\n/).filter((l) => l !== '');
  const header = (lines[0] ?? '').split(',');
  expect(header).toHaveLength(56);
  const fileRows = lines.length - 1;
  console.log(
    `E08 rows in file ${String(fileRows)}; robot sent ${String(sentBeforeStop - sentAtStart)} ` +
      `between observing the recording and Stop, ${String(sentAfterStop)} in all`,
  );
  const margin = 40;
  expect(fileRows).toBeGreaterThanOrEqual(sentBeforeStop - sentAtStart - margin);
  expect(fileRows).toBeLessThanOrEqual(sentAfterStop);
  expect(fileRows).toBeGreaterThan(20);

  // The list shows it, with no dropped rows.
  const name = basename(path);
  const row = page.locator(`[data-testid="record-item"][data-name="${name}"]`);
  await expect(row).toHaveCount(1);
  await expect(row).toContainText('complete');
  await expect(page.getByTestId('record-list')).toHaveAttribute('data-count', '1');
  const cells = (await row.locator('td').allTextContents()).map((c) => c.trim());
  expect(cells[4], 'dropped rows column').toBe('0');

  // Delete removes the files.
  const stem = name.replace(/\.csv$/, '');
  await row.getByTestId('record-delete').click();
  await page.getByRole('alertdialog').getByRole('button', { name: 'Delete' }).click();
  await expect(page.getByTestId('record-list')).toHaveAttribute('data-count', '0');
  expect(existsSync(path)).toBe(false);
  expect(readdirSync(dirname(path)).filter((f) => f.startsWith(stem))).toEqual([]);
});

test('E09 save diagnostics with a note', async ({ page, server }) => {
  await openLive(page, server);
  await page.getByTestId('diagnostics-note').fill('e2e note: bench check');
  await page.getByTestId('diagnostics-save').click();
  const shown = page.getByTestId('diagnostics-path');
  await expect(shown).toBeVisible();
  const path = (await shown.textContent()) ?? '';
  expect(path).toMatch(/\.zip$/);
  expect(existsSync(path), path).toBe(true);
  const members = readZip(path);
  const manifest = members.get('manifest.json');
  expect(manifest, [...members.keys()].join(', ')).toBeDefined();
  expect(JSON.stringify(JSON.parse((manifest as Buffer).toString('utf-8')))).toContain(
    'e2e note: bench check',
  );
});

test('E10 self-test of 10 s', async ({ page, server }) => {
  const seen = watch(page);
  await openLive(page, server);
  await page.getByTestId('panel-plots').scrollIntoViewIfNeeded();
  const started = await server.api('POST', '/selftest', { duration_s: 10 });
  expect(started.status).toBe(202);
  await expect(page.getByTestId('selftest-progress')).toHaveAttribute('data-running', 'true', {
    timeout: slow(5_000),
  });
  const t0 = performance.now();
  const result = page.getByTestId('selftest-result');
  await expect(result).toBeVisible({ timeout: slow(30_000) });
  const verdict = await result.getAttribute('data-verdict');
  // The check values on the page, for the log and for the consistency rule (core.md 13.3).
  const checks = page.getByTestId('selftest-check');
  const shown = (await checks.allInnerTexts()).map((t) => t.replace(/\s+/g, ' ').trim());
  console.log(`E10 verdict ${String(verdict)}\n${shown.join('\n')}`);
  const anyFailed = (await checks.locator('td:last-child').allInnerTexts()).some(
    (t) => t.trim() === 'fail',
  );
  // `fail` exactly when a check on the page failed.
  expect(verdict === 'fail', `verdict ${String(verdict)} against checks:\n${shown.join('\n')}`).toBe(
    anyFailed,
  );
  expect(['pass', 'fail', 'incomplete']).toContain(verdict);
  // A shared virtual machine may fail a timing check; elsewhere the run must not fail.
  if (process.env['CI'] === undefined || process.env['CI'] === '') {
    expect(['pass', 'incomplete'], `verdict ${String(verdict)}`).toContain(verdict);
  }
  // The ping interval on the control socket was about 100 ms while it ran.
  const pings = seen
    .sent('/ws/control')
    .filter((f) => f.data['type'] === 'ping' && f.t > t0 - 9_000)
    .map((f) => f.t);
  const during = pings.filter((t) => t > t0 - 8_000);
  const gaps = during.slice(1).map((t, i) => t - (during[i] as number)).sort((a, b) => a - b);
  const median = gaps[Math.floor(gaps.length / 2)] as number;
  console.log(`E10 ${String(gaps.length)} ping gaps, median ${String(median)} ms`);
  // Timing of the browser's own timers: a shared virtual machine cannot promise it.
  if (process.env['CI'] === undefined || process.env['CI'] === '') {
    expect(gaps.length).toBeGreaterThan(40);
    expect(median).toBeGreaterThan(85);
    expect(median).toBeLessThan(115);
  } else {
    expect(gaps.length).toBeGreaterThan(5);
  }
});
