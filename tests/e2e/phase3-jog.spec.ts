import { expect, openLive, test, watch, type SimServer } from './fixtures.ts';
import { enableArm, stateOf } from './helpers2.ts';
import {
  JOG_BUTTONS,
  JOINTS,
  atRest,
  changed,
  commandNames,
  countSent,
  hold,
  joints,
  motionSent,
  motionStates,
  press,
  readyToMove,
  recordStates,
  release,
  settled,
  statesSeen,
} from './motion-helpers.ts';
import { bound, slow } from './slow.ts';
import type { Page } from '@playwright/test';

test.use({ serverConfig: 'config-motion.yaml' });

/** One `motion_stop` for every `motion_start` (ruling 48: one per press, even if it had ended). */
function balanced(seen: ReturnType<typeof watch>): void {
  expect(countSent(seen, 'motion_stop'), 'one motion_stop per motion_start').toBe(
    countSent(seen, 'motion_start'),
  );
}

test('E30 hold jog-j1-plus 1 s and release', async ({ page, server }) => {
  const seen = watch(page);
  await readyToMove(page, server);
  const before = await joints(server);
  await hold(page, 'jog-j1-plus', 1_000);
  await expect(page.getByTestId('motion-status')).toHaveAttribute('data-end-reason', 'released');
  await atRest(server);
  const after = await joints(server);
  // Exactly one joint moved, in the positive direction, and the arm is still there later.
  expect(changed(before, after)).toEqual([1]);
  expect(after[0] as number).toBeGreaterThan((before[0] as number) + 0.5);
  await page.waitForTimeout(300);
  expect(changed(await joints(server), after, 0.05), 'joints moved again').toEqual([]);
  // Socket: one start, about ten heartbeats (one every 100 ms), one stop with the release reason.
  const frames = motionSent(seen);
  expect(frames.filter((f) => f.type === 'motion_start')).toHaveLength(1);
  const beats = frames.filter((f) => f.type === 'motion_heartbeat').length;
  expect(beats, 'heartbeats in a 1 s hold').toBeGreaterThanOrEqual(6);
  expect(beats, 'heartbeats in a 1 s hold').toBeLessThanOrEqual(12);
  const stops = frames.filter((f) => f.type === 'motion_stop');
  expect(stops).toHaveLength(1);
  expect(stops[0]?.reason).toBe('pointerup');
  // No heartbeat after the stop, and the stop is the last motion message.
  expect(frames[frames.length - 1]?.type).toBe('motion_stop');
  // The fake robot received ServoJ commands, all accepted, and the page shows the end.
  const snapshot = await server.snapshot();
  expect(snapshot.servoj_total).toBeGreaterThan(10);
  expect(snapshot.last_servoj_outcome).toBe('accepted');
  expect(snapshot.servoj_ignored_total).toBe(0);
  expect(motionStates(seen).map((s) => s.status)).toEqual(['started', 'stopping', 'ended']);
  await expect(page.getByTestId('motion-status')).toHaveAttribute('data-status', 'ended');
  expect(seen.consoleErrors).toEqual([]);
});

test('X1 every jog button moves exactly its own joint, the right way, and stops', async ({
  page,
  server,
}) => {
  test.setTimeout(slow(120_000));
  const seen = watch(page);
  await readyToMove(page, server);
  for (const id of JOG_BUTTONS) {
    const joint = Number(/j(\d)/.exec(id)?.[1]);
    const sign = id.endsWith('plus') ? 1 : -1;
    const before = await joints(server);
    await hold(page, id, 600);
    await atRest(server);
    const after = await joints(server);
    expect(changed(before, after), `${id}: joints that moved`).toEqual([joint]);
    expect(
      ((after[joint - 1] as number) - (before[joint - 1] as number)) * sign,
      `${id}: moved the right way`,
    ).toBeGreaterThan(0.2);
    await expect(stateOf(page)).toHaveAttribute('data-state', 'enabled_idle', {
      timeout: slow(10_000),
    });
  }
  expect(countSent(seen, 'motion_start')).toBe(12);
  balanced(seen);
  expect(motionStates(seen).filter((s) => s.status === 'refused')).toEqual([]);
});

