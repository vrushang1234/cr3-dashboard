/**
 * HoldButton in a real browser. Every test asserts on the recorded log of onStart / onHeartbeat /
 * onStop calls kept by the gallery bench, never on timing guesses: waits are polls for a
 * condition, and the only fixed waits are the quiet periods that prove nothing more happens.
 */
import { expect, test } from '@playwright/test';
import {
  benchCentre,
  clearHoldEvents,
  expectNoRestart,
  expectStopped,
  holdEvents,
  openGallery,
  pressBench,
  shape,
} from './helpers.ts';

test.beforeEach(async ({ page }) => {
  await openGallery(page, { with3d: false });
  await page.evaluate(() => window.__cr3Gallery?.setDemo(false)); // quiet page for these tests
});

test('starts on pointer down, beats while held', async ({ page }) => {
  await clearHoldEvents(page);
  const c = await benchCentre(page);
  await page.mouse.move(c.x, c.y);
  await page.waitForTimeout(300);
  expect(await holdEvents(page)).toEqual([]); // hovering does nothing
  await page.mouse.down();
  await expect.poll(async () => (await holdEvents(page))[0]?.type).toBe('start');
  await expect
    .poll(async () => (await holdEvents(page)).filter((e) => e.type === 'heartbeat').length)
    .toBeGreaterThanOrEqual(3);
  await expect(page.getByTestId('hold-bench')).toHaveAttribute('data-running', 'true');
  await page.mouse.up();
});

test('exactly one stop on pointer up, and no restart', async ({ page }) => {
  await pressBench(page);
  await page.mouse.up();
  await expectStopped(page, 'pointerup');
  await expect(page.getByTestId('hold-bench')).toHaveAttribute('data-running', 'false');
  await expectNoRestart(page, 'pointerup');
});

test('stops when the pointer leaves the window while held, and no restart', async ({ page }) => {
  const c = await pressBench(page);
  await page.mouse.move(c.x, 5, { steps: 3 });
  await page.mouse.move(-40, 5, { steps: 3 }); // out past the left edge, button still held
  await expectStopped(page, 'left-window');
  // Coming back into the window with the button still held does not restart it.
  await page.mouse.move(c.x, c.y, { steps: 3 });
  await page.waitForTimeout(500);
  await page.mouse.up();
  await expectNoRestart(page, 'left-window');
});

test('stops on window blur, and no restart when focus returns', async ({ page, context }) => {
  // Playwright normally pretends every page has focus; switch that off so a real blur happens.
  const cdp = await context.newCDPSession(page);
  await cdp.send('Emulation.setFocusEmulationEnabled', { enabled: false });
  await pressBench(page);
  const other = await context.newPage();
  await other.bringToFront();
  await expectStopped(page, 'blur');
  await page.bringToFront();
  await other.close();
  await page.mouse.up();
  await expectNoRestart(page, 'blur');
});

test('stops when the tab becomes hidden, and no restart when it is shown again', async ({
  page,
}) => {
  // Headless Chrome never hides a page (minimising, another tab and freezing were all tried),
  // so the browser's own decision is simulated: the page's visibilityState reads "hidden" and
  // a visibilitychange event is dispatched. The handler under test is the real one.
  await pressBench(page);
  await page.evaluate(() => {
    Object.defineProperty(document, 'visibilityState', { configurable: true, get: () => 'hidden' });
    Object.defineProperty(document, 'hidden', { configurable: true, get: () => true });
    document.dispatchEvent(new Event('visibilitychange'));
  });
  await expectStopped(page, 'hidden');
  await page.evaluate(() => {
    Object.defineProperty(document, 'visibilityState', {
      configurable: true,
      get: () => 'visible',
    });
    Object.defineProperty(document, 'hidden', { configurable: true, get: () => false });
    document.dispatchEvent(new Event('visibilitychange'));
  });
  await page.mouse.up();
  await expectNoRestart(page, 'hidden');
});

