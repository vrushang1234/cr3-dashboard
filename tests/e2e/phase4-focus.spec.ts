import { expect, openLive, test, watch, type SimServer, type Watch } from './fixtures.ts';
import { enableArm, settleControl, stateOf } from './helpers2.ts';
import { atRest, joints, motionSent, press, release } from './motion-helpers.ts';
import { POSE_A, dialogButton, distance, names, placeArm, pressButton, savePoint, twoPointsAndEnable } from './phase4-helpers.ts';
import { slow } from './slow.ts';
import type { BrowserContext, Locator, Page } from '@playwright/test';

/**
 * The focus rule (rulings 136(c), 138(a)): the press that gives the browser window its focus never
 * commands the robot. Headless Chromium cannot lose focus, so `Document.prototype.hasFocus` is
 * stubbed through a flag the test flips; every press is a real mouse press (Playwright's mouse).
 */
test.use({ serverConfig: 'config-motion.yaml' });

declare global {
  interface Window {
    __focus: boolean;
  }
}

/** Installed before any page script: `document.hasFocus()` answers the flag. */
async function stubFocus(context: BrowserContext): Promise<void> {
  await context.addInitScript(() => {
    window.__focus = true;
    Document.prototype.hasFocus = function hasFocus(): boolean {
      return window.__focus;
    };
  });
}

async function setFocus(page: Page, value: boolean): Promise<void> {
  await page.evaluate((v) => {
    window.__focus = v;
  }, value);
  // The stub really reports it (headless Chromium would say true or false by itself).
  expect(await page.evaluate(() => document.hasFocus())).toBe(value);
}

/** A real mouse press and release on the centre of a control that is enabled and on the screen. */
async function realClick(page: Page, target: Locator): Promise<void> {
  await target.scrollIntoViewIfNeeded();
  await expect(target).toBeEnabled();
  const box = await target.boundingBox();
  if (box === null) throw new Error('the control has no box');
  await page.mouse.move(box.x + box.width / 2, box.y + box.height / 2);
  await page.mouse.down();
  await page.mouse.up();
}

/** Read-only and bookkeeping commands of the fake robot; anything else it received changes something. */
const READS = new Set(['robotmode', 'getangle', 'getpose', 'geterrorid', 'positivesolution', 'inversesolution', 'getterminal485', 'getholdregs']);

interface Quiet {
  /** Nothing was sent to the robot, nothing changed in it, and the page sent no request or motion since. */
  expectQuiet(label: string): Promise<void>;
}

/**
 * Takes the baseline now. `expectQuiet` waits for the page to have drawn twice and for a round trip
 * to the server (a request the click had sent is ahead of it), then compares.
 */
async function baseline(page: Page, server: SimServer, seen: Watch): Promise<Quiet> {
  const changes = async (): Promise<string[]> => (await names(server)).filter((n) => !READS.has(n));
  const before = {
    changes: await changes(),
    snapshot: await server.snapshot(),
    writes: seen.writes().length,
    starts: motionSent(seen).filter((f) => f.type === 'motion_start').length,
    socketFrames: motionSent(seen).length,
  };
  return {
    expectQuiet: async (label) => {
      await page.evaluate(() => new Promise<void>((done) => requestAnimationFrame(() => requestAnimationFrame(() => done()))));
      await page.waitForTimeout(250); // a helper of the suite: the time a sent request needs to arrive
      const snapshot = await server.snapshot();
      expect(await changes(), `${label}: a command reached the robot`).toEqual(before.changes);
      expect(seen.writes().length, `${label}: the page sent a request`).toBe(before.writes);
      expect(motionSent(seen).filter((f) => f.type === 'motion_start').length, `${label}: a motion started`).toBe(before.starts);
      expect(motionSent(seen).length, `${label}: the page sent a motion message`).toBe(before.socketFrames);
      expect(distance(snapshot.joints_deg, before.snapshot.joints_deg), `${label}: the arm moved`).toBeLessThan(0.05);
      expect(snapshot.servoj_total, `${label}: servoj`).toBe(before.snapshot.servoj_total);
      expect(snapshot.enabled, `${label}: enabled`).toBe(before.snapshot.enabled);
      expect(snapshot.dragging, `${label}: dragging`).toBe(before.snapshot.dragging);
      expect(snapshot.speed_ratio, `${label}: speed`).toBe(before.snapshot.speed_ratio);
    },
  };
}

