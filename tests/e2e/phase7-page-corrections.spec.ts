import { expect, openLive, test, watch, type SimServer } from './fixtures.ts';
import { enableArm, layoutSettled, settleControl, stateOf } from './helpers2.ts';
import { POSE_A, names, placeArm } from './phase4-helpers.ts';
import { slow } from './slow.ts';
import type { BrowserContext, Locator, Page } from '@playwright/test';

/**
 * The page's corrections of ruling 152 and 160(d) (T7.16b; the build is T7.12a), tested through the
 * page against the fake robot, from the rulings and `ui.md`, without reading the page's code first:
 *
 *  - 152(a): the Enable dialog under a latched Stop, with a Stop sequence in progress, and with lost
 *    control;
 *  - 152(c): the robot selector, the theme switch and the Log's filter act on the press that brings
 *    the window forward; a control that commands the robot does not;
 *  - 152(f): a disabled control says why (`ui.md` 4.9);
 *  - 152(g) and M7 12.3: the window under 1280 by 720: the line, and Stop inside the window;
 *  - 160(d): the list of recordings is bounded to the newest 50 and counts the rest.
 *
 * Headless Chromium cannot lose focus, so `Document.prototype.hasFocus` is stubbed through a flag
 * the test flips (the way `phase4-focus.spec.ts` does it); every such press is a real mouse press.
 */

declare global {
  interface Window {
    __focus: boolean;
  }
}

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
  expect(await page.evaluate(() => document.hasFocus())).toBe(value);
}

/** A real mouse press and release on the centre of a control that is on the screen. */
async function realPress(page: Page, target: Locator): Promise<void> {
  await target.scrollIntoViewIfNeeded();
  const box = await target.boundingBox();
  if (box === null) throw new Error('the control has no box');
  await page.mouse.move(box.x + box.width / 2, box.y + box.height / 2);
  await page.mouse.down();
  await page.mouse.up();
}

function enableDialog(page: Page): Locator {
  return page.getByTestId('confirm-enable');
}

function confirmButton(page: Page): Locator {
  return page.getByTestId('confirm-dialog').getByRole('button', { name: 'Enable' });
}

// ===================================================================================================
// 152(a): the Enable dialog
// ===================================================================================================