/* E31: the ways a hold can end by itself ------------------------------------------------------- */

/**
 * "Stops the arm within 0.7 s": the fastest joint is down to 0.3 deg/s (a twelfth of the jog speed)
 * within the bound. The follower's exponential tail takes about 0.6 s more to fall below
 * 0.02 deg/s; `atRest` waits for that afterwards.
 */
async function armStoppedWithin700(server: SimServer): Promise<void> {
  await expect
    .poll(async () => Math.max(...(await server.snapshot()).joint_speeds_deg_s.map(Math.abs)), {
      timeout: bound(700),
      message: 'the arm stops within 0.7 s',
    })
    .toBeLessThan(0.3);
}

type Path = 'hidden' | 'blur' | 'pointer capture lost' | 'a dialog opened' | 'left the window';

const PATHS: Path[] = ['hidden', 'blur', 'pointer capture lost', 'a dialog opened', 'left the window'];

async function triggerEnd(page: Page, path: Path): Promise<void> {
  switch (path) {
    case 'hidden':
      // The page reads `document.visibilityState`; a headless window cannot be hidden by hand.
      await page.evaluate(() => {
        Object.defineProperty(document, 'visibilityState', { configurable: true, get: () => 'hidden' });
        document.dispatchEvent(new Event('visibilitychange'));
      });
      break;
    case 'blur':
      await page.evaluate(() => {
        window.dispatchEvent(new Event('blur'));
      });
      break;
    case 'pointer capture lost':
      // The browser delivers `lostpointercapture` 100 to 250 ms after the call (measured); the
      // 0.7 s starts when the page has the event, which is when the page can react to it.
      await page.getByTestId('jog-j1-plus').evaluate(
        (el) =>
          new Promise<void>((resolve, reject) => {
            if (!el.hasPointerCapture(1)) reject(new Error('the held button has no pointer capture'));
            el.addEventListener('lostpointercapture', () => {
              resolve();
            }, { once: true });
            el.releasePointerCapture(1);
          }),
      );
      break;
    case 'a dialog opened':
      // The delete-recording dialog is the one that can open while the arm is enabled.
      await page.getByTestId('record-delete').first().evaluate((el) => {
        (el as HTMLElement).click();
      });
      await expect(page.getByTestId('confirm-dialog')).toBeVisible();
      break;
    case 'left the window':
      await page.mouse.move(-20, 300);
      break;
  }
}

for (const path of PATHS) {
  test(`E31 held jog ends when: ${path}`, async ({ page, server }) => {
    const seen = watch(page);
    await readyToMove(page, server, [-100, 2.88, 68.33, 16.65, -96.55, 78.71]);
    if (path === 'a dialog opened') {
      // Make a recording to delete: the dialog only exists for one.
      await page.getByTestId('record-start').click();
      await expect(page.getByTestId('record-status')).toHaveAttribute('data-status', 'recording');
      await page.getByTestId('record-stop').click();
      await expect(page.getByTestId('record-item')).toHaveCount(1);
      await page.getByTestId('panel-jog').scrollIntoViewIfNeeded();
    }
    const start = (await joints(server))[0] as number;
    await press(page, 'jog-j1-plus');
    await expect
      .poll(async () => ((await joints(server))[0] as number) - start, { timeout: slow(5_000) })
      .toBeGreaterThan(0.5);
    const triggered = performance.now();
    await triggerEnd(page, path);
    // The arm stops within 0.7 s (specified time).
    await armStoppedWithin700(server);
    // The stop's last commands are still going out while the arm settles: wait for rest.
    await atRest(server);
    const stopped = await joints(server);
    const total = (await server.snapshot()).servoj_total;
    // One motion_stop on the socket.
    await expect.poll(() => countSent(seen, 'motion_stop')).toBe(1);
    const stopFrame = motionSent(seen).find((f) => f.type === 'motion_stop');
    console.log(
      `E31 ${path}: motion_stop (${stopFrame?.reason ?? '?'}) sent ${((stopFrame?.t ?? 0) - triggered).toFixed(0)} ms after the trigger`,
    );
    await expect(page.getByTestId('motion-status')).toHaveAttribute('data-status', 'ended');
    // "On return" (the mouse comes back up, the page is visible again): nothing restarts.
    await release(page);
    if (path === 'hidden') {
      await page.evaluate(() => {
        Reflect.deleteProperty(document, 'visibilityState');
        document.dispatchEvent(new Event('visibilitychange'));
      });
    }
    await page.waitForTimeout(500);
    expect(countSent(seen, 'motion_start')).toBe(1);
    expect(countSent(seen, 'motion_stop')).toBe(1);
    expect((await server.snapshot()).servoj_total).toBe(total);
    expect(changed(await joints(server), stopped, 0.05)).toEqual([]);
    await expect(stateOf(page)).toHaveAttribute('data-state', 'enabled_idle', { timeout: slow(10_000) });
  });
}

