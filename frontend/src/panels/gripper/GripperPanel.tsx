import { useId, useState, type ReactElement } from 'react';
import { ApiError } from '../../api/client.ts';
import type {
  Accepted,
  Confirmation,
  Confirmed,
  GripperForce,
  GripperMove,
  RobotDescriptor,
} from '../../api/types.ts';
import { ConfirmDialog } from '../../components/ConfirmDialog.tsx';
import { Panel } from '../../components/display.tsx';
import { useApi, useControl } from '../../live/hooks.ts';
import { useNewEvents } from '../points/events.ts';
import { useClearWhenChanged, useConfirmationExpired } from '../points/panelState.ts';
import { PressButton, usePressedConfirm } from '../points/PressButton.tsx';
import { CONFIRM_CONTROL_LOST, CONFIRM_EXPIRED } from '../points/text.ts';
import '../control/control.css';
import '../jog/jog.css';
import { useGripperAccess, useGripperView } from './access.ts';
import { PositionSlider } from './PositionSlider.tsx';
import {
  commsWords,
  GRIPPER_CONNECTING,
  GRIPPER_HOMING,
  GRIPPER_PAUSED,
  FORCE_INVALID,
  GRIPPER_STOP_NOTE,
  graspWords,
  homeFailedWords,
} from './text.ts';
import './gripper.css';

export interface GripperPanelProps {
  robot: RobotDescriptor;
}

const FORCE_MIN_PERCENT = 20;
const FORCE_MAX_PERCENT = 100;

function messageOf(error: unknown): string {
  return error instanceof ApiError ? error.body.message : 'The request failed.';
}

/** The force the box would send, or null when its text is not a whole number in range. */
function parseForce(text: string): number | null {
  if (!/^\d{1,3}$/.test(text.trim())) return null;
  const value = Number(text);
  return value >= FORCE_MIN_PERCENT && value <= FORCE_MAX_PERCENT ? value : null;
}

/**
 * The gripper: Connect gripper, status, Home, Open, Close, a position slider and the force
 * (`M6` 11). Nothing is sent to the gripper until Connect gripper has been pressed (ruling 117(a)),
 * and the page never presses it by itself. Every control that changes the gripper reacts to a real
 * pointer press only. Each request is sent once and never repeated.
 */
