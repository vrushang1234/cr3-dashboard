/** Operator wording for the Phase 2 codes and causes. Logic never depends on these strings. */
import type { OperationInfo } from '../../api/types.ts';

export const STOP_UNCONFIRMED_TEXT =
  'The server did not confirm Stop. Use the emergency stop button.';

/** Full-screen text for the stop phase `estop_required` (`motion.md` 12). */
export const ESTOP_TEXT =
  "The arm has not stopped. Press the emergency stop button now. The dashboard's Stop did not stop it.";

/** The lock is this tab's, but the server does not accept its requests yet (time sync). */
export const HINT_SETTING_UP = 'Control is being set up for this tab.';

export const HINT_OTHER_TAB = 'Another tab has control';

export const STOP_PHASE_WORDS: Record<string, string> = {
  planned_stop: 'Stopping the arm',
  reset_robot: 'Sent a reset to the robot',
  disable_robot: 'Sent a disable to the robot',
  estop_required: 'The arm has not stopped: press the emergency stop button',
  at_rest: 'The arm is at rest',
};

/**
 * Every fault the server can name for a motion (the `fault` of a motion record, and the cause of
 * the Stop it sets): `backend/control/loop.py` `_fault` and `_refuse` calls, the names in
 * `_GATE_LATCH_CAUSE`, and `backend/core/robot_core.py` (`not_settled`, `orientation_check`,
 * `internal` from the supervisor's check of the motion loop (BOARD.md ruling 89), the causes
 * of a stream the core ended, `_STREAM_END_WORDS`: `alarm`, `dashboard_down`, and
 * `halt_failed`, a take-over's or the shutdown's halt that did not stop the arm, rulings 100 N3,
 * 101 N7 and 105, `_STOP_FAULT_WORDS`).
 * Short fragments saying what happened. `tests/unit/control/faultWords.test.ts` keeps its own
 * copy of the list of codes: change both together.
 */
export const MOTION_FAULT_WORDS = {
  tracking_error: 'the arm did not follow its commanded path',
  stalled: 'the arm stalled',
  stale_feedback: 'the robot stopped reporting during motion',
  gate_failed: "the robot's state stopped allowing motion",
  guard_violation: 'a limit was about to be crossed',
  tool_speed: 'the tool speed went above its cap',
  servoj_rejected: 'the robot refused a motion command',
  loop_stalled: 'the motion loop paused for too long',
  not_settled: 'the arm was still moving after the motion ended',
  stop_overrun: 'the arm took too long to stop',
  generator_error: 'an internal error in the motion calculation',
  motion_link_lost: 'the connection used for motion commands was lost',
  orientation_check: 'the orientation the move relied on is no longer verified',
  arm_moved: 'the arm was not where the move was planned to start',
  motion_active: 'another motion was already running',
  aborted: 'the motion was cancelled',
  session: 'this dashboard session was no longer enabled',
  alarm: 'the robot has an alarm',
  dashboard_down: 'the dashboard link to the robot was lost',
  latched: 'Stop was already set',
  internal: 'an internal error in the server ended the motion',
  halt_failed: 'the arm did not stop when the dashboard asked it to',
} satisfies Record<string, string>;

/**
 * Fragments that follow "Stop is set because": every cause of a Stop. A Stop's cause is
 * `operator` or the name of a fault that sets it (`backend/safety/stop.py`, `robot_core.py`),
 * including the causes of a stream the core ended (BOARD.md ruling 73).
 */
export const STOP_CAUSE_WORDS: Record<string, string> = {
  operator: 'Stop was pressed',
  tracking_error: MOTION_FAULT_WORDS.tracking_error,
  stalled: MOTION_FAULT_WORDS.stalled,
  stale_feedback: MOTION_FAULT_WORDS.stale_feedback,
  gate_failed: MOTION_FAULT_WORDS.gate_failed,
  guard_violation: MOTION_FAULT_WORDS.guard_violation,
  tool_speed: MOTION_FAULT_WORDS.tool_speed,
  servoj_rejected: MOTION_FAULT_WORDS.servoj_rejected,
  loop_stalled: MOTION_FAULT_WORDS.loop_stalled,
  not_settled: MOTION_FAULT_WORDS.not_settled,
  stop_overrun: MOTION_FAULT_WORDS.stop_overrun,
  generator_error: MOTION_FAULT_WORDS.generator_error,
  motion_link_lost: MOTION_FAULT_WORDS.motion_link_lost,
  orientation_check: MOTION_FAULT_WORDS.orientation_check,
  alarm: MOTION_FAULT_WORDS.alarm,
  dashboard_down: MOTION_FAULT_WORDS.dashboard_down,
  halt_failed: MOTION_FAULT_WORDS.halt_failed,
  internal: MOTION_FAULT_WORDS.internal,
  drag_speed: 'the arm was moved by hand faster than drag mode allows',
  drag_stop_failed: 'drag mode did not turn off when the dashboard asked',
};