test.describe('152(a) the Enable dialog', () => {
  test('E61 Enable under a latched Stop that is at rest: the dialog opens, is enabled, and the arm is enabled', async ({
    page,
    server,
  }) => {
    /*
     * Rulings 9, 14, 142(a), 152(a): a latched Stop at rest allows Enable; the dialog used to
     * vanish the moment it opened, so Enable under a latch could never be confirmed.
     *
     * Proven by breaking the product: `ControlPanel.tsx`, the dialog's reason made to include a
     * latched Stop (`!access.youHold || summary?.latched === true`): the confirm button is
     * disabled and this test fails (catalogue B180).
     */
    test.setTimeout(slow(60_000));
    await openLive(page, server);
    await enableArm(page);
    await page.getByTestId('stop-button').click();
    await expect(stateOf(page)).toHaveAttribute('data-state', 'stop_latched', { timeout: slow(10_000) });
    await expect(page.getByTestId('stop-status')).toHaveAttribute('data-phase', 'at_rest', { timeout: slow(10_000) });
    // an arm the Stop sequence left enabled is disabled first, so that the Enable below is the
    // one that enables it
    await page.getByTestId('disable').click();
    await expect.poll(async () => (await server.snapshot()).enabled, { timeout: slow(10_000) }).toBe(false);
    await expect(stateOf(page)).toHaveAttribute('data-state', 'stop_latched');
    await server.clearReceived();

    await expect(page.getByTestId('enable')).toBeEnabled();
    await page.getByTestId('enable').click();
    await expect(enableDialog(page)).toBeVisible();
    // the dialog stays and is usable: no reason, the confirm enabled
    await page.waitForTimeout(500);
    await expect(enableDialog(page)).toBeVisible();
    await expect(page.getByTestId('confirm-dialog').getByTestId('confirm-unavailable')).toHaveCount(0);
    await expect(confirmButton(page)).toBeEnabled();
    await confirmButton(page).click();
    await expect.poll(async () => (await server.snapshot()).enabled, { timeout: slow(10_000) }).toBe(true);
    expect(await names(server)).toContain('enablerobot');
    await expect(page.getByTestId('control-error')).toHaveCount(0);
    await expect(enableDialog(page)).toHaveCount(0);
  });

  test('E62 Enable while the Stop sequence is still running: the server refuses (409) and its words are shown where refusals are shown', async ({
    page,
    server,
  }) => {
    /*
     * Ruling 152(a): "the server's answer decides (`stop_in_progress` while the sequence runs), and
     * is shown". The code the server gives is the first guard of `core.md` 7.3 G3 that fails: with
     * the arm still moving that is `not_at_rest` (checked before `stop_in_progress`); either is a
     * refusal the page must show, in the server's own words.
     *
     * The scene is made, not raced (T7.16d). Before, the arm was enabled by this page and set
     * creeping at 0.6 deg/s just before the Stop, and the race of the creep against the latch was
     * repeated: when the first view after the latch did not yet show the creep, the sequence came
     * to rest at once, the arm then crept under a latch at rest, which is motion of nobody's
     * (`core.md` 6.2: the Stop's attribution window (c) is "latched and not at rest"), so the
     * session's external latch was set (`moved_during_session`); after Clear Stop the test's own
     * Disable left the state `external_control`, as it must (rule D4: the external latch outlives
     * a disable until it is acknowledged), and its wait for `disabled` ran out (measured by
     * T7.16d on the fake robot: that sequence ends `external_control`, `moved_during_session`,
     * with the arm disabled). An arm that moves cannot be used instead: the Enable confirmation is
     * bound to the joint angles (`session.md` 7, `arm_moved` above 0.5 deg).
     *
     * Now the arm is still and the sequence cannot come to rest: the arm is enabled from outside
     * (no session of ours, so nothing latches the external state) and put in drag mode from
     * outside, and the fake robot ignores `StopDrag()`, `ResetRobot()` and `DisableRobot()`.
     * Stop sends `StopDrag()` (a simulated robot has the `drag` grant, `gripper.md` 11.4), and an
     * enabled arm whose drag flag stays on after it is never motionless for the sequence
     * (`motion.md` 12): it runs through its rungs to the instruction at 4.0 s and stays there. The
     * Enable is confirmed while it runs, before the disable rung's session reset at 2.5 s, which
     * would void the token: the reply is checked for that too.
     *
     * Proven by breaking the product: the same break as E61 (B180): the dialog is disabled under a
     * latch, so the confirm of this test cannot be pressed.
     */
    test.setTimeout(slow(60_000));
    await openLive(page, server);
    await settleControl(page);
    for (const fault of ['stop_drag_ignored', 'reset_ignored', 'disable_ignored']) await server.fault(fault, true);
    await server.sim('set_power', { powered: true, enabled: true });
    await server.sim('set_dragging', { dragging: true });
    await expect(stateOf(page)).toHaveAttribute('data-state', 'external_control', { timeout: slow(10_000) });
    await server.clearReceived();
    const pressed = Date.now();
    expect((await server.api('POST', '/stop', {})).status).toBe(200);
    await expect(stateOf(page)).toHaveAttribute('data-state', 'stop_latched', { timeout: slow(5_000) });
    await expect(page.getByTestId('enable')).toBeEnabled();
    await page.getByTestId('enable').click();
    await expect(enableDialog(page)).toBeVisible();
    const answered = page.waitForResponse((r) => r.url().endsWith('/enable') && r.request().method() === 'POST');
    await confirmButton(page).click();
    const reply = await answered;
    const confirmedAfterMs = Date.now() - pressed;
    const body = ((await reply.json()) as { error: { code: string; message: string } }).error;
    const where = `${body.code}, confirmed ${String(confirmedAfterMs)} ms after Stop`;
    console.log(`[E62] refused ${where}`);
    expect(await page.getByTestId('stop-status').getAttribute('data-phase'), where).not.toBe('at_rest');
    expect(reply.status(), where).toBe(409);
    expect(['stop_in_progress', 'not_at_rest'], where).toContain(body.code);
    expect(body.message.length).toBeGreaterThan(0);
    // shown where the panel shows refusals, in the server's own words; the dialog is gone
    await expect(page.getByTestId('control-error')).toContainText(body.message);
    await expect(enableDialog(page)).toHaveCount(0);
    expect(await names(server), 'EnableRobot() was written for a refused Enable').not.toContain('enablerobot');
    expect(await names(server), 'Stop sent StopDrag()').toContain('stopdrag');
    // the scene ends: drag mode off, the sequence comes to rest
    for (const fault of ['stop_drag_ignored', 'reset_ignored', 'disable_ignored']) await server.fault(fault, false);
    await server.sim('set_dragging', { dragging: false });
    await expect(page.getByTestId('stop-status')).toHaveAttribute('data-phase', 'at_rest', { timeout: slow(15_000) });
  });

  test('E63 control lost while the Enable dialog is open: the dialog stays, its confirm is disabled, with the words, and nothing can be sent from it', async ({
    page,
    server,
    context,
  }) => {
    /*
     * Rulings 136(d), 138(c), 152(a): the dialog never closes by itself; only Cancel or Escape
     * closes it; with control lost the confirm is disabled and the reason is the panel's own hint.
     *
     * Proven by breaking the product: `ControlPanel.tsx`, the lost-control line of the dialog's
     * reason removed (`else if (!access.youHold) dialogReason = ...` made `else if (false) ...`):
     * the confirm stays enabled after control is taken away and this test fails (catalogue B181).
     */
    test.setTimeout(slow(90_000));
    const seen = watch(page);
    await openLive(page, server);
    await enableArm(page);
    await page.getByTestId('disable').click();
    await expect(stateOf(page)).toHaveAttribute('data-state', 'disabled', { timeout: slow(10_000) });
    await page.getByTestId('enable').click();
    await expect(enableDialog(page)).toBeVisible();
    await expect(confirmButton(page)).toBeEnabled();
    await server.clearReceived();

    const second = await context.newPage();
    await openLive(second, server);
    await expect(second.getByTestId('lock-take-over')).toBeVisible();
    await second.getByTestId('lock-take-over').click();
    await expect(second.getByTestId('topbar-control')).toHaveAttribute('data-you-hold', 'true', { timeout: slow(10_000) });
    await expect(page.getByTestId('topbar-control')).toHaveAttribute('data-you-hold', 'false', { timeout: slow(10_000) });

    // the dialog stays; the confirm is off; the reason is in words and is the panel's own hint
    const dialog = page.getByTestId('confirm-dialog');
    await expect(dialog).toBeVisible();
    await expect(enableDialog(page)).toBeVisible();
    await expect(dialog.getByTestId('confirm-unavailable')).toHaveAttribute('role', 'alert');
    const reason = (await dialog.getByTestId('confirm-unavailable').textContent()) ?? '';
    expect(reason.trim().length).toBeGreaterThan(0);
    expect(reason).toMatch(/control/i);
    await expect(page.getByTestId('control-hint')).toHaveText(reason);
    await expect(confirmButton(page)).toBeDisabled();
    // a real click on the disabled confirm changes nothing, and the dialog is still there later
    const writes = seen.writes().length;
    await confirmButton(page).click({ force: true, timeout: slow(5_000) });
    await page.keyboard.press('Enter');
    await page.waitForTimeout(500);
    await expect(dialog).toBeVisible();
    expect(seen.writes().length, 'the page sent a request from a disabled dialog').toBe(writes);
    expect(await names(server)).not.toContain('enablerobot');
    expect((await server.snapshot()).enabled).toBe(false);
    // only Cancel closes it
    await dialog.getByRole('button', { name: 'Cancel' }).click();
    await expect(dialog).toHaveCount(0);
    await second.close();
  });
});

