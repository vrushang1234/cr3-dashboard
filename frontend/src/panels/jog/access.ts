import { useMemo } from 'react';
import type { CapabilityStatus, RobotDescriptor, RobotState } from '../../api/types.ts';
import { useConnection, useRobot, useStale } from '../../live/hooks.ts';
import { useControlAccess } from '../control/access.ts';
import {
  HINT_LIMITS_NOT_CONFIGURED,
  HINT_MOTION,
  HINT_NOT_ENABLED_HERE,
  HINT_OPERATION,
  HINT_STALE,
  HINT_STOP_LATCHED,
  stateWords,
} from './text.ts';

export type MotionCapabilityName = 'jog' | 'step' | 'goto' | 'drag';

export function motionCapability(
  robot: RobotDescriptor,
  name: MotionCapabilityName,
): CapabilityStatus | undefined {
  return robot.capabilities.find((c) => c.name === name);
}

/** The Points panel is shown when `points` is implemented (`api.md` 8). */
export function hasPoints(robot: RobotDescriptor): boolean {
  return robot.capabilities.some((c) => c.name === 'points' && c.implemented);
}

/** Whether a capability is implemented at all (its controls are shown, `api.md` 8). */
export function isImplemented(robot: RobotDescriptor, name: MotionCapabilityName): boolean {
  return motionCapability(robot, name)?.implemented === true;
}

/** The panel is shown when jog or step is implemented (`M5` 8). */
export function hasJog(robot: RobotDescriptor): boolean {
  return (
    motionCapability(robot, 'jog')?.implemented === true ||
    motionCapability(robot, 'step')?.implemented === true
  );
}

interface JogSummary {
  state: RobotState['state'];
  latched: boolean;
  sessionEnabled: boolean;
  motion: boolean;
  operation: boolean;
  atRest: boolean;
}

function summaryKey(s: RobotState | null): string {
  if (s === null) return '';
  return JSON.stringify({
    state: s.state,
    latched: s.control.stop.latched,
    sessionEnabled: s.control.session_enabled,
    motion: s.control.motion !== null,
    operation: s.control.operation !== null,
    atRest: s.control.at_rest,
  } satisfies JogSummary);
}

export interface MotionAccess {
  /**
   * Why a control is disabled whatever the arm is doing: capability, lock, connection, Stop,
   * session, limits, stale data. Null when none applies. A control that is itself running keeps
   * running only while this stays null.
   */
  blocked: string | null;
  /** Why a control that is not running may not start: another motion or operation, or the state. */
  busy: string | null;
  /** The robot state, or null before the first one. */
  state: RobotState['state'] | null;
  youHold: boolean;
  /** An operation (enable, drag start, ...) is pending. */
  operation: boolean;
  /** A motion is running. */
  motion: boolean;
  /** The newest state says the arm is at rest. */
  atRest: boolean;
}

/**
 * The rules of `M5` 8 for one capability (`jog`, `step`, `goto` or `drag`): every control is disabled, with the
 * reason shown, whenever the server would refuse. The server remains the authority.
 */
export function useMotionAccess(robot: RobotDescriptor, name: MotionCapabilityName): MotionAccess {
  const access = useControlAccess(robot);
  const connection = useConnection();
  const stale = useStale(robot.id);
  const key = useRobot(robot.id, summaryKey, 30);
  const summary = useMemo(() => (key === '' ? null : (JSON.parse(key) as JogSummary)), [key]);
  const capability = motionCapability(robot, name);

  let blocked: string | null = null;
  if (!capability?.available) {
    blocked = capability?.message ?? '';
    if (blocked === '') blocked = 'Not available';
  } else if (connection.control !== 'open') blocked = 'Not connected to the dashboard server';
  else if (access.hint !== null) blocked = access.hint;
  else if (summary === null || stale) blocked = HINT_STALE;
  else if (summary.latched) blocked = HINT_STOP_LATCHED;
  else if (!summary.sessionEnabled) blocked = HINT_NOT_ENABLED_HERE;
  else if (robot.joints.some((j) => !j.limits_configured)) blocked = HINT_LIMITS_NOT_CONFIGURED;

  let busy: string | null = null;
  if (summary !== null) {
    if (summary.operation) busy = HINT_OPERATION;
    else if (summary.motion) busy = HINT_MOTION;
    else if (summary.state !== 'enabled_idle') {
      busy = `The robot is ${stateWords(summary.state)}. Moving needs it enabled and idle.`;
    }
  }
  return {
    blocked,
    busy,
    state: summary?.state ?? null,
    youHold: access.youHold,
    operation: summary?.operation ?? false,
    motion: summary?.motion ?? false,
    atRest: summary?.atRest ?? false,
  };
}
