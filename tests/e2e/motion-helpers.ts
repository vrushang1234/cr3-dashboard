import { expect, openLive, type SimServer, type Watch } from './fixtures.ts';
import type { Locator, Page } from '@playwright/test';
import { enableArm, stateOf } from './helpers2.ts';
import { slow } from './slow.ts';

/** Jogging and Cartesian steps (M5 section 8): helpers shared by the Phase 3 browser tests. */

export const JOINTS = [1, 2, 3, 4, 5, 6] as const;

export interface MotionFrame {
  t: number;
  type: string;
  reason: string;
  data: Record<string, unknown>;
}

/** The motion messages the page sent on its control socket, in order. */
export function motionSent(seen: Watch): MotionFrame[] {
  return seen
    .sent('/ws/control')
    .filter((f) => typeof f.data['type'] === 'string' && String(f.data['type']).startsWith('motion_'))
    .map((f) => ({
      t: f.t,
      type: String(f.data['type']),
      reason: String(f.data['reason'] ?? ''),
      data: f.data,
    }));
}

export function countSent(seen: Watch, type: string): number {
  return motionSent(seen).filter((f) => f.type === type).length;
}

/** The `motion_state` messages the page received. */
export function motionStates(seen: Watch): { status: string; code: unknown; end_reason: unknown }[] {
  return seen
    .frames('/ws/control')
    .filter((f) => f.data['type'] === 'motion_state')
    .map((f) => ({
      status: String(f.data['status']),
      code: f.data['code'],
      end_reason: f.data['end_reason'],
    }));
}

/**
 * Place the arm (before the page opens, so nothing counts as motion from outside), open the page,
 * enable the arm and bring the jog panel into view.
 */
export async function readyToMove(
  page: Page,
  server: SimServer,
  joints_deg?: number[],
): Promise<void> {
  if (joints_deg !== undefined) await server.sim('set_joints', { joints_deg });
  await openLive(page, server);
  await enableArm(page);
  await page.getByTestId('panel-jog').scrollIntoViewIfNeeded();
  await expect(page.getByTestId('jog-j1-plus')).toBeEnabled();
}

/**
 * How long a control's box must have been unchanged before it is pressed, in milliseconds. The
 * Points panel refreshes its view at most 5 times a second (`usePointsView`), so a hint there can
 * come or go up to 200 ms after the rest of the page has changed, and move what is below it
 * (BOARD.md ruling 183). 250 ms is one refresh period and a margin.
 */
export const STILL_BOX_MS = 250;

export interface Box {
  x: number;
  y: number;
  width: number;
  height: number;
}

function sameBox(a: Box, b: Box): boolean {
  return a.x === b.x && a.y === b.y && a.width === b.width && a.height === b.height;
}

function describeBox(b: Box): string {
  return `x=${String(b.x)} y=${String(b.y)} w=${String(b.width)} h=${String(b.height)}`;
}

/**
 * Press (and hold) a control with the real mouse, only once its box has stood still for
 * `STILL_BOX_MS`; the wait is before the press, so a time measured from the press is unchanged.
 * The pointer goes to the centre of the box (or to `at(box)`). After the press the box is read
 * again with the pointer in place, before the press: if the pointer is not inside it, this throws (no retry).
 * The caller waits for the control to be enabled, if it must be.
 */
export async function pressStill(
  page: Page,
  target: Locator,
  name: string,
  at?: (box: Box) => { x: number; y: number },
): Promise<void> {
  await target.scrollIntoViewIfNeeded();
  let box: Box | null = null;
  let sinceMs = 0;
  const deadline = performance.now() + slow(15_000);
  for (;;) {
    const now = await target.boundingBox();
    if (now === null) throw new Error(`${name} has no box`);
    if (box === null || !sameBox(box, now)) {
      box = now;
      sinceMs = performance.now();
    } else if (performance.now() - sinceMs >= STILL_BOX_MS) break;
    if (performance.now() > deadline) {
      throw new Error(`${name} did not stand still for ${String(STILL_BOX_MS)} ms in 15 s (last box ${describeBox(now)})`);
    }
    await page.waitForTimeout(25);
  }
  const point = at === undefined ? { x: box.x + box.width / 2, y: box.y + box.height / 2 } : at(box);
  await page.mouse.move(point.x, point.y);
  // The box is read again with the pointer in place and BEFORE the press. It cannot be read after
  // it: the press itself starts a motion, the page then shows the Points hint and the button moves
  // by itself (measured: 20 to 27 px, in 8 of 9 presses of the first version, which all pressed
  // the right button), so a check after the press fails a press that worked.
  const after = await target.boundingBox();
  const inside =
    after !== null &&
    point.x >= after.x &&
    point.x <= after.x + after.width &&
    point.y >= after.y &&
    point.y <= after.y + after.height;
  if (!inside) {
    throw new Error(
      `${name}: the pointer at (${String(point.x)}, ${String(point.y)}) is outside the control's box read just before the press ` +
        `(${after === null ? 'no box' : describeBox(after)}); the box measured before was ${describeBox(box)}: ` +
        'the control moved between measuring and pressing (BOARD.md ruling 183)',
    );
  }
  await page.mouse.down();
}