// ===================================================================================================
// 152(c): the focus rule and what only changes the view
// ===================================================================================================

test.describe('152(c) the press that brings the window forward', () => {
  test.use({ serverConfig: 'config-two.yaml' });

  test('E64 the robot selector, the theme switch and the Log filter act on the press that brings the window forward; Enable does not', async ({
    page,
    server,
    context,
  }) => {
    /*
     * Ruling 152(c): what only changes the view is exempt from the focus rule (ruling 138(a)); a
     * control that commands the robot is not: its first press without document focus does nothing.
     *
     * Proven by breaking the product: `App.tsx`, `data-press-free` removed from the robot selector
     * (catalogue B182) and from the theme switch (B183), and `LogPanel.tsx`, from the Log filter
     * (B184): the press is swallowed and the matching check fails. And the rule itself:
     * `focusGuard.ts` made to swallow nothing (`swallowing = false && ...`, B185) lets the Enable
     * press of the last part through and this test fails there.
     */
    test.setTimeout(slow(90_000));
    await stubFocus(context);
    const seen = watch(page);
    await openLive(page, server);
    await settleControl(page);
    await server.clearReceived();
    await setFocus(page, false);

    // the robot selector: the press reaches the select (a native select takes the focus from the
    // press; a swallowed press does not give it the focus)
    const select = page.getByTestId('robot-select').locator('select');
    await realPress(page, select);
    expect(await select.evaluate((el) => el === document.activeElement), 'the robot selector took the press').toBe(true);
    await page.keyboard.press('Escape'); // closes the list a headed browser would have opened

    // the theme switch: "Dark" chosen by the press
    const before = await page.evaluate(() => document.documentElement.dataset['theme'] ?? 'system');
    expect(before).not.toBe('dark');
    await realPress(page, page.getByTestId('theme-toggle').getByRole('radio', { name: 'Dark' }));
    await expect.poll(() => page.evaluate(() => document.documentElement.dataset['theme'])).toBe('dark');
    await realPress(page, page.getByTestId('theme-toggle').getByRole('radio', { name: 'Light' }));
    await expect.poll(() => page.evaluate(() => document.documentElement.dataset['theme'])).toBe('light');

    // the Log's filter: "Warnings and errors" chosen by the press
    const filter = page.getByTestId('log-filter');
    await expect(filter.getByRole('radio', { name: 'All' })).toBeChecked();
    await realPress(page, filter.getByRole('radio', { name: 'Warnings and errors' }));
    await expect(filter.getByRole('radio', { name: 'Warnings and errors' })).toBeChecked();

    // none of them sent anything to the robot or to the server
    expect(seen.writes(), 'a view control sent a request').toEqual([]);
    expect((await names(server)).filter((n) => !/^(robotmode|getangle|getpose|geterrorid)/.test(n))).toEqual([]);

    // a control that commands the robot does not: the Enable press brings no dialog and sends nothing
    const enable = page.getByTestId('enable');
    await expect(enable).toBeEnabled();
    await realPress(page, enable);
    await page.waitForTimeout(400);
    await expect(enableDialog(page)).toHaveCount(0);
    expect(seen.writes().filter((w) => w.includes('/confirmations')), 'Enable sent a request on the first press').toEqual([]);
    // the next press, with focus, works
    await setFocus(page, true);
    await realPress(page, enable);
    await expect(enableDialog(page)).toBeVisible();
    await page.getByTestId('confirm-dialog').getByRole('button', { name: 'Cancel' }).click();
    expect((await server.snapshot()).enabled).toBe(false);
  });
});

