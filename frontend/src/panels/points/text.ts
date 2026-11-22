/** Operator wording for the Points panel. Logic never depends on these strings. */

/**
 * Why a go-to plan is void (`session.md` 7): the ten reasons the server can name.
 * `tests/unit/points/wording.test.ts` keeps its own copy of the list of keys: change both together.
 */
export const VOID_REASON_WORDS: Record<string, string> = {
  unknown: 'the server no longer knows this plan',
  expired: 'the plan ran out of time',
  used: 'the plan was already used',
  other_client: 'another tab took control after the plan was made',
  other_action: 'the plan was made for a different request',
  session_reset: 'the robot session was reset after the plan was made',
  arm_moved: 'the arm moved after this path was checked',
  tool_changed: "the robot's active tool changed after it was planned",
  point_changed: 'the point was changed after this path was checked',
  frames_changed: "the robot's active user or tool frame changed",
};

/** The server's own sentence for a void plan (`routes_motion.py`): the card and the status agree. */
export function voidWords(reason: string | null): string {
  const words = reason === null ? undefined : VOID_REASON_WORDS[reason];
  return `The plan is no longer valid: ${words ?? 'it is no longer valid'}. Ask for a new one.`;
}

/** The name rule (`M6` 4): the server's own words for a name over `POINT_NAME_MAX` after trimming. */
export const POINT_NAME_MAX = 40;
export const NAME_TOO_LONG = `A point name is at most ${String(POINT_NAME_MAX)} characters.`;

/** Beside Save while the name box is empty (ruling 152(f)). */
export const HINT_POINT_NAME = 'Type a name for the point.';

export const HINT_NOT_AT_REST = 'The arm is not at rest.';
export const HINT_DRAG_STATE = 'Drag mode needs the arm enabled and idle.';

/** The sentence under the toggle, from the drag flag of fresh feedback (ruling 131(b)). */
export const DRAG_STATE_ON = 'Drag mode is on.';
export const DRAG_STATE_OFF = 'Drag mode is off.';
export const DRAG_STATE_UNKNOWN = 'Drag mode: unknown (no fresh data).';

/** Words for this panel where the jog panel's hints name the jog panel's own controls. */
export const HINT_POINTS_HEARTBEAT_TIMING =
  'The server reports a heartbeat timeout that is not longer than the heartbeat interval. Going to a point is unavailable.';
export const HINT_POINTS_LIMITS_NOT_CONFIGURED =
  'Joint limits are not configured. Enter them in the Joint limits section of the Jog and steps panel and restart the dashboard.';

export const DRAG_NOTE =
  'Drag mode is on: the arm moves freely under your hand. Stop turns it off.';
/**
 * Drag mode this session did not start (the server's message for `drag_started_elsewhere`). Its
 * last sentence says what ends it: Stop, only where Stop sends `StopDrag()` (the robot's `power`
 * and `drag` both implemented and unlocked); otherwise the robot itself (BOARD.md ruling 167(c);
 * `core.md` 7.6). The same words as the server's (`backend/core/state_machine.py`).
 */
export const DRAG_FOREIGN =
  'The arm is in drag mode that this dashboard session did not start. Press Stop to turn drag mode off.';
export const DRAG_FOREIGN_AT_ROBOT =
  'The arm is in drag mode that this dashboard session did not start. Turn drag mode off at the robot.';

/** A dialog whose action is no longer possible stays and says why (ruling 136(d)). Proposed words. */
export const CONFIRM_EXPIRED = 'The confirmation has expired. Cancel and ask again.';
export const CONFIRM_CONTROL_LOST = 'This tab no longer holds control.';
export const DRAG_ALREADY_ON = 'Drag mode is already on.';

/** Drag mode is on while the state is not `drag` and was not started elsewhere (ruling 136(e)). */
export function dragOtherStateWords(stateWords: string): string {
  return `Drag mode is on while the robot is ${stateWords}: keep a hand on the arm. If it does not turn off, use the physical E-stop.`;
}
/** The toggle's label then: it does not offer to turn drag mode on. Proposed words. */
export const DRAG_TOGGLE_ON_OTHER_STATE = 'Drag mode is on';

export const PLAN_FRAMES_DIFFER =
  'The active user or tool frame is not the one this point was taught in.';
export const PLAN_OUTSIDE_LIMITS = 'The point is outside the joint limits.';

/** Beside the disabled Hold to run while no path has been checked (ruling 152(f)). */
export const GOTO_NO_PLAN = 'No path is ready. Check a path to a saved point first.';

export const GOTO_NOTE =
  'Check the path first, then hold the button to move. The arm moves only while you hold it. Keys do not move the arm.';
