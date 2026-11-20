import { useState, type ReactElement } from 'react';
import { ApiError } from '../../api/client.ts';
import type { Confirmation, OperationAccepted, RobotDescriptor } from '../../api/types.ts';
import { ConfirmDialog } from '../../components/ConfirmDialog.tsx';
import { useApi } from '../../live/hooks.ts';
import { useControlAccess } from '../control/access.ts';
import type { MotionAccess } from '../jog/access.ts';
import { HINT_MOTION, HINT_OPERATION, stateWords } from '../jog/text.ts';
import type { PointsView } from './access.ts';
import { PressButton, usePressedConfirm } from './PressButton.tsx';
import { useClearWhenChanged, useConfirmationExpiry } from './panelState.ts';
import {
  DRAG_FOREIGN,
  DRAG_NOTE,
  DRAG_STATE_OFF,
  DRAG_STATE_ON,
  DRAG_STATE_UNKNOWN,
  HINT_DRAG_STATE,
  HINT_NOT_AT_REST,
} from './text.ts';

export interface DragSectionProps {
  robot: RobotDescriptor;
  /** The `drag` capability's access: lock, connection, Stop, session, limits, stale data. */
  access: MotionAccess;
  view: PointsView | null;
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
  const [pending, setPending] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [confirmation, setConfirmation] = useState<Confirmation | null>(null);
  const pressedConfirm = usePressedConfirm(confirmation !== null);

  const base = `/robots/${encodeURIComponent(robot.id)}`;
  const on = view?.state === 'drag';
  // What the sentence says comes from the drag flag, not from the state: `drag` is outranked in the
  // server's derivation by a disconnect, an alarm, the external latch, disabled and Stop latched
  // (ruling 131(b)). On whenever the flag is on; off only on fresh feedback that shows it off.
  const dragWords =
    view?.dragFlag === true
      ? DRAG_STATE_ON
      : view?.fresh === true
        ? DRAG_STATE_OFF
        : DRAG_STATE_UNKNOWN;
  // Drag mode that this session did not start (BOARD.md ruling 128(a)): the derived reason, or,
  // once an enabled session has latched it, the latched reason for as long as the feedback still
  // shows drag mode. The words tell the operator the one thing that ends it: Stop.
  const foreign =
    view?.state === 'external_control' &&
    (view.reason === 'drag_started_elsewhere' ||
      (view.reason === 'drag_started_during_session' && view.dragFlag));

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
  const disabled = reason !== null || pending;

  // A confirmation is dropped when control is lost under it, when Stop is latched or the state no
  // longer allows drag mode to be turned on (`reason` is the toggle's own refusal: it covers Stop),
  // and when the server's token has run out (its lifetime is the server's, from the response).
  if (confirmation !== null && (!control.youHold || on || reason !== null)) setConfirmation(null);
  useConfirmationExpiry(confirmation?.token ?? null, confirmation?.expires_in_s ?? null, () => {
    setConfirmation(null);
  });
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
    if (!pressedConfirm()) return;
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
          aria-pressed={on}
          variant={on ? 'primary' : 'secondary'}
          disabled={disabled}
          onPress={toggle}
        >
          {on ? 'Turn drag mode off' : 'Turn drag mode on'}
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
          {DRAG_FOREIGN}
        </p>
      )}
      {reason !== null && (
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
