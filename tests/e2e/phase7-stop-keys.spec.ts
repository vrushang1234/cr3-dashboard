import { expect, openLive, test, watch, type SimServer } from './fixtures.ts';
import { enableArm, receivedNames, stateOf } from './helpers2.ts';
import { POSE_A, distance, pointRow, pressButton, twoPointsAndEnable } from './phase4-helpers.ts';
import { atRest, countSent, joints, press, release } from './motion-helpers.ts';
import { slow } from './slow.ts';
import type { Page } from '@playwright/test';

/**
 * Ruling 157(b): the second person presses the page's Stop while the operator's mouse holds a
 * button. With one mouse that is only possible from the keyboard (`ui.md` 4.1, 4.3: Stop takes
 * the keyboard like any button that moves nothing; no key starts or ends a hold; only the window
 * losing focus does). Proven here on the built page, against the fake robot.
 */

test.use({ serverConfig: 'config-motion.yaml' });

const MAX_PRESSES = 120;

/** The test id (or tag) of the focused element. */
async function focused(page: Page): Promise<string> {
  return page.evaluate(() => {
    const el = document.activeElement;
    if (el === null || el === document.body) return 'body';
    return (
      el.getAttribute('data-testid') ?? `<${el.tagName.toLowerCase()}>${(el.textContent ?? '').slice(0, 20)}`
    );
  });
}

interface Reach {
  presses: number;
  path: string[];
}

/** Press `key` until the Stop button has the focus (at most MAX_PRESSES); `presses` is -1 if never. */
async function reachStop(page: Page, key: 'Tab' | 'Shift+Tab'): Promise<Reach> {
  const path: string[] = [await focused(page)];
  for (let n = 1; n <= MAX_PRESSES; n += 1) {
    await page.keyboard.press(key);
    const now = await focused(page);
    path.push(now);
    if (now === 'stop-button') return { presses: n, path };
  }
  return { presses: -1, path };
}

async function moving(server: SimServer, from: number[], deg = 0.3): Promise<void> {
  await expect
    .poll(async () => distance(await joints(server), from), { timeout: slow(10_000) })
    .toBeGreaterThan(deg);
}

/** The arm keeps moving: it gets further from where it was a moment ago. */
async function stillMoving(page: Page, server: SimServer, label: string): Promise<void> {
  const mark = await joints(server);
  try {
    await expect
      .poll(async () => distance(await joints(server), mark), { timeout: slow(5_000), message: label })
      .toBeGreaterThan(0.3);
  } catch (error) {
    const status = page.getByTestId('motion-status');
    const ended = (await status.count()) > 0 ? await status.getAttribute('data-end-reason') : null;
    const goto = page.getByTestId('goto-status');
    const gotoEnded = (await goto.count()) > 0 ? await goto.getAttribute('data-end-reason') : null;
    throw new Error(
      `${label}: joints ${JSON.stringify(await joints(server))}, motion end reason ${String(ended)}, go-to end reason ${String(gotoEnded)}; ${String(error)}`,
    );
  }
}

function stopPosts(seen: ReturnType<typeof watch>): string[] {
  return seen.requests
    .filter((r) => r.method() === 'POST' && new URL(r.url()).pathname.replace(/^\/api\/v1/, '') === '/stop')
    .map((r) => r.url());
}

/** After a planned stop: the log line, the commands the fake robot did and did not get, the latch. */
async function expectPlannedStop(
  page: Page,
  server: SimServer,
  seen: ReturnType<typeof watch>,
  what: string,
): Promise<void> {
  await expect(
    page.getByTestId('log-entry').filter({ hasText: 'Motion ended (stop)' }),
    `${what}: the Log shows the motion ended by the stop`,
  ).not.toHaveCount(0, { timeout: slow(5_000) });
  await expect(page.getByTestId('stop-status'), `${what}: Stop is latched`).toHaveAttribute(
    'data-phase',
    'at_rest',
    { timeout: slow(10_000) },
  );
  await atRest(server);
  const names = await receivedNames(server);
  expect(names.filter((n) => n === 'resetrobot'), `${what}: ResetRobot() received`).toEqual([]);
  expect(names.filter((n) => n === 'disablerobot'), `${what}: DisableRobot() received`).toEqual([]);
  expect(stopPosts(seen), `${what}: POST /stop requests`).toHaveLength(1);
  await expect(page.getByTestId('estop-overlay')).toHaveCount(0);
}

