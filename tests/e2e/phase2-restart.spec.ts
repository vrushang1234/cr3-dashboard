import { type ChildProcess, spawn } from 'node:child_process';
import { mkdirSync, mkdtempSync, rmSync, writeFileSync } from 'node:fs';
import { tmpdir } from 'node:os';
import { join, resolve } from 'node:path';
import { expect, openLive, pickPort, SimServer, test } from './fixtures.ts';
import { stateOf } from './helpers2.ts';

const ROOT = resolve(import.meta.dirname, '..', '..');
const PYTHON = process.env['CR3_PYTHON'] ?? 'python';

/**
 * E28 needs a robot that outlives the server. With --sim the fake robot is the server's child
 * and dies with it, so here the fake robot is started on its own (`python -m backend.sim`,
 * enabled) and the server is started without --sim against its ports, with a phase-lock record
 * (level 1) written for it as a fixture. The server is killed and started again.
 */
test('E28 server killed and restarted while enabled', async ({ page }) => {
  const dir = mkdtempSync(join(tmpdir(), 'cr3-e2e-restart-'));
  let fake: ChildProcess | null = null;
  let server: SimServer | null = null;
  try {
    fake = spawn(
      PYTHON,
      ['-m', 'backend.sim', '--control-stdin', '--initial-enabled', '--dashboard-port', '0',
        '--motion-port', '0', '--feedback-port', '0'],
      { cwd: ROOT, stdio: ['pipe', 'pipe', 'inherit'] },
    );
    const first = await new Promise<string>((resolveLine, reject) => {
      let buffer = '';
      fake?.stdout?.on('data', (chunk: Buffer) => {
        buffer += chunk.toString('utf-8');
        const end = buffer.indexOf('\n');
        if (end >= 0) resolveLine(buffer.slice(0, end));
      });
      fake?.once('exit', () => {
        reject(new Error('the fake robot exited'));
      });
    });
    const ports = JSON.parse(first) as {
      host: string;
      dashboard_port: number;
      motion_port: number;
      feedback_port: number;
    };
    const config = {
      config_version: 1,
      server: { host: '127.0.0.1', port: 8200, idle_disable_s: 600 },
      limits: { joint_speed_cap_deg_s: 18.0, tool_speed_cap_mm_s: 250.0 },
      robots: [
        {
          id: 'cr3',
          name: 'CR3',
          driver: 'dobot_cr_v3',
          model: 'CR3',
          address: {
            host: ports.host,
            dashboard_port: ports.dashboard_port,
            motion_port: ports.motion_port,
            feedback_port: ports.feedback_port,
          },
          joint_limits_deg: null,
          payload: { mass_kg: 1.3, center_mm: [0.0, 0.0, 60.0] },
          end_effector: { driver: 'dh_ag145' },
        },
      ],
    };
    const configPath = join(dir, 'config.yaml');
    writeFileSync(configPath, JSON.stringify(config), { encoding: 'utf-8' });
    const dataDir = join(dir, 'data');
    mkdirSync(join(dataDir, 'state'), { recursive: true });
    const now = '2026-11-17T00:00:00Z';
    writeFileSync(
      join(dataDir, 'state', 'phase-lock.json'),
      JSON.stringify({
        format_version: 1,
        robots: [
          {
            robot_id: 'cr3',
            host: ports.host,
            passed: 1,
            history: [0, 1].map((phase) => ({
              action: 'pass',
              phase,
              utc: now,
              server_version: '0.1.0',
              note: 'e2e fixture',
            })),
          },
        ],
      }),
      { encoding: 'utf-8' },
    );

    server = new SimServer(await pickPort(), dataDir, configPath, false);
    await server.start();
    await openLive(page, server);
    // The robot is enabled but this server did not enable it.
    await expect(stateOf(page)).toHaveAttribute('data-state', 'enabled_unclaimed', {
      timeout: 10_000,
    });

    await server.kill();
    await server.start();
    await page.reload();
    await expect(page.getByTestId('app')).toHaveAttribute('data-phase', 'live', { timeout: 15_000 });
    await expect(stateOf(page)).toHaveAttribute('data-state', 'enabled_unclaimed', {
      timeout: 10_000,
    });
    // The page asks for Enable: the button is offered and nothing was enabled or disabled for us.
    await expect(page.getByTestId('enable')).toBeEnabled();
    await expect(page.getByTestId('topbar-message')).not.toHaveText('');
  } finally {
    await server?.stop();
    if (fake !== null) {
      fake.stdin?.end();
      const child = fake;
      await new Promise<void>((r) => {
        if (child.exitCode !== null) r();
        else child.once('exit', () => r());
        setTimeout(() => {
          child.kill('SIGKILL');
          r();
        }, 3_000);
      });
    }
    rmSync(dir, { recursive: true, force: true });
  }
});
