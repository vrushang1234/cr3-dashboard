/** Operator wording for the jog panel. Logic never depends on these strings. */
import type { MotionState } from '../../api/types.ts';

export const LIMITS_NOTE = 'Takes effect when the dashboard is restarted.';

export const HINT_STOP_LATCHED = 'Stop is set. Clear Stop before moving the arm.';
export const HINT_NOT_ENABLED_HERE =
  'The arm was not enabled by this dashboard session. Enable it here first.';
export const HINT_LIMITS_NOT_CONFIGURED =
  'Joint limits are not configured. Enter them below and restart the dashboard.';
export const HINT_STALE = 'The robot is not reporting fresh data.';
export const HINT_OPERATION = 'An operation is in progress.';
export const HINT_MOTION = 'A motion is running.';
export const HINT_PLANNING = 'A step is being planned.';
export const HINT_HEARTBEAT_TIMING =
  'The server reports a heartbeat timeout that is not longer than the heartbeat interval. Jogging is unavailable.';

export const PLAN_NOT_READY = 'The step was not ready in time. Click the step button again.';
export const PLAN_VOID = 'The step plan is no longer valid. Click the step button again.';

export const END_REASON_WORDS: Record<NonNullable<MotionState['end_reason']>, string> = {
  released: 'Stopped: the button was released.',
  arrived: 'Finished: the move reached its end.',
  heartbeat_lost: 'Stopped: the server stopped hearing from the held button.',
  connection_closed: 'Stopped: the connection to the dashboard server closed.',
  lock_lost: 'Stopped: this tab lost control.',
  stop: 'Stopped: Stop was pressed or set.',
  fault: 'Stopped: the dashboard detected a fault.',
  halted: 'Stopped: the arm was halted.',
};

export function stateWords(state: string): string {
  if (state === 'drag') return 'in drag mode';
  return state.replace(/_/g, ' ');
}