test('E31 held jog ends when the control socket is aborted', async ({ page, server }) => {
  const seen = watch(page);
  let open: { close: () => void } | null = null;
  await page.routeWebSocket(/\/ws\/control/, (ws) => {
    const upstream = ws.connectToServer();
    open = ws;
    void upstream;
  });
  await server.sim('set_joints', { joints_deg: [-100, 2.88, 68.33, 16.65, -96.55, 78.71] });
  await readyToMove(page, server);
  const start = (await joints(server))[0] as number;
  await press(page, 'jog-j1-plus');
  await expect
    .poll(async () => ((await joints(server))[0] as number) - start, { timeout: slow(5_000) })
    .toBeGreaterThan(0.5);
  expect(open).not.toBeNull();
  (open as unknown as { close: () => void }).close();
  // The server ends the motion when the connection closes (connection_closed): the arm stops
  // within 0.7 s; the page may or may not get a motion_stop out.
  await armStoppedWithin700(server);
  await atRest(server);
  expect(countSent(seen, 'motion_stop')).toBeLessThanOrEqual(1);
  const total = (await server.snapshot()).servoj_total;
  const stopped = await joints(server);
  await release(page);
  // The page reconnects by itself; nothing restarts.
  await expect(page.getByTestId('topbar-server')).toHaveAttribute('data-state', 'open', {
    timeout: slow(15_000),
  });
  await page.waitForTimeout(500);
  expect(countSent(seen, 'motion_start')).toBe(1);
  expect((await server.snapshot()).servoj_total).toBe(total);
  expect(changed(await joints(server), stopped, 0.05)).toEqual([]);
});

/* E32 ----------------------------------------------------------------------------------------- */

test('E32 a jog held to the soft limit arrives and stops there; the next press is refused at_limit', async ({
  page,
  server,
}) => {
  test.setTimeout(slow(90_000));
  const seen = watch(page);
  await readyToMove(page, server, [100, 2.88, 68.33, 16.65, -96.55, 78.71]);
  await press(page, 'jog-j1-plus');
  await expect(page.getByTestId('motion-status')).toHaveAttribute('data-end-reason', 'arrived', {
    timeout: slow(40_000),
  });
  await expect(page.getByTestId('motion-status')).toHaveAttribute('data-status', 'ended');
  await release(page);
  await atRest(server);
  const stopped = await joints(server);
  // The configured limit is 120 deg; the soft margin keeps the arm a little inside it.
  expect(stopped[0] as number).toBeLessThanOrEqual(120);
  expect(stopped[0] as number).toBeGreaterThan(110);
  expect(changed([100, ...stopped.slice(1)], stopped)).toEqual([1]);
  const total = (await server.snapshot()).servoj_total;
  // Pressing again outward is refused, nothing is sent to the robot.
  await hold(page, 'jog-j1-plus', 300);
  await expect(page.getByTestId('motion-status')).toHaveAttribute('data-status', 'refused');
  await expect(page.getByTestId('motion-status')).toHaveAttribute('data-code', 'at_limit');
  await page.waitForTimeout(300);
  expect((await server.snapshot()).servoj_total).toBe(total);
  expect(changed(await joints(server), stopped, 0.05)).toEqual([]);
  // The inward direction still works.
  await hold(page, 'jog-j1-minus', 600);
  await atRest(server);
  expect((await joints(server))[0] as number).toBeLessThan((stopped[0] as number) - 0.2);
  expect(motionStates(seen).filter((s) => s.status === 'refused').map((s) => s.code)).toEqual(['at_limit']);
  balanced(seen);
});

