import { useState, type ReactElement } from 'react';
import { ApiError } from '../../api/client.ts';
import type { Confirmation, OperationAccepted, RobotDescriptor } from '../../api/types.ts';
import { ConfirmDialog } from '../../components/ConfirmDialog.tsx';
import { useApi, useStale } from '../../live/hooks.ts';
import { useControlAccess } from '../control/access.ts';
import type { MotionAccess } from '../jog/access.ts';
import { HINT_MOTION, HINT_OPERATION, stateWords } from '../jog/text.ts';
import type { PointsView } from './access.ts';
import { PressButton, usePressedConfirm } from './PressButton.tsx';
import { useClearWhenChanged, useConfirmationExpired } from './panelState.ts';
import {
  CONFIRM_CONTROL_LOST,
  CONFIRM_EXPIRED,
  DRAG_ALREADY_ON,
  DRAG_FOREIGN,
  DRAG_FOREIGN_AT_ROBOT,
  DRAG_NOTE,
  DRAG_STATE_OFF,
  DRAG_STATE_ON,
  DRAG_STATE_UNKNOWN,
  DRAG_TOGGLE_ON_OTHER_STATE,
  dragOtherStateWords,
  HINT_DRAG_STATE,
  HINT_NOT_AT_REST,
} from './text.ts';

export interface DragSectionProps {
  robot: RobotDescriptor;
  /** The `drag` capability's access: lock, connection, Stop, session, limits, stale data. */
  access: MotionAccess;
  view: PointsView | null;
}

/** Stop sends `StopDrag()` for drag mode that is not ours: `power` and `drag` are granted. */
function stopEndsDrag(robot: RobotDescriptor): boolean {
  const granted = (name: string): boolean =>
    robot.capabilities.some((c) => c.name === name && c.implemented && c.unlocked);
  return granted('power') && granted('drag');
}

function messageOf(error: unknown): string {
  return error instanceof ApiError ? error.body.message : 'The request failed.';
}

/**
 * The drag-mode toggle (`M6` 10). Turning it on asks the server for a `drag_start` confirmation
 * and shows the server's text; the confirm button, like the toggle, reacts to a real pointer
 * press only. Turning it off is one request. The page sends each request once.
 */