async function clearStopWorks(page: Page, what: string): Promise<void> {
  await expect(page.getByTestId('clear-stop')).toBeEnabled();
  await page.getByTestId('clear-stop').click();
  await expect(stateOf(page), `${what}: Clear Stop`).toHaveAttribute('data-state', 'enabled_idle', {
    timeout: slow(5_000),
  });
  await expect(page.getByTestId('stop-status')).toHaveCount(0);
}

/* (a), (b) a joint jog held by the mouse ------------------------------------------------------- */

for (const stopKey of ['Space', 'Enter'] as const) {
  test(`SK1 a joint jog held by the mouse: Tab to Stop ends nothing, ${stopKey} on Stop stops by the planned stop`, async ({
    page,
    server,
  }) => {
    test.setTimeout(slow(60_000));
    const seen = watch(page);
    await openLive(page, server);
    await enableArm(page);
    await page.getByTestId('panel-jog').scrollIntoViewIfNeeded();
    const start = await joints(server);
    await press(page, 'jog-j1-plus');
    await moving(server, start);
    await server.clearReceived();

    // (a) the keys that move the focus do not end the jog.
    const reach = await reachStop(page, 'Tab');
    expect(reach.presses, `Stop reached; focus path ${reach.path.join(' > ')}`).toBeGreaterThan(0);
    await stillMoving(page, server, 'the arm keeps moving with the focus on Stop');
    expect(countSent(seen, 'motion_stop'), 'no key stopped the motion').toBe(0);
    expect(stopPosts(seen)).toHaveLength(0);

    // (b) the key on the focused Stop button.
    await page.keyboard.press(stopKey);
    await expectPlannedStop(page, server, seen, `joint jog, ${stopKey}`);
    await release(page); // the mouse comes up after the stop: nothing more is sent
    await page.waitForTimeout(500);
    expect(stopPosts(seen), 'POST /stop after the mouse came up').toHaveLength(1);
    await clearStopWorks(page, `joint jog, ${stopKey}`);
    expect(seen.consoleErrors).toEqual([]);
  });
}

/* (c) Hold to run of a go-to ------------------------------------------------------------------- */

for (const stopKey of ['Space', 'Enter'] as const) {
  test(`SK2 Hold to run held by the mouse: Tab to Stop ends nothing, ${stopKey} on Stop stops by the planned stop`, async ({
    page,
    server,
  }) => {
    test.setTimeout(slow(90_000));
    const seen = watch(page);
    await twoPointsAndEnable(page, server); // the arm is at B
    await pointRow(page, 'A').getByTestId('point-plan-joint').click();
    await expect(page.getByTestId('goto-plan')).toHaveAttribute('data-status', 'ready', {
      timeout: slow(15_000),
    });
    const before = await joints(server);
    await server.clearReceived();
    await pressButton(page, 'goto-run');
    await expect(page.getByTestId('goto-status')).toHaveText('Moving.');
    await moving(server, before, 1);

    const reach = await reachStop(page, 'Tab');
    expect(reach.presses, `Stop reached; focus path ${reach.path.join(' > ')}`).toBeGreaterThan(0);
    await stillMoving(page, server, 'the arm keeps moving with the focus on Stop');
    expect(countSent(seen, 'motion_stop'), 'no key stopped the motion').toBe(0);
    expect(stopPosts(seen)).toHaveLength(0);
    expect(distance(await joints(server), POSE_A), 'it has not arrived yet').toBeGreaterThan(0.5);

    await page.keyboard.press(stopKey);
    await expectPlannedStop(page, server, seen, `go-to, ${stopKey}`);
    await page.mouse.up();
    await page.waitForTimeout(500);
    expect(stopPosts(seen), 'POST /stop after the mouse came up').toHaveLength(1);
    await clearStopWorks(page, `go-to, ${stopKey}`);
    expect(seen.consoleErrors).toEqual([]);
  });
}

/* (d) how many presses it takes ---------------------------------------------------------------- */

