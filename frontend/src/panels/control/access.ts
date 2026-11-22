import { useMemo } from 'react';
import type { CapabilityStatus, RobotDescriptor, RobotState } from '../../api/types.ts';
import { useConnection, useControl, useRobot } from '../../live/hooks.ts';
import { HINT_OTHER_TAB, HINT_SETTING_UP } from './text.ts';

export function powerCapability(robot: RobotDescriptor): CapabilityStatus | undefined {
  return robot.capabilities.find((c) => c.name === 'power');
}

/** Whether the robot has Phase 2 controls at all (`api.md` 8: nothing is shown otherwise). */
export function hasPower(robot: RobotDescriptor): boolean {
  return powerCapability(robot)?.implemented === true;
}

/**
 * Whether the dashboard has command of the robot: `power` is available (implemented and granted).
 * Only such a robot has a Stop latch (BOARD.md ruling 167), so only for it does the page draw the
 * Stop status, Clear Stop and the E-stop instruction, and only it is stopped by the Stop button.
 */
export function powerAvailable(robot: RobotDescriptor): boolean {
  return powerCapability(robot)?.available === true;
}

/** The part of one robot's state the control panel and its banners depend on. */
export interface ControlSummary {
  state: RobotState['state'];
  latched: boolean;
  phase: NonNullable<RobotState['control']['stop']['phase']> | null;
  cause: string | null;
  externalLatched: boolean;
  externalReason: string | null;
  speedFraction: number;
  operation: RobotState['control']['operation'];
}

/** Selects the summary as a string, so a 10 Hz stream re-renders only when it changes. */
function summaryKey(s: RobotState | null): string {
  if (s === null) return '';
  const c = s.control;
  return JSON.stringify({
    state: s.state,
    latched: c.stop.latched,
    phase: c.stop.phase,
    cause: c.stop.cause,
    externalLatched: c.external_latched,
    externalReason: c.external_reason,
    speedFraction: c.speed_fraction,
    operation: c.operation,
  });
}

export function useControlSummary(robotId: string): ControlSummary | null {
  const key = useRobot(robotId, summaryKey, 5);
  return useMemo(() => (key === '' ? null : (JSON.parse(key) as ControlSummary)), [key]);
}

export interface ControlAccess {
  /** This tab holds the lock and its control socket is open. */
  youHold: boolean;
  /**
   * The lock is this tab's but not usable yet. The server gives a lock's holder id only to the
   * holder (never to another client), so a non-null id on a lock this tab does not hold means
   * "this tab's, still being set up".
   */
  settingUp: boolean;
  /** Nobody holds the lock. */
  free: boolean;
  /** Why lock-requiring controls are disabled, or null when they are not. */
  hint: string | null;
  /** The server's message for the last refused lock request of this tab, or null. */
  lockMessage: string | null;
  holderLabel: string | null;
  socketOpen: boolean;
  available: boolean;
}

export function useControlAccess(robot: RobotDescriptor): ControlAccess {
  const control = useControl(robot.id);
  const connection = useConnection();
  const power = powerCapability(robot);
  const available = power?.available === true;
  const socketOpen = connection.control === 'open';
  const youHold = socketOpen && available && control?.youHold === true;
  const free = control?.lock.holder_label == null;
  const settingUp = socketOpen && available && !youHold && control?.lock.holder_client_id != null;
  let hint: string | null = null;
  if (!available) hint = power?.message ?? 'Not available';
  else if (!socketOpen) hint = 'Not connected to the dashboard server';
  else if (settingUp) hint = HINT_SETTING_UP;
  else if (!youHold) hint = free ? 'Nobody has control: take control first' : HINT_OTHER_TAB;
  return {
    youHold,
    settingUp,
    free,
    hint,
    lockMessage: control?.code != null ? control.message : null,
    holderLabel: control?.lock.holder_label ?? null,
    socketOpen,
    available,
  };
}