async function gripperOpening(page: Page): Promise<number> {
  return Number(await page.getByTestId('gripper-opening').getAttribute('data-value'));
}

test('F1 with no focus every control that changes the robot takes the press and does nothing, the next press works; Stop, Disable and Cancel work at the first press', async ({
  page,
  server,
  context,
}) => {
  test.setTimeout(slow(240_000));
  await stubFocus(context);
  const seen = watch(page);
  await placeArm(server, POSE_A);
  await openLive(page, server);

  // Set-up, with focus: the gripper (connected and homed while the arm is disabled), two points, Enable.
  await page.getByTestId('panel-gripper').scrollIntoViewIfNeeded();
  await page.getByTestId('gripper-connect').click();
  await expect(page.getByTestId('gripper-comms')).toHaveAttribute('data-comms', 'ok', { timeout: slow(15_000) });
  await page.getByTestId('gripper-home').click();
  await dialogButton(page, 'Home the gripper').click();
  await expect(page.getByTestId('gripper-homed')).toHaveAttribute('data-value', 'true', { timeout: slow(30_000) });
  await settleControl(page);
  await savePoint(page, 'A');
  await server.sim('set_joints', { joints_deg: [30, -10, 50, 15, 40, 10] });
  await atRest(server);
  await savePoint(page, 'B');
  await enableArm(page);
  await atRest(server);
  await server.clearReceived();

  // Hold to run, after a plan is ready.
  await page.getByTestId('panel-points').scrollIntoViewIfNeeded();
  await page.getByTestId('point-item').filter({ hasText: 'A' }).first().getByTestId('point-plan-joint').click();
  await expect(page.getByTestId('goto-plan')).toHaveAttribute('data-status', 'ready', { timeout: slow(15_000) });
  const quiet = await baseline(page, server, seen);
  await setFocus(page, false);
  let at = await joints(server);
  await press(page, 'goto-run');
  await page.waitForTimeout(700);
  await release(page);
  await quiet.expectQuiet('Hold to run');
  await expect(page.getByTestId('goto-run')).toBeEnabled();
  await setFocus(page, true);
  await press(page, 'goto-run');
  await expect.poll(async () => distance(await joints(server), at), { timeout: slow(10_000) }).toBeGreaterThan(1);
  await release(page);
  await atRest(server);
  await expect(stateOf(page)).toHaveAttribute('data-state', 'enabled_idle', { timeout: slow(10_000) });

  // A jog hold button.
  await page.getByTestId('panel-jog').scrollIntoViewIfNeeded();
  const jogBaseline = await baseline(page, server, seen);
  await setFocus(page, false);
  at = await joints(server);
  await press(page, 'jog-j1-plus');
  await page.waitForTimeout(700);
  await release(page);
  await jogBaseline.expectQuiet('a jog hold button');
  await setFocus(page, true);
  await press(page, 'jog-j1-plus');
  await expect.poll(async () => distance(await joints(server), at), { timeout: slow(10_000) }).toBeGreaterThan(0.5);
  await release(page);
  await atRest(server);

  // A jog STEP button (a step is a motion).
  const stepBaseline = await baseline(page, server, seen);
  await setFocus(page, false);
  at = await joints(server);
  await realClick(page, page.getByTestId('step-x-plus'));
  await stepBaseline.expectQuiet('a step button');
  await setFocus(page, true);
  await realClick(page, page.getByTestId('step-x-plus'));
  await expect.poll(async () => distance(await joints(server), at), { timeout: slow(15_000) }).toBeGreaterThan(0.05);
  await atRest(server);

  // The speed slider, a real drag.
  const speedBaseline = await baseline(page, server, seen);
  const speed = page.getByTestId('speed-slider');
  const slider = speed.locator('input');
  await slider.scrollIntoViewIfNeeded();
  const fractionBefore = await speed.getAttribute('data-fraction');
  const box = await slider.boundingBox();
  if (box === null) throw new Error('the slider has no box');
  const drag = async (): Promise<void> => {
    await page.mouse.move(box.x + box.width * 0.2, box.y + box.height / 2);
    await page.mouse.down();
    await page.mouse.move(box.x + box.width * 0.9, box.y + box.height / 2, { steps: 5 });
    await page.mouse.up();
  };
  await setFocus(page, false);
  await drag();
  await speedBaseline.expectQuiet('the speed slider');
  expect(await speed.getAttribute('data-fraction'), 'the slider moved').toBe(fractionBefore);
  await setFocus(page, true);
  await drag();
  await expect(speed).not.toHaveAttribute('data-fraction', fractionBefore ?? '');

  // The drag toggle: no confirmation is asked for, no dialog opens; with focus it asks.
  await page.getByTestId('drag-toggle').scrollIntoViewIfNeeded();
  const dragBaseline = await baseline(page, server, seen);
  await setFocus(page, false);
  await realClick(page, page.getByTestId('drag-toggle'));
  await dragBaseline.expectQuiet('the drag toggle');
  await expect(page.getByTestId('confirm-drag')).toHaveCount(0);
  await setFocus(page, true);
  await realClick(page, page.getByTestId('drag-toggle'));
  await expect(page.getByTestId('confirm-drag')).toBeVisible();
  // Cancel works at the very first press with no focus.
  await setFocus(page, false);
  await realClick(page, dialogButton(page, 'Cancel'));
  await expect(page.getByTestId('confirm-dialog')).toHaveCount(0);
  await setFocus(page, true);

  // The gripper's Close.
  await page.getByTestId('panel-gripper').scrollIntoViewIfNeeded();
  const openingBefore = await gripperOpening(page);
  const gripBaseline = await baseline(page, server, seen);
  await setFocus(page, false);
  await realClick(page, page.getByTestId('gripper-close'));
  await gripBaseline.expectQuiet('the gripper Close');
  expect(await gripperOpening(page), 'the gripper moved').toBe(openingBefore);
  await setFocus(page, true);
  await realClick(page, page.getByTestId('gripper-close'));
  await expect.poll(() => gripperOpening(page), { timeout: slow(15_000) }).not.toBe(openingBefore);

  // Controls that only change the view work at the first press with no focus.
  await setFocus(page, false);
  const toggle = page.getByTestId('limits-toggle');
  await toggle.scrollIntoViewIfNeeded();
  const expanded = await toggle.getAttribute('aria-expanded');
  await realClick(page, toggle);
  await expect(toggle).not.toHaveAttribute('aria-expanded', expanded ?? '');
  const exchanges = page.getByTestId('log-exchanges').getByRole('switch');
  await exchanges.scrollIntoViewIfNeeded();
  const checked = await exchanges.getAttribute('aria-checked');
  await realClick(page, exchanges);
  await expect(exchanges).not.toHaveAttribute('aria-checked', checked ?? '');
  await setFocus(page, true);

  // Stop latches at the first press with no focus; Clear Stop does not clear it, the next press does.
  await setFocus(page, false);
  await realClick(page, page.getByTestId('stop-button'));
  await expect(stateOf(page)).toHaveAttribute('data-state', 'stop_latched', { timeout: slow(10_000) });
  await page.getByTestId('panel-control').scrollIntoViewIfNeeded();
  await expect(page.getByTestId('clear-stop')).toBeEnabled({ timeout: slow(10_000) });
  const clearBaseline = await baseline(page, server, seen);
  await realClick(page, page.getByTestId('clear-stop'));
  await clearBaseline.expectQuiet('Clear Stop');
  await expect(stateOf(page)).toHaveAttribute('data-state', 'stop_latched');
  await setFocus(page, true);
  await realClick(page, page.getByTestId('clear-stop'));
  await expect(stateOf(page)).toHaveAttribute('data-state', 'enabled_idle', { timeout: slow(10_000) });

  // Disable disables at the first press with no focus.
  await setFocus(page, false);
  await realClick(page, page.getByTestId('disable'));
  await expect(stateOf(page)).toHaveAttribute('data-state', 'disabled', { timeout: slow(10_000) });

  // Enable: with no focus no dialog opens; with focus it does; the dialog's confirm needs focus too.
  const enableBaseline = await baseline(page, server, seen);
  await realClick(page, page.getByTestId('enable'));
  await enableBaseline.expectQuiet('Enable');
  await expect(page.getByTestId('confirm-enable')).toHaveCount(0);
  await setFocus(page, true);
  await realClick(page, page.getByTestId('enable'));
  await expect(page.getByTestId('confirm-enable')).toBeVisible();
  const confirmBaseline = await baseline(page, server, seen);
  await setFocus(page, false);
  await realClick(page, dialogButton(page, 'Enable'));
  await confirmBaseline.expectQuiet("the Enable dialog's confirm");
  await expect(page.getByTestId('confirm-enable')).toBeVisible();
  await expect(stateOf(page)).toHaveAttribute('data-state', 'disabled');
  await setFocus(page, true);
  await realClick(page, dialogButton(page, 'Enable'));
  await expect(stateOf(page)).toHaveAttribute('data-state', 'enabled_idle', { timeout: slow(10_000) });

  // Take control: another tab, with no focus, does not take it; with focus it does.
  const second = await context.newPage();
  await openLive(second, server);
  await expect(second.getByTestId('lock-take-over')).toBeVisible();
  await setFocus(second, false);
  await realClick(second, second.getByTestId('lock-take-over'));
  await second.waitForTimeout(500); // a helper's wait: the answer a take-over would have drawn
  await expect(second.getByTestId('topbar-control')).toHaveAttribute('data-you-hold', 'false');
  await expect(page.getByTestId('topbar-control')).toHaveAttribute('data-you-hold', 'true');
  await setFocus(second, true);
  await realClick(second, second.getByTestId('lock-take-over'));
  await expect(second.getByTestId('topbar-control')).toHaveAttribute('data-you-hold', 'true');
  await expect(page.getByTestId('topbar-control')).toHaveAttribute('data-you-hold', 'false');
  expect(seen.consoleErrors).toEqual([]);
});