/** One line per attempt: the presses, and how long the walk of the focus was. */
function summarise(id: string, key: string, reaches: Reach[]): string {
  return `${id} + ${key}: presses ${reaches.map((r) => String(r.presses)).join(', ')}`;
}

test('SK3 measure: the presses of Tab and Shift+Tab from each held jog button to Stop', async ({
  page,
  server,
}, testInfo) => {
  test.setTimeout(slow(300_000));
  await openLive(page, server);
  await enableArm(page);
  const lines: string[] = [];
  const detail: string[] = [];

  // Where Stop is in the document: the last tabbable element?
  const order = await page.evaluate(() => {
    const all = [
      ...document.querySelectorAll<HTMLElement>('button, a[href], input, select, textarea, [tabindex]'),
    ].filter((e) => !(e as HTMLButtonElement).disabled && e.tabIndex >= 0 && e.getClientRects().length > 0);
    return {
      total: all.length,
      stopNumber: all.findIndex((e) => e.getAttribute('data-testid') === 'stop-button') + 1,
      sim: all.filter((e) => (e.getAttribute('data-testid') ?? '').startsWith('sim-')).length,
    };
  });
  lines.push(
    `tabbable elements: ${String(order.total)}; Stop is number ${String(order.stopNumber)} (the simulator panel adds some of them: ${String(order.sim)} with a sim- id)`,
  );
  expect(order.stopNumber, 'Stop is the last tabbable element of the document').toBe(order.total);

  await page.getByTestId('panel-jog').scrollIntoViewIfNeeded();
  for (const id of ['jog-j1-plus', 'jog-j6-plus', 'jog-j1-minus', 'step-x-plus']) {
    for (const key of ['Tab', 'Shift+Tab'] as const) {
      const reaches: Reach[] = [];
      for (let rep = 0; rep < 3; rep += 1) {
        await atRest(server);
        await expect(stateOf(page)).toHaveAttribute('data-state', 'enabled_idle', { timeout: slow(10_000) });
        await press(page, id);
        await page.waitForTimeout(300);
        const onHeld = await focused(page);
        const reach = await reachStop(page, key);
        expect(reach.presses, `${id} ${key} reaches Stop`).toBeGreaterThan(0);
        reaches.push(reach);
        detail.push(`${id} ${key} rep ${String(rep + 1)}: focus after the press [${onHeld}] then ${reach.path.slice(1).join(' > ')}`);
        await release(page);
        await page.waitForTimeout(300);
        await page.evaluate(() => {
          (document.activeElement as HTMLElement | null)?.blur();
        });
      }
      lines.push(summarise(id, key, reaches));
    }
  }
  await testInfo.attach('stop-key-paths', { body: detail.join('\n'), contentType: 'text/plain' });
  console.log(lines.join('\n'));
});

test('SK4 measure: the presses of Tab and Shift+Tab from a held Hold to run to Stop', async ({
  page,
  server,
}, testInfo) => {
  test.setTimeout(slow(180_000));
  await twoPointsAndEnable(page, server); // the arm is at B
  const lines: string[] = [];
  const detail: string[] = [];
  for (const key of ['Tab', 'Shift+Tab'] as const) {
    const reaches: Reach[] = [];
    for (let rep = 0; rep < 2; rep += 1) {
      await atRest(server);
      await pointRow(page, rep === 0 ? 'A' : 'B').getByTestId('point-plan-joint').click();
      await expect(page.getByTestId('goto-plan')).toHaveAttribute('data-status', 'ready', {
        timeout: slow(15_000),
      });
      const before = await joints(server);
      await pressButton(page, 'goto-run');
      await moving(server, before, 1);
      const onHeld = await focused(page);
      const reach = await reachStop(page, key);
      expect(reach.presses, `Hold to run ${key} reaches Stop`).toBeGreaterThan(0);
      reaches.push(reach);
      detail.push(`goto-run ${key} rep ${String(rep + 1)}: focus after the press [${onHeld}] then ${reach.path.slice(1).join(' > ')}`);
      await page.mouse.up();
      await atRest(server);
      await page.evaluate(() => {
        (document.activeElement as HTMLElement | null)?.blur();
      });
    }
    lines.push(summarise('goto-run', key, reaches));
  }
  await testInfo.attach('stop-key-paths', { body: detail.join('\n'), contentType: 'text/plain' });
  console.log(lines.join('\n'));
});

