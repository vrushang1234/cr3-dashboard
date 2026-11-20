import { useMemo } from 'react';
import type { EndEffectorState, RobotDescriptor, RobotState } from '../../api/types.ts';
import { useConnection, useRobot, useStale } from '../../live/hooks.ts';
import { useControlAccess } from '../control/access.ts';
import {
  HINT_MOTION,
  HINT_OPERATION,
  HINT_STALE,
  HINT_STOP_LATCHED,
  stateWords,
} from '../jog/text.ts';
import { HINT_NOT_AT_REST } from '../points/text.ts';
import {
  GRIPPER_CONNECTING,
  GRIPPER_HOMING,
  HINT_CONNECT_POWERED_OFF,
  HINT_CONNECT_STATE,
  HINT_GRIPPER_NOT_CONNECTED,
  HINT_GRIPPER_STATE,
  HINT_NOT_HOMED,
} from './text.ts';

/** The states in which `core.md` 7.3 accepts `gripper_home`, `gripper_move` and `gripper_set_force`. */
const COMMAND_STATES: readonly RobotState['state'][] = [
  'disabled',
  'enabled_unclaimed',
  'enabled_idle',
  'drag',
  'paused',
];
/** The states in which `core.md` 7.3 accepts `gripper_connect`. */
const CONNECT_STATES: readonly RobotState['state'][] = ['disabled', 'enabled_unclaimed'];

/** The gripper is shown stale when its newest poll is older than this (`M6` 11). */
export const STALE_AGE_MS = 2000;

/** The part of one robot's newest state the Gripper panel shows or decides on. */
export interface GripperView {
  state: RobotState['state'];
  latched: boolean;
  operation: boolean;
  motion: boolean;
  atRest: boolean;
  fresh: boolean;
  /** The gripper's state with `age_ms` reduced to whether it is stale. Null: none configured. */
  ee: (Omit<EndEffectorState, 'age_ms'> & { stale: boolean }) | null;
}

function viewKey(s: RobotState | null): string {
  if (s === null) return '';
  let ee: GripperView['ee'] = null;
  if (s.end_effector !== null) {
    const { age_ms: ageMs, ...rest } = s.end_effector;
    ee = { ...rest, stale: ageMs !== null && ageMs > STALE_AGE_MS };
  }
  return JSON.stringify({
    state: s.state,
    latched: s.control.stop.latched,
    operation: s.control.operation !== null,
    motion: s.control.motion !== null,
    atRest: s.control.at_rest,
    fresh: s.feedback?.fresh ?? false,
    ee,
  } satisfies GripperView);
}

/** The panel's view of the robot, re-rendered at most 5 times a second and only on change. */
export function useGripperView(robotId: string): GripperView | null {
  const key = useRobot(robotId, viewKey, 5);
  return useMemo(() => (key === '' ? null : (JSON.parse(key) as GripperView)), [key]);
}

export interface GripperAccess {
  /** Why the page may not ask for anything about the gripper (capability, lock, Stop, data). */
  blocked: string | null;
  /** Why Connect gripper is disabled. */
  connect: string | null;
  /** Why force, and the gate of the other controls, are disabled: not connected, busy, state. */
  command: string | null;
  /** Why Home is disabled: `command`, and the arm not at rest. */
  home: string | null;
  /** Why open, close and the slider are disabled: `command`, and not homed. */
  move: string | null;
}

/** Disabled with the reason, in every case in which `core.md` 7.3 would refuse the command. */
export function useGripperAccess(robot: RobotDescriptor, view: GripperView | null): GripperAccess {
  const access = useControlAccess(robot);
  const connection = useConnection();
  const stale = useStale(robot.id);
  const capability = robot.capabilities.find((c) => c.name === 'gripper');
  let blocked: string | null = null;
  if (!capability?.available) {
    blocked = capability?.message ?? '';
    if (blocked === '') blocked = 'Not available';
  } else if (connection.control !== 'open') blocked = 'Not connected to the dashboard server';
  else if (access.hint !== null) blocked = access.hint;
  else if (view === null || stale || !view.fresh) blocked = HINT_STALE;
  else if (view.latched) blocked = HINT_STOP_LATCHED;

  const ee = view?.ee ?? null;
  let common = blocked;
  if (common === null && view !== null) {
    if (view.operation) common = HINT_OPERATION;
    else if (view.motion) common = HINT_MOTION;
    else if (ee?.connecting === true) common = GRIPPER_CONNECTING;
    else if (ee?.homing === true) common = GRIPPER_HOMING;
  }

  let connect = common;
  if (connect === null && view !== null && !CONNECT_STATES.includes(view.state)) {
    connect = view.state === 'powered_off' ? HINT_CONNECT_POWERED_OFF : HINT_CONNECT_STATE;
  }

  let command = common;
  if (command === null && view !== null) {
    if (ee?.comms !== 'ok') command = HINT_GRIPPER_NOT_CONNECTED;
    else if (!COMMAND_STATES.includes(view.state)) {
      command = `The robot is ${stateWords(view.state)}. ${HINT_GRIPPER_STATE}`;
    }
  }
  const home = command ?? (view?.atRest === true ? null : HINT_NOT_AT_REST);
  const move = command ?? (ee?.homed === true ? null : HINT_NOT_HOMED);
  return { blocked, connect, command, home, move };
}
