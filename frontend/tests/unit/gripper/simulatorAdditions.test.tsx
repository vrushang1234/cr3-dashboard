/** The Simulator panel's Phase 4 additions (`M6` 11): each sends one fake-robot operation. */
import { act, fireEvent, render, screen, within } from '@testing-library/react';
import { describe, expect, it } from 'vitest';
import type { ApiClient } from '../../../src/api/client.ts';
import type { RobotDescriptor } from '../../../src/api/types.ts';
import { ApiProvider, LiveStoreProvider } from '../../../src/live/hooks.ts';
import { SimulatorPanel } from '../../../src/panels/simulator/SimulatorPanel.tsx';
import { FakeLiveStore } from '../live/fakeStore.ts';
import { bootstrap, robotDescriptor } from '../live/fixtures.ts';

type Cap = RobotDescriptor['capabilities'][number];
const cap = (name: Cap['name'], phase: number): Cap => ({
  name,
  phase,
  implemented: true,
  unlocked: true,
  available: true,
  reason: null,
  message: '',
});

interface Sent {
  path: string;
  body: { op: string; args: Record<string, unknown> };
}

async function mount(withGripper: boolean): Promise<Sent[]> {
  const base = robotDescriptor('cr3', 6);
  const robot: RobotDescriptor = {
    ...base,
    capabilities: [cap('monitor', 1), cap('power', 2), cap('points', 4), cap('gripper', 4)],
    end_effector: withGripper
      ? {
          driver: 'dh_ag145',
          kind: 'gripper',
          name: 'g',
          features: [],
          opening_min_permille: 0,
          opening_max_permille: 1000,
          force_min_percent: 20,
          force_max_percent: 100,
        }
      : null,
  };
  const sent: Sent[] = [];
  const api: ApiClient = {
    clientId: 'c',
    buildId: 'b',
    token: 't',
    get: () => Promise.reject(new Error('no get')),
    send: <T,>(_method: string, path: string, body?: unknown) => {
      sent.push({ path, body: body as Sent['body'] });
      return Promise.resolve({ ok: true, error: null, result: null } as T);
    },
  };
  render(
    <ApiProvider api={api}>
      <LiveStoreProvider store={new FakeLiveStore(bootstrap([robot]))}>
        <SimulatorPanel robot={robot} />
      </LiveStoreProvider>
    </ApiProvider>,
  );
  await act(async () => {
    await Promise.resolve();
  });
  return sent;
}

const flush = async (): Promise<void> => {
  await act(async () => {
    await Promise.resolve();
  });
};

describe('the simulator additions of Phase 4', () => {
  it('shows the gripper controls only with an end effector', async () => {
    await mount(false);
    expect(screen.queryByTestId('sim-gripper-object')).toBeNull();
    expect(screen.queryByTestId('sim-gripper-reset')).toBeNull();
    expect(screen.getByTestId('sim-hand-move')).toBeTruthy();
  });

  it('places and removes an object, and power-cycles the gripper', async () => {
    const sent = await mount(true);
    fireEvent.change(screen.getByTestId('sim-gripper-width'), { target: { value: '350' } });
    fireEvent.click(screen.getByTestId('sim-gripper-object'));
    await flush();
    fireEvent.click(screen.getByTestId('sim-gripper-remove'));
    await flush();
    fireEvent.click(screen.getByTestId('sim-gripper-reset'));
    await flush();
    expect(sent.map((s) => s.body)).toEqual([
      { op: 'set_gripper_object', args: { width_permille: 350 } },
      { op: 'set_gripper_object', args: { width_permille: null } },
      { op: 'reset_gripper', args: {} },
    ]);
  });

  it('does not place an object for a width that is not a number', async () => {
    const sent = await mount(true);
    fireEvent.change(screen.getByTestId('sim-gripper-width'), { target: { value: 'wide' } });
    expect(screen.getByTestId('sim-gripper-object')).toHaveProperty('disabled', true);
    expect(sent).toEqual([]);
  });

  it('switches the gripper silent fault', async () => {
    const sent = await mount(true);
    fireEvent.click(within(screen.getByTestId('sim-gripper-silent')).getByRole('switch'));
    await flush();
    fireEvent.click(within(screen.getByTestId('sim-gripper-silent')).getByRole('switch'));
    await flush();
    expect(sent.map((s) => s.body.args)).toEqual([
      { name: 'gripper_silent', value: 'error' },
      { name: 'gripper_silent', value: 'off' },
    ]);
  });

  it('drifts the arm slowly or fast, and stops it', async () => {
    const sent = await mount(true);
    fireEvent.click(within(screen.getByTestId('sim-hand-move')).getByRole('switch'));
    await flush();
    fireEvent.click(within(screen.getByTestId('sim-hand-fast')).getByRole('switch'));
    await flush();
    fireEvent.click(within(screen.getByTestId('sim-hand-fast')).getByRole('switch'));
    await flush();
    const speeds = sent.map((s) => (s.body.args.speeds_deg_s as number[])[0]);
    expect(sent.every((s) => s.body.op === 'set_joint_speeds')).toBe(true);
    expect(speeds[0]).toBeGreaterThan(0);
    expect(speeds[1]).toBeGreaterThan(speeds[0] ?? 0);
    expect(speeds[2]).toBe(0);
  });

  it('changes the active tool frame and changes it back', async () => {
    const sent = await mount(true);
    fireEvent.click(within(screen.getByTestId('sim-frame-change')).getByRole('switch'));
    await flush();
    fireEvent.click(within(screen.getByTestId('sim-frame-change')).getByRole('switch'));
    await flush();
    expect(sent.map((s) => s.body)).toEqual([
      { op: 'select_frames', args: { user_index: 0, tool_index: 1 } },
      { op: 'select_frames', args: { user_index: 0, tool_index: 0 } },
    ]);
  });
});
