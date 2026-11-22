/** Operator wording for the Gripper panel. Logic never depends on these strings. */

/**
 * Why `comms` is `failed`, or `not_connected` again (`gripper.md` 3 and 4): the eight
 * `COMMS_REASONS`. `tests/unit/gripper/wording.test.ts` keeps its own copy of the list of keys:
 * change both together.
 */
export const GRIPPER_COMMS_WORDS: Record<string, string> = {
  no_master:
    'The robot could not open a connection to the gripper (all its Modbus connections are in use). Press Connect gripper to try again.',
  no_answer:
    'The gripper does not answer. Check its cable and that the arm is powered, then press Connect gripper.',
  rejected:
    'The gripper answered with an error instead of a value. Check its cable and that the arm is powered, then press Connect gripper.',
  timeout:
    "The robot did not answer a gripper request in time, and the dashboard reconnected to the robot. Check the gripper's cable. Connect gripper can be pressed again while the arm is disabled or not yet enabled by this dashboard.",
  write_not_verified: 'The gripper did not accept a setting. Press Connect gripper to try again.',
  connect_timeout: 'The gripper was not connected in time. Press Connect gripper again.',
  link_lost:
    'The connection to the robot was interrupted, so the gripper is no longer connected. Press Connect gripper.',
  powered_off:
    'The arm was powered off, so the gripper is no longer connected. Press Connect gripper when the arm is powered.',
};

/**
 * Why a Home ended without homing (`gripper.md` 7): the seven `HOME_FAILURE_REASONS`.
 * `tests/unit/gripper/wording.test.ts` keeps its own copy of the list of keys: change both together.
 */
export const HOME_FAILED_WORDS: Record<string, string> = {
  direction_not_open:
    "The gripper is set to home by closing. The dashboard homes only a gripper that opens to find its end. Change that setting with the maker's software.",
  rejected: 'The gripper refused the homing command.',
  not_started: 'The gripper did not start homing.',
  timeout: 'Homing did not finish in time.',
  no_end:
    'The gripper stopped away from an end of its travel. Remove anything between the jaws and home again.',
  direction_mismatch:
    "The gripper's position register runs the other way from the configuration. Open and Close stay locked. Check the jaws by eye. Do not press anything else: stop the gripper checks, save diagnostics and report it.",
  comms: 'The gripper stopped answering while it was homing.',
};

/** What the gripper's `grasp` register means (`gripper.md` 5). */
export const GRASP_WORDS: Record<string, string> = {
  moving: 'moving',
  at_target: 'at its target, holding nothing',
  holding: 'holding an object',
  dropped: 'the object was lost',
};

export const GRIPPER_NOT_CONNECTED =
  'The gripper is not connected. Nothing is sent to it until Connect gripper is pressed.';
export const GRIPPER_CONNECTING = 'Connecting to the gripper.';
export const GRIPPER_HOMING = 'Homing.';
export const GRIPPER_PAUSED = 'The gripper is not read while the arm moves.';
export const GRIPPER_STOP_NOTE =
  'Stop does not open or stop the gripper. Jaws that are moving finish their stroke.';

export const HINT_CONNECT_POWERED_OFF =
  'The arm is powered off. Power it on first, then connect the gripper.';
export const HINT_CONNECT_STATE = 'Connect the gripper while the arm is disabled, before Enable.';
export const HINT_GRIPPER_NOT_CONNECTED = 'The gripper is not connected. Press Connect gripper.';
export const HINT_NOT_HOMED = 'The gripper has not been homed. Home it first.';
export const HINT_GRIPPER_STATE = 'The gripper cannot be used in this state of the robot.';

/** The note under the Connect button: before the first Connect of a server run, or the reason. */
export function commsWords(reason: string | null): string {
  if (reason === null) return GRIPPER_NOT_CONNECTED;
  return GRIPPER_COMMS_WORDS[reason] ?? 'The gripper is not connected. Press Connect gripper.';
}

export function homeFailedWords(reason: string | null): string {
  const words = reason === null ? undefined : HOME_FAILED_WORDS[reason];
  return words ?? 'Homing failed.';
}

export function graspWords(grasp: string | null): string {
  if (grasp === null) return '-';
  return GRASP_WORDS[grasp] ?? grasp.replace(/_/g, ' ');
}

/** Shown beside the force box while it holds no whole number from 20 to 100 (ruling 152(f)). */
export const FORCE_INVALID = 'Enter a whole number from 20 to 100.';