/* Second jog after a release, and external control --------------------------------------------- */

test('X3 a jog right after a release is accepted and the page never shows external control', async ({
  page,
  server,
}) => {
  test.setTimeout(slow(90_000));
  const seen = watch(page);
  await readyToMove(page, server);
  await recordStates(page);
  for (let round = 0; round < 3; round += 1) {
    await hold(page, 'jog-j2-plus', 700);
    // Pressed again as soon as the panel offers the button, while the arm is still settling
    // (rulings 59 and 68).
    const released = performance.now();
    await press(page, 'jog-j2-minus');
    console.log(`X3 second press ${(performance.now() - released).toFixed(0)} ms after the release`);
    await page.waitForTimeout(700);
    await release(page);
  }
  await settled(page, server);
  await page.waitForTimeout(1_500);
  expect(countSent(seen, 'motion_start')).toBe(6);
  expect(motionStates(seen).filter((s) => s.status === 'refused')).toEqual([]);
  expect(motionStates(seen).filter((s) => s.status === 'started')).toHaveLength(6);
  const states = await statesSeen(page);
  expect(states, 'states shown').not.toContain('external_control');
  expect(states, 'states shown').not.toContain('stop_latched');
  expect(states, 'states shown').not.toContain('error');
  const snapshot = await server.snapshot();
  expect(snapshot.last_servoj_outcome).toBe('accepted');
  expect(snapshot.servoj_ignored_total).toBe(0);
  expect(snapshot.controller_alarms).toEqual([]);
  balanced(seen);
});

/* E36 ----------------------------------------------------------------------------------------- */

test('E36 Stop while jogging stops the arm and latches; jog is disabled until Clear Stop', async ({
  page,
  server,
}) => {
  const seen = watch(page);
  await readyToMove(page, server, [-100, 2.88, 68.33, 16.65, -96.55, 78.71]);
  const start = (await joints(server))[0] as number;
  await press(page, 'jog-j1-plus');
  await expect
    .poll(async () => ((await joints(server))[0] as number) - start, { timeout: slow(5_000) })
    .toBeGreaterThan(0.5);
  // Stop is pressed while the jog button is still held (a click on the Stop control itself).
  await page.getByTestId('stop-button').evaluate((el) => {
    (el as HTMLElement).click();
  });
  await expect(page.getByTestId('stop-status')).toHaveAttribute('data-phase', 'at_rest', {
    timeout: slow(10_000),
  });
  await expect(stateOf(page)).toHaveAttribute('data-state', 'stop_latched');
  await atRest(server);
  const stopped = await joints(server);
  const total = (await server.snapshot()).servoj_total;
  await expect(page.getByTestId('motion-status')).toHaveAttribute('data-status', 'ended');
  await expect(page.getByTestId('motion-status')).toHaveAttribute('data-end-reason', 'stop');
  await release(page);
  await page.waitForTimeout(400);
  expect(changed(await joints(server), stopped, 0.05)).toEqual([]);
  expect((await server.snapshot()).servoj_total).toBe(total);
  for (const id of JOG_BUTTONS) await expect(page.getByTestId(id), id).toBeDisabled();
  await expect(page.getByTestId('jog-hint')).toContainText('Clear Stop');
  // Clear Stop re-enables them.
  await page.getByTestId('clear-stop').click();
  await expect(stateOf(page)).toHaveAttribute('data-state', 'enabled_idle', { timeout: slow(10_000) });
  for (const id of JOG_BUTTONS) await expect(page.getByTestId(id), id).toBeEnabled();
  expect(countSent(seen, 'motion_start')).toBe(1);
  balanced(seen);
});

