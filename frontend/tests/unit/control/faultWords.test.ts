/**
 * Every code the server can send for a motion has plain wording on the page (ruling 71, F10).
 *
 * The three lists below are COPIES of the server's definitions and must be kept in step with them
 * by hand whenever the server gains or loses a code:
 *  - END_REASONS: `MotionState.end_reason` and `MotionEventData.end_reason` in
 *    `backend/api/models.py` (the loop's `end_reason` values, `backend/control/loop.py`).
 *  - MOTION_FAULTS: the `fault` of a motion record: the `_fault(...)` and `_refuse(..., "fault",
 *    ...)` names in `backend/control/loop.py`, the values of `_GATE_LATCH_CAUSE` and the gate's
 *    failure names that become a fault (`backend/safety/gate.py`), `not_settled` and
 *    `orientation_check` from `backend/core/robot_core.py`, and the causes of a stream the core
 *    ended (`_STREAM_END_WORDS` in `robot_core.py`: `alarm`, `dashboard_down`).
 *  - STOP_CAUSES: `StopInfo.cause`: `operator` (`robot_core.py`, a Stop request) and every fault
 *    that sets the Stop latch (`_on_loop_fault`, `not_settled`, `orientation_check`, and the
 *    causes of a stream the core ended, `_STREAM_END_WORDS` in `robot_core.py`), and
 *    `halt_failed` (a take-over whose halt failed, ruling 100 N3).
 *    `internal` (the core's record of a motion and the loop disagreed, ruling 89), and from
 *    Phase 4 `drag_speed` and `drag_stop_failed` (`gripper.md` 11.3).
 */
import { describe, expect, it } from 'vitest';
import {
  causeWords,
  MOTION_FAULT_WORDS,
  STOP_CAUSE_WORDS,
} from '../../../src/panels/control/text.ts';
import { END_REASON_WORDS } from '../../../src/panels/jog/text.ts';

const END_REASONS = [
  'released',
  'arrived',
  'heartbeat_lost',
  'connection_closed',
  'lock_lost',
  'stop',
  'fault',
  'halted',
];

const MOTION_FAULTS = [
  'tracking_error',
  'stalled',
  'stale_feedback',
  'gate_failed',
  'guard_violation',
  'tool_speed',
  'servoj_rejected',
  'loop_stalled',
  'not_settled',
  'stop_overrun',
  'generator_error',
  'motion_link_lost',
  'orientation_check',
  'arm_moved',
  'motion_active',
  'aborted',
  'session',
  'alarm',
  'dashboard_down',
  'latched',
  'internal',
  'halt_failed',
];

const STOP_CAUSES = [
  'operator',
  'tracking_error',
  'stalled',
  'stale_feedback',
  'gate_failed',
  'guard_violation',
  'tool_speed',
  'servoj_rejected',
  'loop_stalled',
  'not_settled',
  'stop_overrun',
  'generator_error',
  'motion_link_lost',
  'orientation_check',
  'alarm',
  'dashboard_down',
  'halt_failed',
  'internal',
  'drag_speed',
  'drag_stop_failed',
];

describe('wording for every code the server can send', () => {
  it('has a sentence for every end reason, and no other', () => {
    expect(Object.keys(END_REASON_WORDS).sort()).toEqual([...END_REASONS].sort());
  });

  it('has a sentence for every motion fault, and no other', () => {
    expect(Object.keys(MOTION_FAULT_WORDS).sort()).toEqual([...MOTION_FAULTS].sort());
  });

  it('has a sentence for every Stop cause, and no other', () => {
    expect(Object.keys(STOP_CAUSE_WORDS).sort()).toEqual([...STOP_CAUSES].sort());
    for (const cause of STOP_CAUSES) {
      expect(causeWords(cause)).not.toBe(cause.replace(/_/g, ' '));
    }
  });

  it('never calls anything a safety function', () => {
    const all = [
      ...Object.values(END_REASON_WORDS),
      ...Object.values(MOTION_FAULT_WORDS),
      ...Object.values(STOP_CAUSE_WORDS),
    ];
    for (const words of all) expect(words.toLowerCase()).not.toContain('safety');
  });
});
