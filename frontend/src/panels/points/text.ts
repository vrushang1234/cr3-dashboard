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
  tool_changed: "the robot's active tool changed after this path was checked",
  point_changed: 'the point was changed after this path was checked',
  frames_changed: "the robot's active user or tool frame changed",
};

export function voidWords(reason: string | null): string {
  const words = reason === null ? undefined : VOID_REASON_WORDS[reason];
  return `The plan is void: ${words ?? 'it is no longer valid'}.`;
}

/** The name rule (`M6` 4): the server's own words for a name over `POINT_NAME_MAX` after trimming. */
export const POINT_NAME_MAX = 40;
export const NAME_TOO_LONG = `A point name is at most ${String(POINT_NAME_MAX)} characters.`;

export const HINT_NOT_AT_REST = 'The arm is not at rest.';
export const HINT_DRAG_STATE = 'Drag mode needs the arm enabled and idle.';

export const DRAG_NOTE =
  'Drag mode is on: the arm moves freely under your hand. Stop turns it off.';
export const DRAG_FOREIGN =
  'The arm is in drag mode that this dashboard session did not start. Press Stop to turn drag mode off.';

export const PLAN_FRAMES_DIFFER =
  'The active user or tool frame is not the one this point was taught in.';
export const PLAN_OUTSIDE_LIMITS = 'The point is outside the joint limits.';

export const GOTO_NOTE =
  'Check the path first, then hold the button to move. The arm moves only while you hold it. Keys do not move the arm.';