/* E37 ----------------------------------------------------------------------------------------- */

test('E37 a second tab cannot jog or step; its Stop stops the first tab\'s jog', async ({
  page,
  server,
  context,
}) => {
  const seen = watch(page);
  await readyToMove(page, server, [-100, 2.88, 68.33, 16.65, -96.55, 78.71]);
  const second = await context.newPage();
  const seenSecond = watch(second);
  await openLive(second, server);
  await expect(second.getByTestId('topbar-control')).toHaveAttribute('data-you-hold', 'false');
  await second.getByTestId('panel-jog').scrollIntoViewIfNeeded();
  for (const id of JOG_BUTTONS) await expect(second.getByTestId(id), id).toBeDisabled();
  await expect(second.getByTestId('jog-hint')).not.toHaveText('');
  // Its presses send nothing.
  for (const id of ['jog-j1-plus', 'jog-j3-minus', 'step-x-plus']) {
    await press(second, id, false);
    await second.waitForTimeout(200);
    await release(second);
  }
  expect(motionSent(seenSecond)).toEqual([]);
  expect(seenSecond.writes().filter((w) => /plans|motion/.test(w))).toEqual([]);
  expect((await server.snapshot()).servoj_total).toBe(0);
  // The first tab jogs; the second tab's Stop stops it.
  const start = (await joints(server))[0] as number;
  await press(page, 'jog-j1-plus');
  await expect
    .poll(async () => ((await joints(server))[0] as number) - start, { timeout: slow(5_000) })
    .toBeGreaterThan(0.5);
  await second.getByTestId('stop-button').click();
  await expect(page.getByTestId('stop-status')).toHaveAttribute('data-phase', 'at_rest', {
    timeout: slow(10_000),
  });
  await atRest(server);
  await expect(stateOf(page)).toHaveAttribute('data-state', 'stop_latched');
  await expect(page.getByTestId('motion-status')).toHaveAttribute('data-end-reason', 'stop');
  const stopped = await joints(server);
  await release(page);
  await page.waitForTimeout(400);
  expect(changed(await joints(server), stopped, 0.05)).toEqual([]);
  expect(motionSent(seenSecond)).toEqual([]);
  expect(countSent(seen, 'motion_start')).toBe(1);
});

test('E37 closing the holding tab mid-jog stops the arm', async ({ page, server, context }) => {
  await readyToMove(page, server, [-100, 2.88, 68.33, 16.65, -96.55, 78.71]);
  const second = await context.newPage();
  await openLive(second, server);
  const start = (await joints(server))[0] as number;
  await press(page, 'jog-j1-plus');
  await expect
    .poll(async () => ((await joints(server))[0] as number) - start, { timeout: slow(5_000) })
    .toBeGreaterThan(0.5);
  await page.close({ runBeforeUnload: false });
  await atRest(server, slow(5_000));
  const stopped = await joints(server);
  const total = (await server.snapshot()).servoj_total;
  await second.waitForTimeout(800);
  expect(changed(await joints(server), stopped, 0.05)).toEqual([]);
  expect((await server.snapshot()).servoj_total).toBe(total);
  // The server noticed: the other tab can see the arm idle (not moving, not faulted).
  await expect(stateOf(second)).toHaveAttribute('data-state', 'enabled_idle', {
    timeout: slow(10_000),
  });
});

/* E39 ----------------------------------------------------------------------------------------- */