// ===================================================================================================
// 152(f): a disabled control says why
// ===================================================================================================

test.describe('152(f) a disabled control says why', () => {
  test.use({ serverConfig: 'config-motion.yaml' });

  /** One disabled control and the words beside it (`ui.md` 4.9), by the hint's test id. */
  interface Row {
    control: string;
    hint: string;
    words: string | RegExp;
  }

  const NOT_ENABLED = 'The arm was not enabled by this dashboard session. Enable it here first.';

  async function expectEach(page: Page, rows: Row[]): Promise<void> {
    for (const row of rows) {
      const control = page.getByTestId(row.control).first();
      await expect(control, `${row.control} is disabled`).toBeDisabled();
      await expect(page.getByTestId(row.hint).first(), `${row.control}: words beside it`).toHaveText(row.words);
    }
  }

  test('E65 on a fresh page, every disabled control of the Control, Jog, Points and Gripper panels has its reason in words', async ({
    page,
    server,
  }) => {
    test.setTimeout(slow(60_000));
    await placeArm(server, POSE_A);
    await openLive(page, server);
    await settleControl(page);
    const joints = Array.from({ length: 6 }, (_, i) => i + 1).flatMap((n) => [`jog-j${String(n)}-minus`, `jog-j${String(n)}-plus`]);
    const steps = ['x', 'y', 'z', 'rx', 'ry', 'rz'].flatMap((a) => [`step-${a}-minus`, `step-${a}-plus`]);
    await expectEach(page, [
      { control: 'power-on', hint: 'control-hint-power-on', words: /^The robot is disabled\. Power On needs the robot to be powered off\.$/ },
      { control: 'disable', hint: 'control-hint-disable', words: /^The robot is disabled\. Disable needs the robot to be .+\.$/ },
      { control: 'clear-errors', hint: 'control-hint-clear-errors', words: /^The robot is disabled\. Clear Errors needs the robot to be error\.$/ },
      ...joints.map((control) => ({ control, hint: 'jog-hint', words: NOT_ENABLED })),
      ...steps.map((control) => ({ control, hint: 'step-hint', words: NOT_ENABLED })),
      { control: 'drag-toggle', hint: 'drag-hint', words: NOT_ENABLED },
      { control: 'goto-run', hint: 'goto-hint', words: NOT_ENABLED },
      { control: 'point-save', hint: 'points-hint', words: NOT_ENABLED },
      { control: 'gripper-home', hint: 'gripper-hint', words: 'The gripper is not connected. Press Connect gripper.' },
    ]);
    // the Enable button is the one the state allows: enabled, and no reason beside it
    await expect(page.getByTestId('enable')).toBeEnabled();
    await expect(page.getByTestId('control-hint-enable')).toHaveCount(0);
  });

  test('E66 with the arm enabled: Enable says why it is off, an empty point name and a missing path say so, and a force outside 20 to 100 says so', async ({
    page,
    server,
  }) => {
    test.setTimeout(slow(90_000));
    await placeArm(server, POSE_A);
    await openLive(page, server);
    await page.getByTestId('panel-gripper').scrollIntoViewIfNeeded();
    await page.getByTestId('gripper-connect').click();
    await expect(page.getByTestId('gripper-comms')).toHaveAttribute('data-comms', 'ok', { timeout: slow(15_000) });
    await enableArm(page);

    // Control panel: Enable is off in `enabled_idle`, with the state's words
    await expect(page.getByTestId('enable')).toBeDisabled();
    await expect(page.getByTestId('control-hint-enable')).toHaveText(
      /^The robot is enabled idle\. Enable needs the robot to be disabled, enabled unclaimed, paused or stop latched\.$/,
    );
    await expect(page.getByTestId('power-on')).toBeDisabled();
    await expect(page.getByTestId('control-hint-power-on')).toHaveText(/^The robot is enabled idle\. Power On needs/);

    // Points: an empty name
    await page.getByTestId('panel-points').scrollIntoViewIfNeeded();
    await expect(page.getByTestId('point-name')).toHaveValue('');
    await expect(page.getByTestId('point-save')).toBeDisabled();
    await expect(page.getByTestId('point-name-hint')).toHaveText('Type a name for the point.');
    await page.getByTestId('point-name').fill('Home');
    await expect(page.getByTestId('point-save')).toBeEnabled();
    await expect(page.getByTestId('point-name-hint')).toHaveCount(0);

    // Go-to: no path has been checked
    await expect(page.getByTestId('goto-run')).toBeDisabled();
    await expect(page.getByTestId('goto-hint')).toHaveText('No path is ready. Check a path to a saved point first.');

    // Gripper: a force the box does not accept
    await page.getByTestId('panel-gripper').scrollIntoViewIfNeeded();
    for (const bad of ['5', '19', '101', '', 'abc', '50.5']) {
      await page.getByTestId('gripper-force').fill(bad);
      await expect(page.getByTestId('gripper-force-apply'), `force "${bad}"`).toBeDisabled();
      await expect(page.getByTestId('gripper-force-hint'), `force "${bad}"`).toHaveText('Enter a whole number from 20 to 100.');
    }
    for (const good of ['20', '60', '100']) {
      await page.getByTestId('gripper-force').fill(good);
      await expect(page.getByTestId('gripper-force-hint'), `force "${good}"`).toHaveCount(0);
    }
  });
});

