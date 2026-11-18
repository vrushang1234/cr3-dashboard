import { expect, openLive, test, watch } from './fixtures.ts';
import { slow } from './slow.ts';
import { checkStopRegion, domState, everyKey, focusBody } from './helpers.ts';
import { enableArm, simSwitch, stopButtonOnTop } from './helpers2.ts';

const SIZES: [number, number][] = [
  [1280, 720],
  [1920, 1080],
];

test('E29 keys and overlays with the Phase 2 controls present', async ({ page, server }) => {
  const seen = watch(page);
  await openLive(page, server);
  await enableArm(page);
  await expect(page.getByTestId('viewer-model-check')).toHaveAttribute('data-status', 'ok');

  // E15 again: no key does anything, with the arm enabled and this tab holding control.
  await focusBody(page);
  const before = await domState(page);
  const requests = seen.requests.length;
  for (const key of everyKey()) await page.keyboard.press(key);
  await page.waitForTimeout(500);
  expect(await domState(page)).toBe(before);
  expect(seen.requests.length).toBe(requests);

  // With the Enable dialog open, Stop stays on top and no key confirms it.
  await page.getByTestId('disable').click();
  await expect(page.getByTestId('topbar-state')).toHaveAttribute('data-state', 'disabled', {
    timeout: slow(10_000),
  });
  await page.getByTestId('enable').click();
  await expect(page.getByTestId('confirm-enable')).toBeVisible();
  await checkStopRegion(page, SIZES);
  for (const size of SIZES) {
    await page.setViewportSize({ width: size[0], height: size[1] });
    expect(await stopButtonOnTop(page), `Stop on top with the dialog at ${String(size[0])}`).toBe(true);
  }
  const writesBefore = seen.writes().length;
  for (const key of ['Space', 'Enter', 'a', 'y', 'ArrowRight']) await page.keyboard.press(key);
  await page.waitForTimeout(300);
  expect(seen.writes().length, 'requests sent by the key presses').toBe(writesBefore);
  await page.keyboard.press('Escape');
  await expect(page.getByTestId('confirm-enable')).toHaveCount(0);

  // E16 again with the E-stop overlay up.
  await enableArm(page);
  await simSwitch(page, 'sim-drift');
  await simSwitch(page, 'sim-stop-ignored');
  await page.getByTestId('stop-button').click();
  await expect(page.getByTestId('estop-overlay')).toBeVisible({ timeout: slow(5_000) });
  await checkStopRegion(page, SIZES);
  for (const size of SIZES) {
    await page.setViewportSize({ width: size[0], height: size[1] });
    expect(await stopButtonOnTop(page), `Stop on top with the overlay at ${String(size[0])}`).toBe(true);
  }
  // Keys do not reach what is under the overlay.
  // (A focused Stop button is activated by Space or Enter like any button; focus is taken off it.)
  await focusBody(page);
  const writes = seen.writes().length;
  for (const key of ['Space', 'Enter', 'Tab', 'a']) await page.keyboard.press(key);
  await page.waitForTimeout(300);
  expect(seen.writes().slice(writes), 'requests sent by key presses under the overlay').toEqual([]);
});
