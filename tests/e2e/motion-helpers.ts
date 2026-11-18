import { expect, openLive, type SimServer, type Watch } from './fixtures.ts';
import type { Page } from '@playwright/test';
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

/** Press and hold a button with the real mouse (a trusted pointer press); waits until it is enabled. */
export async function press(page: Page, testId: string, requireEnabled = true): Promise<void> {
  const button = page.getByTestId(testId);
  await button.scrollIntoViewIfNeeded();
  // A person presses a button that is enabled; a disabled one would take no press at all.
  if (requireEnabled) await expect(button).toBeEnabled();
  const box = await button.boundingBox();
  if (box === null) throw new Error(`${testId} has no box`);
  await page.mouse.move(box.x + box.width / 2, box.y + box.height / 2);
  await page.mouse.down();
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