// ===================================================================================================
// 152(g) and M7 12.3: the window under 1280 by 720
// ===================================================================================================

test.describe('152(g) a window smaller than 1280 by 720', () => {
  const SENTENCE =
    'This window is smaller than 1280 by 720. Parts of the dashboard are off the screen. Make the window larger.';

  async function stopBoxInside(page: Page, width: number, height: number): Promise<void> {
    const box = await page.getByTestId('stop-button').boundingBox();
    expect(box, 'the Stop button has a box').not.toBeNull();
    if (box === null) return;
    expect(box.x, `Stop's left edge at ${String(width)} by ${String(height)}`).toBeGreaterThanOrEqual(0);
    expect(box.y, 'top edge').toBeGreaterThanOrEqual(0);
    expect(box.x + box.width, `Stop's right edge ${String(box.x + box.width)}`).toBeLessThanOrEqual(width);
    expect(box.y + box.height, 'bottom edge').toBeLessThanOrEqual(height);
    // and it is what is on top at its centre
    const top = await page.evaluate(
      ({ x, y }) => document.elementFromPoint(x, y)?.closest('[data-testid]')?.getAttribute('data-testid') ?? null,
      { x: box.x + box.width / 2, y: box.y + box.height / 2 },
    );
    expect(top, 'what lies at the centre of the Stop button').toBe('stop-button');
  }

  for (const [width, height] of [
    [800, 500],
    [1024, 600],
    [1279, 720],
    [1280, 719],
  ] as const) {
    test(`E67 at ${String(width)} by ${String(height)}: the line is shown, Stop's box is inside the window and a press latches Stop`, async ({
      page,
      server,
    }) => {
      /*
       * Ruling 152(g), M7 12.3: whatever the window, Stop is wholly inside it and pressable without
       * scrolling; the line says the window is too small and hides and disables nothing.
       *
       * Proven by breaking the product: `AppShell.css`, the Stop region's `right: 0` made
       * `right: -300px` (the button then leaves the window at every size here): the box check
       * fails in all four cases (catalogue B186). (`position: fixed` made `absolute` changes
       * nothing: the page scrolls inside its own container, so that is not a break.)
       */
      test.setTimeout(slow(60_000));
      await page.setViewportSize({ width: 1280, height: 720 });
      await openLive(page, server);
      await enableArm(page);
      await layoutSettled(page, 'enabled_idle'); // ruling 170(a)
      await expect(page.getByTestId('window-too-small')).toHaveCount(0);
      await page.setViewportSize({ width, height });
      const line = page.getByTestId('window-too-small');
      await expect(line).toBeVisible();
      await expect(line).toHaveText(SENTENCE);
      await stopBoxInside(page, width, height);
      // it hides nothing and disables nothing: the page's controls are all still there and enabled
      await expect(page.getByTestId('stop-button')).toBeEnabled();
      await expect(page.getByTestId('disable')).toBeEnabled();
      // a real press at the button's centre latches Stop (no scrolling first)
      const box = (await page.getByTestId('stop-button').boundingBox()) as { x: number; y: number; width: number; height: number };
      await page.mouse.click(box.x + box.width / 2, box.y + box.height / 2);
      await expect(stateOf(page)).toHaveAttribute('data-state', 'stop_latched', { timeout: slow(10_000) });
    });
  }

  test('E68 at 1280 by 720 and larger the line is absent, and it comes and goes with the window', async ({ page, server }) => {
    test.setTimeout(slow(60_000));
    await page.setViewportSize({ width: 1280, height: 720 });
    await openLive(page, server);
    await layoutSettled(page); // ruling 170(a): measured once the state's words are shown
    await expect(page.getByTestId('window-too-small')).toHaveCount(0);
    await stopBoxInside(page, 1280, 720);
    await page.setViewportSize({ width: 1920, height: 1080 });
    await expect(page.getByTestId('window-too-small')).toHaveCount(0);
    await page.setViewportSize({ width: 1000, height: 800 });
    await expect(page.getByTestId('window-too-small')).toHaveText(SENTENCE);
    await page.setViewportSize({ width: 1280, height: 720 });
    await expect(page.getByTestId('window-too-small')).toHaveCount(0);
  });
});