/** Press and hold a button with the real mouse (a trusted pointer press); waits until it is enabled. */
export async function press(page: Page, testId: string, requireEnabled = true): Promise<void> {
  const button = page.getByTestId(testId);
  await button.scrollIntoViewIfNeeded();
  // A person presses a button that is enabled; a disabled one would take no press at all.
  if (requireEnabled) await expect(button).toBeEnabled();
  await pressStill(page, button, testId);
}

export async function release(page: Page): Promise<void> {
  await page.mouse.up();
}

/** Hold a button for a stated time. */
export async function hold(page: Page, testId: string, ms: number): Promise<void> {
  await press(page, testId);
  await page.waitForTimeout(ms);
  await release(page);
}

/** The largest joint speed the fake robot reports. */
export async function maxSpeed(server: SimServer): Promise<number> {
  const snapshot = await server.snapshot();
  return Math.max(...snapshot.joint_speeds_deg_s.map((v) => Math.abs(v)));
}

/** Waits until the fake arm is at rest (no joint speed, nothing left to approach). */
export async function atRest(server: SimServer, timeoutMs: number = slow(10_000)): Promise<void> {
  await expect
    .poll(
      async () => {
        const first = await server.snapshot();
        const speed = Math.max(...first.joint_speeds_deg_s.map((v) => Math.abs(v)));
        const target = first.servo_target_deg;
        const gap =
          target === null
            ? 0
            : Math.max(...target.map((v, i) => Math.abs(v - (first.joints_deg[i] as number))));
        return Math.max(speed, gap);
      },
      { timeout: timeoutMs, message: 'the arm comes to rest' },
    )
    .toBeLessThan(0.02);
}

/** Waits until the page is back to enabled_idle and the arm is at rest. */
export async function settled(page: Page, server: SimServer): Promise<void> {
  await atRest(server);
  await expect(stateOf(page)).toHaveAttribute('data-state', 'enabled_idle', { timeout: slow(10_000) });
}

/** The joints the arm has now. */
export async function joints(server: SimServer): Promise<number[]> {
  return (await server.snapshot()).joints_deg;
}

/** Index of every joint whose angle changed by more than `eps_deg`. */
export function changed(before: number[], after: number[], eps_deg = 0.02): number[] {
  return after.flatMap((v, i) => (Math.abs(v - (before[i] as number)) > eps_deg ? [i + 1] : []));
}

/**
 * Records every value `data-state` of the top bar takes from now on, so a state that is shown for
 * a moment (external control) cannot be missed between two polls.
 */
export async function recordStates(page: Page): Promise<void> {
  await page.evaluate(() => {
    const w = window as unknown as { __states?: string[] };
    w.__states = [];
    const el = document.querySelector('[data-testid="topbar-state"]');
    if (el === null) return;
    const note = (): void => {
      w.__states?.push(el.getAttribute('data-state') ?? '');
    };
    note();
    new MutationObserver(note).observe(el, { attributes: true, attributeFilter: ['data-state'] });
  });
}

export async function statesSeen(page: Page): Promise<string[]> {
  return page.evaluate(() => (window as unknown as { __states?: string[] }).__states ?? []);
}

/** The names of every command the fake robot has received. */
export async function commandNames(server: SimServer): Promise<string[]> {
  return (await server.received()).map((c) => c.name);
}

export const KINEMATICS = ['positivesolution', 'inversesolution'];

/** Pick a linear step size on the page ("1 mm", "5 mm", "10 mm"). */
export async function pickLinear(page: Page, mm: 1 | 5 | 10): Promise<void> {
  await page.getByTestId('step-size-linear').getByRole('radio', { name: `${String(mm)} mm` }).click();
  await expect(page.getByTestId('step-size-linear')).toHaveAttribute('data-value', String(mm));
}

export async function pickFrame(page: Page, frame: 'Base' | 'Gripper'): Promise<void> {
  await page.getByTestId('step-frame').getByRole('radio', { name: frame }).click();
}

export const STEP_BUTTONS = ['x', 'y', 'z', 'rx', 'ry', 'rz'].flatMap((a) => [
  `step-${a}-minus`,
  `step-${a}-plus`,
]);
export const JOG_BUTTONS = JOINTS.flatMap((n) => [`jog-j${String(n)}-minus`, `jog-j${String(n)}-plus`]);