export const EXTERNAL_REASON_WORDS: Record<string, string> = {
  disabled_elsewhere: 'it was disabled from somewhere else',
  speed_ratio_changed: 'its robot speed ratio was changed from somewhere else',
  drag_started_during_session: 'drag mode was started from somewhere else',
  moved_during_session: 'the arm was moved from somewhere else',
  mode_brake_open_during_session: 'a brake was opened from somewhere else',
  mode_recording_during_session: 'trajectory recording was started from somewhere else',
  mode_jog_during_session: 'the arm was jogged from somewhere else',
  drag_started_elsewhere: 'drag mode was started from somewhere else',
  moved_elsewhere: 'the arm was moved from somewhere else',
};

export const OPERATION_WORDS: Record<OperationInfo['kind'], string> = {
  power_on: 'Powering on',
  enable: 'Enabling',
  disable: 'Disabling',
  clear_error: 'Clearing errors',
  clear_stop: 'Clearing Stop',
  drag_start: 'Starting drag mode',
  drag_stop: 'Stopping drag mode',
};

export const OPERATION_NAMES: Record<OperationInfo['kind'], string> = {
  power_on: 'Power on',
  enable: 'Enable',
  disable: 'Disable',
  clear_error: 'Clear errors',
  clear_stop: 'Clear Stop',
  drag_start: 'Drag start',
  drag_stop: 'Drag stop',
};

const CODE_WORDS: Record<string, string> = {
  timeout: 'the robot did not confirm in time',
  rejected: 'the robot rejected the command',
  link_lost: 'the connection to the robot was lost',
  alarm: 'the robot has an alarm',
  stopped: 'Stop was pressed',
  not_lock_holder: 'another tab has control',
  lock_held: 'another tab has control',
  halt_failed: 'the arm did not stop for the take-over',
  phase_locked: 'this function is locked until the previous phase has passed on this robot',
  state_refused: 'the robot is in a state that does not allow it',
  busy: 'another operation is still running',
  dashboard_down: 'the dashboard link to the robot is down',
  feedback_not_fresh: 'the robot is not reporting fresh data',
  not_at_rest: 'the arm is not at rest',
  not_latched: 'Stop is not set',
  stop_in_progress: 'the arm is still stopping',
  not_external: 'nothing needs acknowledging',
  confirmation_void: 'the confirmation is no longer valid',
  not_synced: 'this tab has not synchronised its clock with the server yet',
  internal: 'an unexpected error in the server',
  at_limit: 'a joint is outside its limit margin',
  limits_not_configured: 'the joint limits are not configured',
  plan_void: 'the plan is no longer valid',
  no_end_effector: 'this robot has no gripper configured',
  end_effector_down: 'the gripper is not connected',
  not_homed: 'the gripper has not been homed',
};

/** A failure code, in words. Unknown codes fall back to the code with spaces. */
export function codeWords(code: string | null): string {
  if (code === null) return '';
  return CODE_WORDS[code] ?? code.replace(/_/g, ' ');
}

export function causeWords(cause: string | null): string {
  if (cause === null) return '';
  return STOP_CAUSE_WORDS[cause] ?? cause.replace(/_/g, ' ');
}

export function externalDetail(reason: string | null): string {
  if (reason === null) return 'something changed';
  return EXTERNAL_REASON_WORDS[reason] ?? reason.replace(/_/g, ' ');
}

/** The message of `core.md` 6.2. */
export function externalMessage(reason: string | null): string {
  return `Something other than this dashboard changed the robot (${externalDetail(reason)}). The dashboard is read-only until you acknowledge this and enable again.`;
}