// ===================================================================================================
// 160(d): the list of recordings
// ===================================================================================================

test.describe('160(d) the list of recordings is bounded', () => {
  async function record(server: SimServer, label: string): Promise<void> {
    const started = await server.api('POST', '/robots/cr3/recordings', { label });
    expect(started.status, JSON.stringify(started.body)).toBeLessThan(300);
    const stopped = await server.api('POST', '/robots/cr3/recordings/stop');
    expect(stopped.status, JSON.stringify(stopped.body)).toBeLessThan(300);
  }

  async function serverNames(server: SimServer): Promise<string[]> {
    const listed = await server.api('GET', '/robots/cr3/recordings');
    return (listed.body as unknown as { items: { name: string }[] }).items.map((r) => r.name);
  }

  test('E69 with 50 recordings no line; with 51, 52 and 53 the 50 newest are listed and the line counts the rest', async ({ page, server }) => {
    test.setTimeout(slow(240_000));
    const label = (n: number): string => `r${String(n).padStart(2, '0')}`;
    for (let n = 1; n <= 50; n += 1) await record(server, label(n));
    await openLive(page, server);
    await settleControl(page);
    await expect(page.getByTestId('record-item')).toHaveCount(50, { timeout: slow(10_000) });
    await expect(page.getByTestId('recordings-more'), 'exactly 50: no line').toHaveCount(0);
    await expect(page.getByTestId('record-list')).toHaveAttribute('data-count', '50');

    await record(server, label(51));
    await page.reload();
    await expect(page.getByTestId('app')).toHaveAttribute('data-phase', 'live', { timeout: slow(10_000) });
    await expect(page.getByTestId('record-item')).toHaveCount(50, { timeout: slow(10_000) });
    await expect(page.getByTestId('recordings-more')).toHaveAttribute('data-count', '1');
    await expect(page.getByTestId('recordings-more')).toHaveText(
      '1 older recording is not listed here. It is a CSV file on the PC that runs the server.',
    );

    await record(server, label(52));
    await record(server, label(53));
    await page.reload();
    await expect(page.getByTestId('app')).toHaveAttribute('data-phase', 'live', { timeout: slow(10_000) });
    const items = page.getByTestId('record-item');
    await expect(items).toHaveCount(50, { timeout: slow(10_000) });
    await expect(page.getByTestId('record-list')).toHaveAttribute('data-count', '50');
    await expect(page.getByTestId('record-list')).toHaveAttribute('data-total', '53');
    await expect(page.getByTestId('recordings-more')).toHaveAttribute('data-count', '3');
    await expect(page.getByTestId('recordings-more')).toHaveText(
      '3 older recordings are not listed here. They are CSV files on the PC that runs the server.',
    );
    // the newest first: r53 on top, r04 last; the three oldest (r01 to r03) are the ones left out
    const shown = await items.evaluateAll((els) => els.map((e) => e.getAttribute('data-name') ?? ''));
    expect(shown[0]).toContain('-cr3-r53.csv');
    expect(shown[49]).toContain('-cr3-r04.csv');
    for (const out of ['r01', 'r02', 'r03']) expect(shown.some((n) => n.includes(`-cr3-${out}.csv`))).toBe(false);
    const all = await serverNames(server);
    expect(all).toHaveLength(53);
    expect(shown).toEqual(all.slice(0, 50));
    // nothing was deleted: the files are all there
    expect(await serverNames(server)).toHaveLength(53);
  });
});
