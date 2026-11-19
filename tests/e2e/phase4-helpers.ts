import { expect, openLive, type SimServer } from './fixtures.ts';
import { enableArm, settleControl } from './helpers2.ts';
import { atRest } from './motion-helpers.ts';
import { slow } from './slow.ts';
import type { Locator, Page, TestInfo } from '@playwright/test';

/** Helpers shared by the Phase 4 browser tests (Points, go-to, drag mode, Gripper). Additive only. */

/** Two arm positions away from the singularities, inside the limits of `config-motion.yaml`. */
export const POSE_A = [10, -20, 60, 5, 45, 0];
export const POSE_B = [30, -10, 50, 15, 40, 10];

/** Where screenshots of the panels go: the suite's own output directory (not committed). */
export async function shot(page: Page, testInfo: TestInfo, name: string): Promise<string> {
  const path = testInfo.outputPath(`${name}.png`);
  // The panel itself (the page scrolls inside its own container, so a full-page shot is useless);
  // a dialog is shown by the window.
  if (/dialog/.test(name)) await page.screenshot({ path });
  else {
    const id = name.startsWith('gripper') ? 'panel-gripper' : 'panel-points';
    await page.getByTestId(id).screenshot({ path });
  }
  return path;
}

/** The confirm button of the open dialog. */
export function dialogButton(page: Page, name: string | RegExp): Locator {
  return page.getByTestId('confirm-dialog').getByRole('button', { name });
}

export async function savePoint(page: Page, name: string): Promise<void> {
  await page.getByTestId('point-name').fill(name);
  await expect(page.getByTestId('point-save')).toBeEnabled();
  await page.getByTestId('point-save').click();
  await expect(page.getByTestId('confirm-point-save')).toBeVisible();
  await dialogButton(page, 'Save point').click();
  await expect(pointRow(page, name)).toBeVisible();
}

export function pointRow(page: Page, name: string): Locator {
  return page.getByTestId('point-item').filter({ has: page.getByTestId('point-item-name').getByText(name, { exact: true }) });
}

/** Place the arm, with nothing counting as motion from outside, wait until the fake robot reports it. */
export async function placeArm(server: SimServer, joints_deg: number[]): Promise<void> {
  await server.sim('set_joints', { joints_deg });
  await atRest(server);
}

/** Open the page, wait for the points panel to be live and the list loaded. */
export async function openPoints(page: Page, server: SimServer): Promise<void> {
  await openLive(page, server);
  await settleControl(page);
  await page.getByTestId('panel-points').scrollIntoViewIfNeeded();
  await expect(page.getByTestId('panel-points')).toBeVisible();
}

/** Two points A and B saved from the page (arm placed at each in turn), the arm left at B and enabled. */
export async function twoPointsAndEnable(page: Page, server: SimServer): Promise<void> {
  await placeArm(server, POSE_A);
  await openPoints(page, server);
  await expect(page.getByTestId('point-save')).toBeDisabled(); // empty name
  await savePoint(page, 'A');
  await placeArm(server, POSE_B);
  await expect(page.getByTestId('point-save')).toBeDisabled();
  await savePoint(page, 'B');
  await enableArm(page);
}

/** Hold the pointer on a button without releasing (real mouse). */
export async function pressButton(page: Page, testId: string): Promise<void> {
  const button = page.getByTestId(testId);
  await button.scrollIntoViewIfNeeded();
  await expect(button).toBeEnabled();
  const box = await button.boundingBox();
  if (box === null) throw new Error(`${testId} has no box`);
  await page.mouse.move(box.x + box.width / 2, box.y + box.height / 2);
  await page.mouse.down();
}

/** Largest joint difference between the arm and a pose. */
export function distance(a: number[], b: number[]): number {
  return Math.max(...a.map((v, i) => Math.abs(v - (b[i] as number))));
}

/** The command names received, lower case, of the fake robot, optionally only those of one port. */
export async function names(server: SimServer, port?: string): Promise<string[]> {
  return (await server.received())
    .filter((c) => port === undefined || c.port === port)
    .map((c) => c.name);
}

export { slow };