/* (e) ruling 163(b): the focus goes to Stop BEFORE the motion --------------------------------- */

interface Outline {
  style: string;
  width: string;
  color: string;
}

async function outlineOfStop(page: Page): Promise<Outline> {
  return page.getByTestId('stop-button').evaluate((el) => {
    const s = getComputedStyle(el);
    return { style: s.outlineStyle, width: s.outlineWidth, color: s.outlineColor };
  });
}

/**
 * The second person's step of the runbook (Phase 3 check 12, Phase 4 check 7 part 3): Tab presses
 * until the Stop button has the focus, and it shows the focus outline of `ui.md` 4 (the Stop
 * button's `:focus-visible` rule: a 3 px solid outline in the focus colour, 2 px off the button).
 */
async function focusStopFirst(page: Page): Promise<void> {
  const unfocused = await outlineOfStop(page);
  const reach = await reachStop(page, 'Tab');
  expect(reach.presses, `Stop reached by Tab; focus path ${reach.path.join(' > ')}`).toBeGreaterThan(0);
  expect(await focused(page)).toBe('stop-button');
  const ring = await outlineOfStop(page);
  expect(ring.style, 'the focused Stop has an outline style').not.toBe('none');
  expect(ring.width, 'and an outline width').not.toBe('0px');
  expect(ring, `the outline differs from the unfocused one (${JSON.stringify(unfocused)})`).not.toEqual(unfocused);
}

async function stopStillFocused(page: Page, what: string): Promise<void> {
  expect(await focused(page), `${what}: the focus is STILL on Stop`).toBe('stop-button');
  expect((await outlineOfStop(page)).style, `${what}: and the outline is still shown`).not.toBe('none');
}

/*
 * Proven by breaking the product (catalogue B193, B194): `StopButton.css`, the `:focus-visible`
 * rule's `outline: 3px solid var(--color-focus)` made `outline: none` (no outline: the first
 * assertion of `focusStopFirst` fails in SK5, SK6 and SK7); and `useHoldToRun.ts`, the
 * `event.preventDefault()` of `onPointerDown` removed (a press on a jog button or on Hold to run
 * then takes the focus from Stop: "the focus is STILL on Stop" fails in SK5 and SK6, and SK8's "the pointer press did not move the focus" fails).
 */
test('SK5 a joint jog: Stop focused first and outlined, the mouse held, the focus is still on Stop, one Space stops by the planned stop', async ({
  page,
  server,
}) => {
  test.setTimeout(slow(60_000));
  const seen = watch(page);
  await openLive(page, server);
  await enableArm(page);
  await page.getByTestId('panel-jog').scrollIntoViewIfNeeded();
  await focusStopFirst(page);

  const start = await joints(server);
  await press(page, 'jog-j1-plus');
  await moving(server, start);
  await server.clearReceived();
  await stopStillFocused(page, 'joint jog');
  await stillMoving(page, server, 'the arm keeps moving with the focus on Stop');
  expect(stopPosts(seen)).toHaveLength(0);

  await page.keyboard.press('Space');
  await expectPlannedStop(page, server, seen, 'joint jog, Stop focused first, Space');
  await release(page);
  await page.waitForTimeout(500);
  expect(stopPosts(seen), 'POST /stop after the mouse came up').toHaveLength(1);
  await clearStopWorks(page, 'joint jog, Stop focused first');
  expect(seen.consoleErrors).toEqual([]);
});

