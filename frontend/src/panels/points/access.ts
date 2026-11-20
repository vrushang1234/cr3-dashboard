import { useMemo } from 'react';
import type { RobotDescriptor, RobotState } from '../../api/types.ts';
import { useConnection, useRobot, useStale } from '../../live/hooks.ts';
import { useControlAccess } from '../control/access.ts';
import type { MotionAccess } from '../jog/access.ts';
import { HINT_LIMITS_NOT_CONFIGURED, HINT_STALE } from '../jog/text.ts';
import { HINT_NOT_AT_REST, HINT_POINTS_LIMITS_NOT_CONFIGURED } from './text.ts';

/** When the state becomes one of these the plan card is cleared (`M6` 10). */
export const CLEARING_STATES: readonly string[] = ['drag', 'stop_latched', 'error', 'disconnected'];

/**
 * The same and `disabled`, `external_control`, `paused` and `powered_off`: the automatic re-plan
 * after a short release is dropped (R4C-N3, RR-C-N13). Not dropped, each rightly:
 * `enabled_idle` is where the re-plan is asked; `streaming` and `queue_move` are the motion that
 * the re-plan waits to end; `enabled_unclaimed` and `powering_on` are passing states on the way to
 * `enabled_idle` that the operator did not end the go-to with (and `powering_on` ends in `disabled`,
 * which drops it); `not_in_tcp_mode` and `wrong_robot` are set-up faults in which no request is
 * made (the re-plan needs `enabled_idle`) and that say nothing about the operator's wish.
 */
export const DROP_CONTINUE_STATES: readonly string[] = [
  ...CLEARING_STATES,
  'disabled',
  'external_control',
  'paused',
  'powered_off',
];

/**
 * The tolerance under which the server's `frames_match` (`FRAME_TOL` in `backend/control/planner.py`)
 * takes two frame definitions as the same. The list of points is read again only when an active
 * frame moved by more than this since the last read.
 */
export const FRAME_MATCH_TOL = 0.001;

/** Whether two sets of active frames differ by more than the server's `frames_match` would allow. */
export function framesMoved(a: FramesSeen, b: FramesSeen): boolean {
  if (a.userIndex !== b.userIndex || a.toolIndex !== b.toolIndex) return true;
  const differ = (x: number[], y: number[]): boolean =>
    x.length !== y.length || x.some((v, i) => Math.abs(v - (y[i] ?? Infinity)) > FRAME_MATCH_TOL);
  return differ(a.userFrame, b.userFrame) || differ(a.toolFrame, b.toolFrame);
}

export interface FramesSeen {
  userIndex: number | null;
  toolIndex: number | null;
  userFrame: number[];
  toolFrame: number[];
}

/** The active frames of a view, or null while the robot has reported none. */
export function framesOf(view: PointsView | null): FramesSeen | null {
  if (view?.userIndex == null || view.userFrame === null || view.toolFrame === null) return null;
  return {
    userIndex: view.userIndex,
    toolIndex: view.toolIndex,
    userFrame: view.userFrame,
    toolFrame: view.toolFrame,
  };
}

/** The jog panel's access, with its one hint that names the jog panel's controls reworded. */
export function forPointsPanel(access: MotionAccess): MotionAccess {
  return access.blocked === HINT_LIMITS_NOT_CONFIGURED
    ? { ...access, blocked: HINT_POINTS_LIMITS_NOT_CONFIGURED }
    : access;
}

/** The part of one robot's newest state the Points panel shows or decides on. */
export interface PointsView {
  state: RobotState['state'];
  reason: string | null;
  atRest: boolean;
  fresh: boolean;
  /** The newest feedback shows drag mode on (the controller's drag flag). */
  dragFlag: boolean;
  joints: number[] | null;
  pose: number[] | null;
  userIndex: number | null;
  toolIndex: number | null;
  /** The active frames' definitions: the server's `frames_match` depends on them. */
  userFrame: number[] | null;
  toolFrame: number[] | null;
}

/**
 * Joints and pose are kept to 6 places, far finer than anything shown, so a value is formatted
 * from (practically) the number the controller reported and reads the same in every place.
 */
const round = (values: number[], places: number): number[] =>
  values.map((v) => Math.round(v * 10 ** places) / 10 ** places);

function viewKey(s: RobotState | null): string {
  if (s === null) return '';
  const f = s.feedback;
  return JSON.stringify({
    state: s.state,
    reason: s.reason,
    atRest: s.control.at_rest,
    fresh: f?.fresh ?? false,
    dragFlag: f?.flags.drag ?? false,
    joints: f === null ? null : round(f.joints_deg, 6),
    pose: f === null ? null : round(f.tcp_pose, 6),
    userIndex: f?.user_index ?? null,
    toolIndex: f?.tool_index ?? null,
    userFrame: f === null ? null : round(f.user_frame, 6),
    toolFrame: f === null ? null : round(f.tool_frame, 6),
  } satisfies PointsView);
}

/** The panel's view of the robot, re-rendered at most 5 times a second and only on change. */
export function usePointsView(robotId: string): PointsView | null {
  const key = useRobot(robotId, viewKey, 5);
  return useMemo(() => (key === '' ? null : (JSON.parse(key) as PointsView)), [key]);
}

export interface PointsAccess {
  /**
   * Why the controls that need the lock and fresh data are disabled (save, rename, re-teach,
   * delete, check a path): capability, connection, lock, stale data. Null when none applies.
   */
  blocked: string | null;
  /** Why saving or re-teaching is disabled although `blocked` is null: the arm is not at rest. */
  notAtRest: string | null;
  youHold: boolean;
}

/** Saving, renaming, re-teaching and deleting need the lock and fresh data, not an enabled arm. */
export function usePointsAccess(robot: RobotDescriptor, view: PointsView | null): PointsAccess {
  const access = useControlAccess(robot);
  const connection = useConnection();
  const stale = useStale(robot.id);
  const capability = robot.capabilities.find((c) => c.name === 'points');
  let blocked: string | null = null;
  if (!capability?.available) {
    blocked = capability?.message ?? '';
    if (blocked === '') blocked = 'Not available';
  } else if (connection.control !== 'open') blocked = 'Not connected to the dashboard server';
  else if (access.hint !== null) blocked = access.hint;
  else if (view === null || stale || !view.fresh) blocked = HINT_STALE;
  const notAtRest = blocked === null && view?.atRest !== true ? HINT_NOT_AT_REST : null;
  return { blocked, notAtRest, youHold: access.youHold };
}
