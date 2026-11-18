import { dataValue, expect, openLive, test } from './fixtures.ts';

test.use({ serverConfig: 'config-two.yaml' });

interface RecordingList {
  active: { name: string; robot_id: string } | null;
  items: { name: string; robot_id: string; status: string }[];
}

async function recordings(
  server: { api: (m: string, p: string) => Promise<{ status: number; body: unknown }> },
  robot: string,
): Promise<RecordingList> {
  const reply = await server.api('GET', `/robots/${robot}/recordings`);
  expect(reply.status).toBe(200);
  return reply.body as RecordingList;
}

test('E17 two robots: selector, values and recordings', async ({ page, server }) => {
  await server.sim('set_joints', { joints_deg: [10, 20, 30, 40, 50, 60] }, 'cr3');
  await server.sim('set_joints', { joints_deg: [-10, -20, -30, -40, -50, -60] }, 'cr3b');
  await openLive(page, server);
  const select = page.getByTestId('robot-select');
  await expect(select).toBeVisible();
  const choose = async (id: string): Promise<void> => {
    await select.locator('select').selectOption(id);
  };

  // Switching shows the other robot's values.
  await choose('cr3');
  await expect.poll(() => dataValue(page, 'joint-1-angle')).toBeCloseTo(10, 1);
  await expect.poll(() => dataValue(page, 'joint-6-angle')).toBeCloseTo(60, 1);
  await choose('cr3b');
  await expect.poll(() => dataValue(page, 'joint-1-angle')).toBeCloseTo(-10, 1);
  await expect.poll(() => dataValue(page, 'joint-6-angle')).toBeCloseTo(-60, 1);

  // Each robot records independently.
  await choose('cr3');
  await page.getByTestId('record-label').fill('left');
  await page.getByTestId('record-start').click();
  await expect(page.getByTestId('record-status')).toHaveAttribute('data-status', 'recording');
  await choose('cr3b');
  await expect(page.getByTestId('record-status')).toHaveAttribute('data-status', 'idle');
  await page.getByTestId('record-label').fill('right');
  await page.getByTestId('record-start').click();
  await expect(page.getByTestId('record-status')).toHaveAttribute('data-status', 'recording');
  await expect(page.getByTestId('record-path')).toContainText('right');
  expect((await recordings(server, 'cr3')).active?.name).toContain('left');
  expect((await recordings(server, 'cr3b')).active?.name).toContain('right');

  await page.getByTestId('record-stop').click();
  await expect(page.getByTestId('record-status')).toHaveAttribute('data-status', 'idle');
  expect((await recordings(server, 'cr3b')).active).toBeNull();
  expect((await recordings(server, 'cr3')).active?.name).toContain('left');

  await choose('cr3');
  await expect(page.getByTestId('record-status')).toHaveAttribute('data-status', 'recording');
  await expect(page.getByTestId('record-path')).toContainText('left');
  await page.getByTestId('record-stop').click();
  await expect(page.getByTestId('record-status')).toHaveAttribute('data-status', 'idle');

  const left = await recordings(server, 'cr3');
  const right = await recordings(server, 'cr3b');
  expect(left.items.map((i) => i.name)).toHaveLength(1);
  expect(right.items.map((i) => i.name)).toHaveLength(1);
  expect(left.items[0]?.robot_id).toBe('cr3');
  expect(right.items[0]?.robot_id).toBe('cr3b');
  expect(left.items[0]?.name).not.toBe(right.items[0]?.name);
});
