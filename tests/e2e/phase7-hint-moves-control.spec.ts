import { expect, test } from './fixtures.ts';
import { atRest } from './motion-helpers.ts';
import { pointRow, twoPointsAndEnable } from './phase4-helpers.ts';
import { slow } from './slow.ts';

/**
 * A FINDING against the page (BOARD.md ruling 183(c)), kept as a strict expected failure: the
 * Points panel's hint "The arm is not at rest." takes a row of its own, so the hold-to-run button
 * `goto-run` is about 24 px lower while the hint is shown than while it is not. A press begun when
 * the hint goes misses the button. `test.fail` is strict: once the page keeps the button still,
 * the comparison passes, the second test fails, and its marker is removed with the correction
 * (T7.19).
 *
 * How only the comparison is the expected failure: `test.fail` covers a whole test body, so the
 * work is split in two tests of one serial group. The first (ordinary) does the setup and both
 * measurements with `expect`s: if the hint never shows or the button is missing, it fails for
 * real, and Playwright then skips the second. The second holds nothing but the comparison of the
 * two numbers the first took.
 */
test.use({ serverConfig: 'config-motion.yaml' });
test.describe.configure({ mode: 'serial' });

const measured: { withoutHintY: number | null; withHintY: number | null } = { withoutHintY: null, withHintY: null };

test('measure: the hold-to-run button at rest without the Points hint, and while the hint is shown', async ({
  page,
  server,
}) => {
  test.setTimeout(slow(90_000));
  measured.withoutHintY = null;
  measured.withHintY = null;
  await twoPointsAndEnable(page, server); // the arm is at B, enabled
  await pointRow(page, 'A').getByTestId('point-plan-joint').click();
  await expect(page.getByTestId('goto-plan')).toHaveAttribute('data-status', 'ready', { timeout: slow(15_000) });
  const run = page.getByTestId('goto-run');
  await expect(run).toBeEnabled();
  const hint = page.getByTestId('points-hint');

  // At rest, no hint: the box, after the Points view's refresh has had its time.
  await run.scrollIntoViewIfNeeded();
  await page.waitForTimeout(400);
  await expect(hint).toHaveCount(0);
  const withoutHint = await run.boundingBox();
  expect(withoutHint, 'goto-run has a box at rest').not.toBeNull();

  // Run: the arm moves and the hint comes; read the box while it is up, then release.
  // A raw press on purpose: this test's own point is the move the press brings with it (the helper's
  // check after the press would throw on the very fault measured here). The box was still at 400 ms.
  const at = withoutHint as { x: number; y: number; width: number; height: number };
  await page.mouse.move(at.x + at.width / 2, at.y + at.height / 2);
  await page.mouse.down();
  let withHint: { y: number } | null = null;
  try {
    await expect(hint).toBeVisible({ timeout: slow(10_000) });
    await expect(hint).toContainText('The arm is not at rest.');
    await page.waitForTimeout(400); // past the Points view's refresh: the layout has settled with the hint up
    await expect(hint).toBeVisible();
    withHint = await run.boundingBox();
  } finally {
    await page.mouse.up();
  }
  expect(withHint, 'goto-run has a box while the hint is shown').not.toBeNull();
  await atRest(server);
  measured.withoutHintY = (withoutHint as { y: number }).y;
  measured.withHintY = (withHint as { y: number }).y;
  const shift = measured.withHintY - measured.withoutHintY;
  console.log(`[ruling 183] goto-run y shift with the Points hint up: ${shift.toFixed(2)} px`);
  test.info().annotations.push({ type: 'shift', description: `${shift.toFixed(2)} px` });
});

test('the hold-to-run button does not move when the Points hint comes (expected failure, ruling 183)', () => {
  test.fail(true, 'ruling 183(c): a hint row coming and going moves the hold-to-run button by about 24 px');
  const { withoutHintY, withHintY } = measured;
  if (withoutHintY === null || withHintY === null) throw new Error('the measuring test left no numbers');
  const shift = withHintY - withoutHintY;
  console.log(`[ruling 183] comparing: shift ${shift.toFixed(2)} px`);
  expect(Math.abs(shift), `goto-run moved ${shift.toFixed(2)} px when the hint came`).toBeLessThanOrEqual(0.5);
});