export function GripperPanel({ robot }: GripperPanelProps): ReactElement {
  const api = useApi();
  const view = useGripperView(robot.id);
  const access = useGripperAccess(robot, view);
  const control = useControl(robot.id);
  const [pending, setPending] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [confirmation, setConfirmation] = useState<Confirmation | null>(null);
  const [homeResult, setHomeResult] = useState<string | null>(null);
  const [forceText, setForceText] = useState<string | null>(null);
  const forceId = useId();
  const pressedConfirm = usePressedConfirm(confirmation !== null);

  const base = `/robots/${encodeURIComponent(robot.id)}/end-effector`;
  const ee = view?.ee ?? null;

  useNewEvents(robot.id, (event) => {
    if (event.kind !== 'end_effector') return;
    if (event.data.what === 'home_failed') setHomeResult(event.data.reason ?? '');
    else if (event.data.what === 'homing' || event.data.what === 'homed') setHomeResult(null);
  });

  // Ruling 136(d): a confirmation whose action is no longer possible stays on the screen with its
  // confirm button disabled and the reason shown; only Cancel (or Escape) closes it. Not possible:
  // the server's token has run out (its lifetime is the server's, from the response), control is
  // lost, or Home is refused (`access.home` is the button's own refusal: it covers Stop and state).
  const expired = useConfirmationExpired(
    confirmation?.token ?? null,
    confirmation?.expires_in_s ?? null,
  );
  let dialogReason: string | null = null;
  if (confirmation !== null) {
    if (expired) dialogReason = CONFIRM_EXPIRED;
    else if (control?.youHold !== true) dialogReason = access.blocked ?? CONFIRM_CONTROL_LOST;
    else dialogReason = access.home;
  }
  // R4C-N6: the error message goes when its cause is gone: the end effector's connection (or its
  // homing or connecting), the arm's state, Stop, or control changed.
  useClearWhenChanged(
    [
      ee?.comms ?? '',
      String(ee?.connecting),
      String(ee?.homing),
      String(ee?.homed),
      view?.state ?? '',
      String(view?.latched),
      String(control?.youHold),
    ].join('|'),
    () => {
      setError(null);
    },
  );

  const send = async <T,>(
    method: 'POST' | 'PUT',
    path: string,
    body?: unknown,
  ): Promise<T | null> => {
    setPending(true);
    setError(null);
    try {
      return await api.send<T>(method, path, body);
    } catch (e) {
      setError(messageOf(e));
      return null;
    } finally {
      setPending(false);
    }
  };

  const connect = (): void => {
    void send<Accepted>('POST', `${base}/connect`);
  };
  const askHome = (): void => {
    void send<Confirmation>('POST', '/robots/' + encodeURIComponent(robot.id) + '/confirmations', {
      action: 'gripper_home',
    }).then((c) => {
      if (c !== null) setConfirmation(c);
    });
  };
  const confirmHome = (): void => {
    // Only a real pointer press on the confirm button confirms; a key does not.
    if (!pressedConfirm() || dialogReason !== null) return;
    const token = confirmation?.token;
    setConfirmation(null);
    if (token === undefined) return;
    setHomeResult(null);
    const body: Confirmed = { confirm_token: token };
    void send<Accepted>('POST', `${base}/home`, body);
  };
  const move = (opening_permille: number): void => {
    const body: GripperMove = { opening_permille, force_percent: null };
    void send<Accepted>('POST', `${base}/move`, body);
  };
  // Nothing is shown that was not read or typed: with the connection not `ok` the box is empty.
  const readForce = ee?.comms === 'ok' && ee.force_percent != null ? String(ee.force_percent) : '';
  const forceValue = forceText ?? readForce;
  const forceToSend = parseForce(forceValue);
  const applyForce = (): void => {
    if (forceToSend === null) return;
    const body: GripperForce = { force_percent: forceToSend };
    void send<Accepted>('PUT', `${base}/force`, body).then((accepted) => {
      if (accepted !== null) setForceText(null);
    });
  };

  const showConnect = ee?.comms !== 'ok';
  const connecting = ee?.connecting === true;
  const homing = ee?.homing === true;
  const reading = ee?.comms === 'ok';
  const dash = (value: string | number | null): string =>
    !reading || value === null ? '-' : String(value);
  const stale = ee?.stale === true;

  // What the box holds is the reason of its own, shown beside it (ruling 152(f)); the panel's hint
  // below carries the others.
  const forceValueReason = access.command === null && forceToSend === null ? FORCE_INVALID : null;
  const forceReason = access.command ?? forceValueReason;
  const reason = access.command ?? access.home ?? access.move;

  return (
    <Panel title="Gripper" className="span-4" data-testid="panel-gripper">
      <div className="gripper-panel">
        {showConnect && (
          <div className="control-section" data-testid="gripper-connect-section">
            <div className="control-row">
              <PressButton
                data-testid="gripper-connect"
                variant="primary"
                disabled={access.connect !== null || pending}
                onPress={connect}
              >
                Connect gripper
              </PressButton>
            </div>
            <p className="control-note" role="status" data-testid="gripper-connect-note">
              {connecting ? GRIPPER_CONNECTING : commsWords(ee?.reason ?? null)}
            </p>
            {access.connect !== null && !connecting && (
              <p className="control-hint" data-testid="gripper-connect-hint">
                {access.connect}
              </p>
            )}
          </div>
        )}

        <dl className="gripper-status" data-stale={String(stale)} data-testid="gripper-status">
          <div>
            <dt>Connection</dt>
            <dd
              data-testid="gripper-comms"
              data-comms={ee?.comms ?? ''}
              data-reason={ee?.reason ?? ''}
              data-connecting={String(connecting)}
            >
              {ee === null ? '-' : ee.comms.replace(/_/g, ' ')}
            </dd>
          </div>
          <div>
            <dt>Homed</dt>
            <dd data-testid="gripper-homed" data-value={String(ee?.homed ?? '')}>
              {!reading || ee.homed == null ? '-' : ee.homed ? 'yes' : 'no'}
            </dd>
          </div>
          <div>
            <dt>Grip</dt>
            <dd data-testid="gripper-grasp" data-value={ee?.grasp ?? ''}>
              {reading ? graspWords(ee.grasp) : '-'}
            </dd>
          </div>
          <div>
            <dt>Opening</dt>
            <dd data-testid="gripper-opening" data-value={String(ee?.opening_permille ?? '')}>
              {dash(ee?.opening_permille ?? null)}
            </dd>
          </div>
          <div>
            <dt>Target</dt>
            <dd data-testid="gripper-target" data-value={String(ee?.target_permille ?? '')}>
              {dash(ee?.target_permille ?? null)}
            </dd>
          </div>
          <div>
            <dt>Force (%)</dt>
            <dd data-testid="gripper-force-now" data-value={String(ee?.force_percent ?? '')}>
              {dash(ee?.force_percent ?? null)}
            </dd>
          </div>
        </dl>
        {view?.motion === true && (
          <p className="control-note" role="status" data-testid="gripper-paused">
            {GRIPPER_PAUSED}
          </p>
        )}
        {homing && (
          <p className="control-note" role="status" data-testid="gripper-homing">
            {GRIPPER_HOMING}
          </p>
        )}

        <div className="control-section">
          <div className="control-row">
            <PressButton
              data-testid="gripper-home"
              disabled={access.home !== null || pending}
              onPress={askHome}
            >
              Home
            </PressButton>
            <PressButton
              data-testid="gripper-open"
              disabled={access.move !== null || pending}
              onPress={() => {
                move(1000);
              }}
            >
              Open
            </PressButton>
            <PressButton
              data-testid="gripper-close"
              disabled={access.move !== null || pending}
              onPress={() => {
                move(0);
              }}
            >
              Close
            </PressButton>
          </div>
          {homeResult !== null && (
            <p
              className="control-note jog-refusal"
              role="alert"
              data-testid="gripper-home-result"
              data-reason={homeResult}
            >
              {homeFailedWords(homeResult === '' ? null : homeResult)}
            </p>
          )}
          <PositionSlider
            value={reading ? (ee.target_permille ?? ee.opening_permille ?? null) : null}
            disabled={access.move !== null}
            onMove={move}
          />
          <div className="control-row">
            <div className="text-field">
              <label htmlFor={forceId}>Force (20 to 100 %)</label>
              <input
                id={forceId}
                type="text"
                inputMode="numeric"
                data-testid="gripper-force"
                value={forceValue}
                placeholder="-"
                autoComplete="off"
                disabled={access.command !== null}
                onChange={(e) => {
                  setForceText(e.target.value);
                }}
              />
            </div>
            <PressButton
              data-testid="gripper-force-apply"
              disabled={forceReason !== null || pending}
              onPress={applyForce}
            >
              Apply
            </PressButton>
          </div>
          {forceValueReason !== null && (
            <p className="control-hint" data-testid="gripper-force-hint">
              {forceValueReason}
            </p>
          )}
        </div>

        {reason !== null && (
          <p className="control-hint" data-testid="gripper-hint">
            {reason}
          </p>
        )}
        <p className="control-note" data-testid="gripper-stop-note">
          {GRIPPER_STOP_NOTE}
        </p>
        <p className="control-note">The mouse or touch operates these controls. Keys do not.</p>
        {error !== null && (
          <p className="control-note jog-refusal" role="alert" data-testid="gripper-error">
            {error}
          </p>
        )}
      </div>
      <ConfirmDialog
        open={confirmation !== null}
        title="Home the gripper?"
        tone="warning"
        confirmLabel="Home the gripper"
        confirmDisabled={dialogReason !== null}
        unavailableReason={dialogReason}
        onConfirm={confirmHome}
        onCancel={() => {
          setConfirmation(null);
        }}
      >
        <div data-testid="confirm-gripper-home">
          <p className="control-confirm-text">{confirmation?.message ?? ''}</p>
        </div>
      </ConfirmDialog>
    </Panel>
  );
}