export function DragSection({ robot, access, view }: DragSectionProps): ReactElement {
  const api = useApi();
  const control = useControlAccess(robot);
  const pageStale = useStale(robot.id);
  const [pending, setPending] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [confirmation, setConfirmation] = useState<Confirmation | null>(null);
  const pressedConfirm = usePressedConfirm(confirmation !== null);

  const base = `/robots/${encodeURIComponent(robot.id)}`;
  const on = view?.state === 'drag';
  // What the sentence says comes from the drag flag, not from the state: `drag` is outranked in the
  // server's derivation by a disconnect, an alarm, the external latch, disabled and Stop latched
  // (ruling 131(b)). On whenever the flag is on; off only on fresh feedback that shows it off and
  // only while the page's own data is current too (RR-C-N9).
  const dragWords =
    view?.dragFlag === true
      ? DRAG_STATE_ON
      : view?.fresh === true && !pageStale
        ? DRAG_STATE_OFF
        : DRAG_STATE_UNKNOWN;
  // Drag mode that this session did not start (BOARD.md ruling 128(a)): the derived reason, or,
  // once an enabled session has latched it, the latched reason for as long as the feedback still
  // shows drag mode. The words tell the operator what ends it: Stop where Stop sends `StopDrag()`
  // (`power` and `drag` both implemented and unlocked: the grant, joint limits or not), otherwise
  // the robot itself (BOARD.md ruling 167(c); `core.md` 7.6, `ui.md` 6.6).
  const foreign =
    view?.state === 'external_control' &&
    (view.reason === 'drag_started_elsewhere' ||
      (view.reason === 'drag_started_during_session' && view.dragFlag));
  const foreignWords = stopEndsDrag(robot) ? DRAG_FOREIGN : DRAG_FOREIGN_AT_ROBOT;

  // Drag mode is on while the state is something else, and not drag mode started elsewhere: the
  // toggle does not offer to turn it on and an alert replaces the state's hint (RR-C-M6).
  const dragOther = view?.dragFlag === true && !on && !foreign;

  // Why the toggle is disabled, as the server would refuse. Turning drag mode off needs the lock
  // and no other operation; it does not need the limits or the session.
  let reason: string | null;
  if (on) {
    reason = control.hint ?? (access.operation ? HINT_OPERATION : null);
  } else if (access.blocked !== null) reason = access.blocked;
  else if (access.operation) reason = HINT_OPERATION;
  else if (access.motion) reason = HINT_MOTION;
  else if (access.state !== 'enabled_idle') {
    reason =
      access.state === null
        ? HINT_DRAG_STATE
        : `The robot is ${stateWords(access.state)}. ${HINT_DRAG_STATE}`;
  } else if (!access.atRest) reason = HINT_NOT_AT_REST;
  else reason = null;
  const disabled = reason !== null || pending || dragOther;

  // Ruling 136(d): a confirmation whose action is no longer possible stays on the screen with its
  // confirm button disabled and the reason shown; only Cancel (or Escape) closes it. It is not
  // possible when the server's token has run out (its lifetime is the server's, from the
  // response), when control is lost, when drag mode is already on, or when the toggle's own refusal
  // stands (`reason` covers Stop and the state).
  const expired = useConfirmationExpired(
    confirmation?.token ?? null,
    confirmation?.expires_in_s ?? null,
  );
  let dialogReason: string | null = null;
  if (confirmation !== null) {
    if (expired) dialogReason = CONFIRM_EXPIRED;
    else if (!control.youHold) dialogReason = control.hint ?? CONFIRM_CONTROL_LOST;
    else if (on || dragOther) dialogReason = DRAG_ALREADY_ON;
    else dialogReason = reason;
  }
  // The error message goes when what it was about has changed: drag mode, the state, or control.
  useClearWhenChanged(
    `${view?.state ?? ''}|${String(view?.dragFlag)}|${String(control.youHold)}`,
    () => {
      setError(null);
    },
  );

  const send = async <T,>(path: string, body?: unknown): Promise<T | null> => {
    setPending(true);
    setError(null);
    try {
      return await api.send<T>('POST', path, body);
    } catch (e) {
      setError(messageOf(e));
      return null;
    } finally {
      setPending(false);
    }
  };

  const toggle = (): void => {
    if (on) {
      void send<OperationAccepted>(`${base}/drag/stop`);
      return;
    }
    void send<Confirmation>(`${base}/confirmations`, { action: 'drag_start' }).then((c) => {
      if (c !== null) setConfirmation(c);
    });
  };

  const confirm = (): void => {
    // Only a real pointer press on the confirm button confirms; a key does not.
    if (!pressedConfirm() || dialogReason !== null) return;
    const token = confirmation?.token;
    setConfirmation(null);
    if (token === undefined) return;
    void send<OperationAccepted>(`${base}/drag/start`, { confirm_token: token });
  };

  return (
    <div className="control-section" data-testid="drag-section">
      <h3 className="control-section__title">Drag mode</h3>
      <div className="control-row">
        <PressButton
          data-testid="drag-toggle"
          data-on={String(on)}
          aria-pressed={on || dragOther}
          variant={on ? 'primary' : 'secondary'}
          disabled={disabled}
          onPress={toggle}
        >
          {dragOther ? DRAG_TOGGLE_ON_OTHER_STATE : on ? 'Turn drag mode off' : 'Turn drag mode on'}
        </PressButton>
      </div>
      <p className="control-note" data-testid="drag-state">
        {dragWords} The mouse or touch operates this control. Keys do not.
      </p>
      {on && (
        <p className="control-note" role="status" data-testid="drag-note">
          {DRAG_NOTE}
        </p>
      )}
      {foreign && (
        <p className="control-note jog-refusal" role="alert" data-testid="drag-foreign">
          {foreignWords}
        </p>
      )}
      {dragOther && (
        <p className="control-note jog-refusal" role="alert" data-testid="drag-other-state">
          {dragOtherStateWords(stateWords(view.state))}
        </p>
      )}
      {reason !== null && !dragOther && (
        <p className="control-hint" data-testid="drag-hint">
          {reason}
        </p>
      )}
      {error !== null && (
        <p className="control-note jog-refusal" role="alert" data-testid="drag-error">
          {error}
        </p>
      )}
      <ConfirmDialog
        open={confirmation !== null}
        title="Turn on drag mode?"
        tone="warning"
        confirmLabel="Turn on drag mode"
        confirmDisabled={dialogReason !== null}
        unavailableReason={dialogReason}
        onConfirm={confirm}
        onCancel={() => {
          setConfirmation(null);
        }}
      >
        <div data-testid="confirm-drag">
          <p className="control-confirm-text">{confirmation?.message ?? ''}</p>
        </div>
      </ConfirmDialog>
    </div>
  );
}