test('SK6 Hold to run of a go-to: Stop focused first and outlined, the mouse held, the focus is still on Stop, one Space stops by the planned stop', async ({
  page,
  server,
}) => {
  test.setTimeout(slow(90_000));
  const seen = watch(page);
  await twoPointsAndEnable(page, server); // the arm is at B
  await pointRow(page, 'A').getByTestId('point-plan-joint').click();
  await expect(page.getByTestId('goto-plan')).toHaveAttribute('data-status', 'ready', {
    timeout: slow(15_000),
  });
  await focusStopFirst(page);

  const before = await joints(server);
  await server.clearReceived();
  await pressButton(page, 'goto-run');
  await expect(page.getByTestId('goto-status')).toHaveText('Moving.');
  await moving(server, before, 1);
  await stopStillFocused(page, 'Hold to run');
  await stillMoving(page, server, 'the arm keeps moving with the focus on Stop');
  expect(stopPosts(seen)).toHaveLength(0);
  expect(distance(await joints(server), POSE_A), 'it has not arrived yet').toBeGreaterThan(0.5);

  await page.keyboard.press('Space');
  await expectPlannedStop(page, server, seen, 'go-to, Stop focused first, Space');
  await page.mouse.up();
  await page.waitForTimeout(500);
  expect(stopPosts(seen), 'POST /stop after the mouse came up').toHaveLength(1);
  await clearStopWorks(page, 'go-to, Stop focused first');
  expect(seen.consoleErrors).toEqual([]);
});

/* The two guards the runbook words ---------------------------------------------------------- */

test('SK7 Space pressed early (Stop focused, nothing held) latches a Stop with the arm at rest, and Clear Stop clears it', async ({
  page,
  server,
}) => {
  test.setTimeout(slow(60_000));
  const seen = watch(page);
  await openLive(page, server);
  await enableArm(page);
  await atRest(server);
  await focusStopFirst(page);
  await server.clearReceived();
  await page.keyboard.press('Space');
  await expect(stateOf(page)).toHaveAttribute('data-state', 'stop_latched', { timeout: slow(10_000) });
  await expect(page.getByTestId('stop-status')).toHaveAttribute('data-phase', 'at_rest', {
    timeout: slow(10_000),
  });
  await atRest(server);
  expect(stopPosts(seen), 'one POST /stop').toHaveLength(1);
  const names = await receivedNames(server);
  expect(names.filter((n) => n === 'resetrobot'), 'no ResetRobot()').toEqual([]);
  expect(names.filter((n) => n === 'disablerobot'), 'no DisableRobot()').toEqual([]);
  await clearStopWorks(page, 'an early Space');
  expect(seen.consoleErrors).toEqual([]);
});

test('SK8 the focus is NOT on Stop: Space on the focused other control does not stop the arm', async ({
  page,
  server,
}, testInfo) => {
  test.setTimeout(slow(60_000));
  const seen = watch(page);
  await openLive(page, server);
  await enableArm(page);
  await page.getByTestId('panel-jog').scrollIntoViewIfNeeded();
  // The second person has not pressed Tab enough times: the focus is on the theme choice (its second option), an
  // ordinary control of the top bar that a press of Space does something harmless to.
  const theme = page.getByTestId('theme-toggle').locator('button, input, select').nth(1);
  await theme.focus();
  const other = await focused(page);
  expect(other, 'a control other than Stop has the focus').not.toBe('stop-button');
  expect(other).not.toBe('body');
  const markup = async (): Promise<number> => page.evaluate(() => document.documentElement.outerHTML.length);
  const themeOf = async (): Promise<string> =>
    page.evaluate(() => document.documentElement.getAttribute('data-theme') ?? '(none)');
  const domBefore = await markup();
  const themeBefore = await themeOf();
  const start = await joints(server);
  await press(page, 'jog-j1-plus');
  await moving(server, start);
  await server.clearReceived();
  expect(await focused(page), 'the pointer press did not move the focus').toBe(other);

  await page.keyboard.press('Space');
  await stillMoving(page, server, 'the arm keeps moving after Space on another control');
  expect(stopPosts(seen), 'Space on another control sent no POST /stop').toHaveLength(0);
  expect(countSent(seen, 'motion_stop'), 'and no motion stop').toBe(0);
  await expect(stateOf(page)).not.toHaveAttribute('data-state', 'stop_latched');
  const what = `the focused control was ${other}; Space did this to it: theme ${themeBefore} -> ${await themeOf()}, page markup length ${String(domBefore)} -> ${String(await markup())}; focus now on ${await focused(page)}`;
  await testInfo.attach('space-on-another-control', { body: what, contentType: 'text/plain' });
  console.log(what);
  await release(page);
  expect(seen.consoleErrors).toEqual([]);
});
