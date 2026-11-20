import { expect, openLive, type SimServer } from './fixtures.ts';
import { enableArm, settleControl } from './helpers2.ts';
import { atRest } from './motion-helpers.ts';
import { slow } from './slow.ts';
import { readFileSync } from 'node:fs';
import { resolve } from 'node:path';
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

/**
 * Every command name the product may send in Phases 0 to 4, read from the product's own allow-lists
 * (`backend/robot/dashboard.py`: read-only, power, drag and Modbus; the motion port sends only
 * `ServoJ`, `backend/robot/motion.py`), lower case as the fake robot records them.
 */
export function allowedCommands(): { dashboard: Set<string>; motion: Set<string> } {
  const text = readFileSync(
    resolve(import.meta.dirname, '..', '..', 'backend', 'robot', 'dashboard.py'),
    'utf-8',
  );
  const dashboard = new Set<string>();
  for (const list of ['READ_ONLY_COMMANDS', 'POWER_COMMANDS', 'DRAG_COMMANDS', 'MODBUS_COMMANDS']) {
    const found = new RegExp(`${list}: Final\\[frozenset\\[str\\]\\] = frozenset\\(([\\s\\S]*?)\\)\\n`).exec(text);
    if (found?.[1] === undefined) throw new Error(`${list} not found in dashboard.py`);
    const listed = [...found[1].matchAll(/"([a-z0-9]+)"/g)].map((m) => m[1] as string);
    if (listed.length === 0) throw new Error(`${list} parsed empty`);
    for (const name of listed) dashboard.add(name);
  }
  return { dashboard, motion: new Set(['servoj']) };
}

/** Save `count` points through the API as the page's own client (which holds control): `P01`, `P02`, ... */
export async function createPointsByApi(page: Page, server: SimServer, count: number): Promise<void> {
  const clientId = await page.evaluate(() => sessionStorage.getItem('cr3-client-id'));
  if (clientId === null) throw new Error('the page has no client id');
  for (let i = 1; i <= count; i += 1) {
    const reply = await server.api('POST', '/robots/cr3/points', { name: `P${String(i).padStart(2, '0')}` }, clientId);
    expect(reply.status, `point ${String(i)}`).toBeLessThan(300);
  }
}