test('F2 the click that brings the window back never continues a go-to (ruling 136(c))', async ({ page, server, context }) => {
  test.setTimeout(slow(120_000));
  await stubFocus(context);
  const seen = watch(page);
  await twoPointsAndEnable(page, server); // at B
  await page.getByTestId('point-item').filter({ hasText: 'A' }).first().getByTestId('point-plan-joint').click();
  await expect(page.getByTestId('goto-plan')).toHaveAttribute('data-status', 'ready', { timeout: slow(15_000) });
  const starts = (): number => motionSent(seen).filter((f) => f.type === 'motion_start').length;
  const from = await joints(server);

  await pressButton(page, 'goto-run');
  await expect.poll(async () => distance(await joints(server), from), { timeout: slow(10_000) }).toBeGreaterThan(2);
  expect(starts()).toBe(1);
  // The window loses focus (Alt+Tab): the hold ends by the blur, the mouse is released outside.
  await page.evaluate(() => {
    window.dispatchEvent(new Event('blur'));
  });
  await expect(page.getByTestId('goto-status')).toHaveAttribute('data-end-reason', 'blur', { timeout: slow(5_000) }).catch(async () => {
    await expect(page.getByTestId('goto-status')).not.toHaveText('Moving.');
  });
  await page.mouse.up();
  await atRest(server);
  // The automatic re-plan shows "Hold to continue" under the pointer.
  await expect(page.getByTestId('goto-plan')).toHaveAttribute('data-status', 'ready', { timeout: slow(15_000) });
  await expect(page.getByTestId('goto-run')).toContainText('Hold to continue');
  const stopped = await joints(server);

  // The click that brings the window back is passed to the page: one real click, focus still off.
  await setFocus(page, false);
  await realClick(page, page.getByTestId('goto-run'));
  await page.waitForTimeout(700); // a helper's wait: a motion would have started and moved by now
  expect(starts(), 'the activating click started a motion').toBe(1);
  expect(distance(await joints(server), stopped), 'the arm moved').toBeLessThan(0.05);
  await expect(page.getByTestId('goto-run')).toContainText('Hold to continue');

  // With focus, a real hold continues the motion.
  await setFocus(page, true);
  await pressButton(page, 'goto-run');
  await expect.poll(async () => distance(await joints(server), stopped), { timeout: slow(10_000) }).toBeGreaterThan(1);
  expect(starts()).toBe(2);
  await page.mouse.up();
  await atRest(server);
  await expect(stateOf(page)).toHaveAttribute('data-state', 'enabled_idle', { timeout: slow(10_000) });
  expect(seen.consoleErrors).toEqual([]);
});
