/**
 * The page's words for the gripper's reasons are in tables, and the tables' keys are exactly the
 * server's names. The lists below are COPIES of the server's definitions (`gripper.md` 3, 4 and 7;
 * `M6` 11) and must be kept in step by hand.
 */
import { describe, expect, it } from 'vitest';
import {
  commsWords,
  GRASP_WORDS,
  GRIPPER_COMMS_WORDS,
  GRIPPER_NOT_CONNECTED,
  HOME_FAILED_WORDS,
  homeFailedWords,
} from '../../../src/panels/gripper/text.ts';

const COMMS_REASONS = [
  'no_master',
  'no_answer',
  'rejected',
  'timeout',
  'write_not_verified',
  'connect_timeout',
  'link_lost',
  'powered_off',
];

const HOME_FAILURE_REASONS = [
  'direction_not_open',
  'rejected',
  'not_started',
  'timeout',
  'no_end',
  'direction_mismatch',
  'comms',
];

const GRASP_STATES = ['moving', 'at_target', 'holding', 'dropped'];

describe('wording for the gripper', () => {
  it('has a sentence for each of the eight comms reasons, and no other', () => {
    expect(Object.keys(GRIPPER_COMMS_WORDS).sort()).toEqual([...COMMS_REASONS].sort());
  });

  it('has a sentence for each of the seven home failure reasons, and no other', () => {
    expect(Object.keys(HOME_FAILED_WORDS).sort()).toEqual([...HOME_FAILURE_REASONS].sort());
  });

  it('has the four grasp words of the specification', () => {
    expect(GRASP_WORDS).toEqual({
      moving: 'moving',
      at_target: 'at its target, holding nothing',
      holding: 'holding an object',
      dropped: 'the object was lost',
    });
    expect(Object.keys(GRASP_WORDS).sort()).toEqual([...GRASP_STATES].sort());
  });

  it('says the gripper is not connected before the first Connect of a server run', () => {
    expect(commsWords(null)).toBe(
      'The gripper is not connected. Nothing is sent to it until Connect gripper is pressed.',
    );
    expect(commsWords(null)).toBe(GRIPPER_NOT_CONNECTED);
    expect(commsWords('link_lost')).toContain('interrupted');
  });

  it('falls back to a plain sentence for an unknown reason', () => {
    expect(homeFailedWords('something_new')).toBe('Homing failed.');
    expect(homeFailedWords(null)).toBe('Homing failed.');
    expect(commsWords('something_new')).toContain('Connect gripper');
  });

  it('never calls anything a safety function', () => {
    const all = [
      ...Object.values(GRIPPER_COMMS_WORDS),
      ...Object.values(HOME_FAILED_WORDS),
      ...Object.values(GRASP_WORDS),
    ];
    for (const words of all) expect(words.toLowerCase()).not.toContain('safety');
  });
});