test('stops when a dialog opens, Stop stays usable, no restart after', async ({ page }) => {
  await pressBench(page);
  await page.evaluate(() => window.__cr3Gallery?.openDialog()); // as a server event would
  await expect(page.getByTestId('confirm-dialog')).toBeVisible();
  await expectStopped(page, 'aborted');
  await page.mouse.up();
  const before = await page.evaluate(() => window.__cr3Gallery?.stopPresses() ?? -1);
  await page.getByTestId('stop-button').click();
  await expect.poll(() => page.evaluate(() => window.__cr3Gallery?.stopPresses())).toBe(before + 1);
  await expect(page.getByTestId('confirm-dialog')).toBeVisible();
  await page.getByRole('button', { name: 'Cancel' }).click();
  await expect(page.getByTestId('confirm-dialog')).toBeHidden();
  await expectNoRestart(page, 'aborted');
});

test('stops on right-click (contextmenu) while held, no restart', async ({ page }) => {
  const c = await pressBench(page);
  // A right press while the left is held is a chord: the primary is still down, so only the
  // context menu event ends the run.
  await page.mouse.down({ button: 'right' });
  await page.mouse.up({ button: 'right' });
  await expectStopped(page, 'contextmenu');
  await page.mouse.move(c.x, c.y);
  await page.mouse.up();
  await expectNoRestart(page, 'contextmenu');
});

test('keyboard activation never starts a run', async ({ page }) => {
  await clearHoldEvents(page);
  const btn = page.getByTestId('hold-bench');
  await btn.focus();
  await expect(btn).toBeFocused();
  await page.keyboard.press('Space');
  await page.keyboard.press('Enter');
  await page.keyboard.down('Space');
  await page.waitForTimeout(400);
  await page.keyboard.up('Space');
  await page.keyboard.down('Enter');
  await page.waitForTimeout(400);
  await page.keyboard.up('Enter');
  await page.waitForTimeout(400);
  expect(await holdEvents(page)).toEqual([]);
});

test('a second mouse button does not keep the run alive', async ({ page }) => {
  await pressBench(page);
  await page.mouse.down({ button: 'middle' }); // chord: another button joins
  await page.mouse.up({ button: 'left' }); // primary released, middle still held
  await expectStopped(page, 'pointerup');
  await page.waitForTimeout(500);
  await page.mouse.up({ button: 'middle' });
  await expectNoRestart(page, 'pointerup');
});

test('a second touch neither starts a second run nor keeps the run alive', async ({
  page,
  context,
}) => {
  const cdp = await context.newCDPSession(page);
  await cdp.send('Emulation.setTouchEmulationEnabled', { enabled: true, maxTouchPoints: 5 });
  await clearHoldEvents(page);
  const c = await benchCentre(page);
  const t1 = { x: c.x - 6, y: c.y, id: 1 };
  const t2 = { x: c.x + 6, y: c.y, id: 2 };
  await cdp.send('Input.dispatchTouchEvent', { type: 'touchStart', touchPoints: [t1] });
  await expect.poll(async () => shape(await holdEvents(page))).toEqual(['start']);
  await cdp.send('Input.dispatchTouchEvent', { type: 'touchStart', touchPoints: [t1, t2] });
  await page.waitForTimeout(300);
  expect(shape(await holdEvents(page))).toEqual(['start']); // no second start
  // Lift the first finger; the second stays down. (In Chrome's DevTools protocol, touchEnd
  // lists the points being released.)
  await cdp.send('Input.dispatchTouchEvent', { type: 'touchEnd', touchPoints: [t1] });
  await expectStopped(page, 'pointerup');
  await page.waitForTimeout(600);
  expect(shape(await holdEvents(page))).toEqual(['start', 'stop:pointerup']);
  await cdp.send('Input.dispatchTouchEvent', { type: 'touchEnd', touchPoints: [t2] });
  await page.waitForTimeout(600);
  expect(shape(await holdEvents(page))).toEqual(['start', 'stop:pointerup']);
});

test('disabling the control mid-run stops it; no restart when re-enabled', async ({ page }) => {
  await pressBench(page);
  // The toggle sits in the bench header; the run is held by the mouse, so flip it by script
  // through its accessible control, as an application state change would.
  // The mouse is busy holding the control, so the toggle is flipped from script, as an
  // application state change would disable the control.
  await page.getByRole('switch', { name: /Disable the control/ }).evaluate((el) => {
    (el as HTMLButtonElement).click();
  });
  await expectStopped(page, 'disabled');
  await page.mouse.up();
  await page.getByRole('switch', { name: /Disable the control/ }).click();
  await expectNoRestart(page, 'disabled');
});