test('E39 no key starts, keeps or stops a motion; Space and Enter on a jog button do nothing', async ({
  page,
  server,
}) => {
  const seen = watch(page);
  await readyToMove(page, server, [-100, 2.88, 68.33, 16.65, -96.55, 78.71]);
  const keys = ['Space', 'Enter', 'Escape', 'ArrowRight', 'a', 'Shift+J', 'Tab', 'Shift+Tab'];
  // On a focused jog button.
  for (const id of ['jog-j1-plus', 'jog-j4-minus']) {
    await page.getByTestId(id).focus();
    for (const key of keys.slice(0, 5)) await page.keyboard.press(key);
    // Holding Space down is the longest "press" a keyboard can make.
    await page.keyboard.down('Space');
    await page.waitForTimeout(300);
    await page.keyboard.up('Space');
  }
  await page.waitForTimeout(300);
  expect(motionSent(seen)).toEqual([]);
  expect((await server.snapshot()).servoj_total).toBe(0);
  // On the step buttons (ruling 48): Enter, Space, a keyboard-activated click, a bare click().
  const before = seen.writes().length;
  for (const id of ['step-x-plus', 'step-rz-minus']) {
    const button = page.getByTestId(id);
    await button.scrollIntoViewIfNeeded();
    await button.focus();
    for (const key of ['Enter', 'Space', 'Enter']) await page.keyboard.press(key);
    await button.evaluate((el) => {
      (el as HTMLElement).click();
    });
    await button.dispatchEvent('click');
  }
  await page.waitForTimeout(500);
  expect(seen.writes().length, 'requests the page sent').toBe(before);
  expect(motionSent(seen)).toEqual([]);
  const names = await commandNames(server);
  expect(names.filter((n) => n === 'servoj')).toEqual([]);
  expect(names.filter((n) => n === 'positivesolution' || n === 'inversesolution')).toEqual([]);
  await expect(page.getByTestId('plan-status')).toHaveAttribute('data-status', 'none');
  expect((await server.snapshot()).servoj_total).toBe(0);

  // Keys neither keep nor stop a motion that the mouse holds.
  const start = (await joints(server))[0] as number;
  await press(page, 'jog-j1-plus');
  await expect
    .poll(async () => ((await joints(server))[0] as number) - start, { timeout: slow(5_000) })
    .toBeGreaterThan(0.3);
  for (const key of ['Space', 'Enter', 'Escape', 'a', 'ArrowLeft']) await page.keyboard.press(key);
  const moved = ((await joints(server))[0] as number) - start;
  await expect
    .poll(async () => ((await joints(server))[0] as number) - start, { timeout: slow(5_000) })
    .toBeGreaterThan(moved + 0.3);
  expect(countSent(seen, 'motion_stop'), 'no key stopped the motion').toBe(0);
  await release(page);
  await expect(page.getByTestId('motion-status')).toHaveAttribute('data-end-reason', 'released');
  expect(countSent(seen, 'motion_start')).toBe(1);
  balanced(seen);
});

/* Limits not configured ----------------------------------------------------------------------- */

test.describe('limits not configured', () => {
  test.use({ serverConfig: 'config.yaml' });

  test('every motion control is disabled and the reason is shown', async ({ page, server }) => {
    const seen = watch(page);
    await openLive(page, server);
    await enableArm(page);
    await page.getByTestId('panel-jog').scrollIntoViewIfNeeded();
    for (const id of JOG_BUTTONS) await expect(page.getByTestId(id), id).toBeDisabled();
    for (const a of ['x', 'y', 'z', 'rx', 'ry', 'rz']) {
      for (const d of ['minus', 'plus']) {
        await expect(page.getByTestId(`step-${a}-${d}`), `${a}-${d}`).toBeDisabled();
      }
    }
    await expect(page.getByTestId('jog-hint')).toContainText(/joint limits are not configured/i);
    await expect(page.getByTestId('step-hint')).toContainText(/joint limits are not configured/i);
    // The limits section is open, so the user can enter them, with its restart note.
    await expect(page.getByTestId('limits-section')).toBeVisible();
    await expect(page.getByTestId('limits-note')).toContainText('Takes effect when the dashboard is restarted.');
    for (const n of JOINTS) {
      await expect(page.getByTestId(`limits-j${String(n)}-lower`)).toBeVisible();
      await expect(page.getByTestId(`limits-j${String(n)}-upper`)).toBeVisible();
    }
    // Pressing a disabled button sends nothing.
    await press(page, 'jog-j1-plus', false);
    await page.waitForTimeout(300);
    await release(page);
    expect(motionSent(seen)).toEqual([]);
    expect((await server.snapshot()).servoj_total).toBe(0);
  });
});
