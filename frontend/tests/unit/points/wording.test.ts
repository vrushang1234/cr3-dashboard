/**
 * The page's words for the codes, causes and reasons Phase 4 adds are in tables, and the tables'
 * keys are exactly the server's names. The lists below are COPIES of the server's definitions
 * (`session.md` 7; `gripper.md` 11.3; `M6` 2) and must be kept in step by hand.
 */
import { describe, expect, it } from 'vitest';
import { codeWords, STOP_CAUSE_WORDS } from '../../../src/panels/control/text.ts';
import { VOID_REASON_WORDS, voidWords } from '../../../src/panels/points/text.ts';

const VOID_REASONS = [
  'unknown',
  'expired',
  'used',
  'other_client',
  'other_action',
  'session_reset',
  'arm_moved',
  'tool_changed',
  'point_changed',
  'frames_changed',
];

const NEW_REFUSAL_CODES = [
  'at_limit',
  'limits_not_configured',
  'plan_void',
  'no_end_effector',
  'end_effector_down',
  'not_homed',
];

describe('wording for the Phase 4 codes', () => {
  it('has a sentence for each of the ten void reasons, and no other', () => {
    expect(Object.keys(VOID_REASON_WORDS).sort()).toEqual([...VOID_REASONS].sort());
  });

  it('gives the two reasons the specification words exactly', () => {
    expect(VOID_REASON_WORDS.point_changed).toBe(
      'the point was changed after this path was checked',
    );
    expect(VOID_REASON_WORDS.frames_changed).toBe("the robot's active user or tool frame changed");
  });

  it('falls back to a plain sentence for an unknown void reason', () => {
    expect(voidWords('something_new')).toContain('no longer valid');
    expect(voidWords(null)).toContain('no longer valid');
  });

  it('has the two drag Stop causes', () => {
    expect(STOP_CAUSE_WORDS.drag_speed).toBe(
      'the arm was moved by hand faster than drag mode allows',
    );
    expect(STOP_CAUSE_WORDS.drag_stop_failed).toBe(
      'drag mode did not turn off when the dashboard asked',
    );
  });

  it('has words for the new refusal codes', () => {
    for (const code of NEW_REFUSAL_CODES) {
      expect(codeWords(code), code).not.toBe(code.replace(/_/g, ' '));
    }
  });

  it('never calls anything a safety function', () => {
    const all = [...Object.values(VOID_REASON_WORDS), ...NEW_REFUSAL_CODES.map(codeWords)];
    for (const words of all) expect(words.toLowerCase()).not.toContain('safety');
  });
});
