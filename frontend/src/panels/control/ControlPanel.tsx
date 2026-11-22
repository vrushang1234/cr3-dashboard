import { useEffect, useRef, useState, type ReactElement } from 'react';
import { ApiError } from '../../api/client.ts';
import type {
  Confirmation,
  OperationAccepted,
  OperationInfo,
  RobotDescriptor,
  SpeedSetting,
} from '../../api/types.ts';
import { ConfirmDialog } from '../../components/ConfirmDialog.tsx';
import { Button, Slider } from '../../components/controls.tsx';
import { Banner, Panel } from '../../components/display.tsx';
import { useApi, useEvents, useLiveStore } from '../../live/hooks.ts';
import {
  useControlAccess,
  useControlSummary,
  type ControlAccess,
  type ControlSummary,
} from './access.ts';
import { HINT_OPERATION, HINT_STALE, stateWords } from '../jog/text.ts';
import { CONFIRM_CONTROL_LOST, CONFIRM_EXPIRED } from '../points/text.ts';
import { useConfirmationExpired } from '../points/panelState.ts';
import { PayloadSection } from './PayloadSection.tsx';
import { codeWords, OPERATION_NAMES, OPERATION_WORDS } from './text.ts';
import './control.css';

export interface ControlPanelProps {
  robot: RobotDescriptor;
}

function messageOf(error: unknown): string {
  return error instanceof ApiError ? error.body.message : 'The request failed.';
}

const ENABLE_STATES: readonly string[] = [
  'disabled',
  'enabled_unclaimed',
  'paused',
  'stop_latched',
];
const POWER_ON_STATES: readonly string[] = ['powered_off'];
const CLEAR_ERRORS_STATES: readonly string[] = ['error'];
const DISABLE_STATES: readonly string[] = [
  'error',
  'external_control',
  'enabled_unclaimed',
  'enabled_idle',
  'paused',
  'stop_latched',
];

/**
 * Why a button of the row is disabled, in words (ruling 152(f); ui.md 4.9): an operation in
 * progress, or the state it does not allow. A request of the panel on its way has no words.
 */
function stateReason(
  label: string,
  allowed: readonly string[],
  state: string | null,
  operation: boolean,
): string | null {
  if (state === null) return HINT_STALE;
  if (operation) return HINT_OPERATION;
  if (allowed.includes(state)) return null;
  const words = allowed.map(stateWords);
  const list =
    words.length > 1
      ? `${words.slice(0, -1).join(', ')} or ${words.at(-1) ?? ''}`
      : (words[0] ?? '');
  return `The robot is ${stateWords(state)}. ${label} needs the robot to be ${list}.`;
}

/**
 * Phase 2 controls (`api.md` 4, `M4` 7.4): control lock, Power On, Enable (confirmed with the
 * server's token), Disable, Clear Errors, speed, and the payload. Every request is sent once;
 * a refused or unanswered request is shown and never repeated. No control reacts to a key
 * except by activating the focused button.
 */
export function ControlPanel({ robot }: ControlPanelProps): ReactElement {
  const api = useApi();
  const access = useControlAccess(robot);
  const summary = useControlSummary(robot.id);
  const [pending, setPending] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [confirmation, setConfirmation] = useState<Confirmation | null>(null);

  const base = `/robots/${encodeURIComponent(robot.id)}`;
  const state = summary?.state ?? null;
  const busy = pending || (summary?.operation ?? null) !== null;
  const canCommand = access.youHold && !busy && summary !== null;

  // Rulings 136(d), 138(c), 152(a): the Enable dialog never closes by itself. When the token has run
  // out or this tab has lost control it stays with its confirm button disabled and the reason shown;
  // only Cancel or Escape closes it. A latched Stop does not disable it: Enable under a latch that is
  // at rest is allowed (rulings 9, 14, 142(a)) and the server's answer decides.
  const expired = useConfirmationExpired(
    confirmation?.token ?? null,
    confirmation?.expires_in_s ?? null,
  );
  let dialogReason: string | null = null;
  if (confirmation !== null) {
    if (expired) dialogReason = CONFIRM_EXPIRED;
    else if (!access.youHold) dialogReason = access.hint ?? CONFIRM_CONTROL_LOST;
  }

  /** Sends one request. Never repeated; the answer is shown and nothing else happens. */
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

  const operation = (path: string) => (): void => {
    void send<OperationAccepted>('POST', `${base}/${path}`);
  };

  const askEnable = (): void => {
    void send<Confirmation>('POST', `${base}/confirmations`, { action: 'enable' }).then((c) => {
      if (c !== null) setConfirmation(c);
    });
  };

  const confirmEnable = (): void => {
    if (dialogReason !== null) return;
    const token = confirmation?.token;
    setConfirmation(null);
    if (token === undefined) return;
    void send<OperationAccepted>('POST', `${base}/enable`, { confirm_token: token });
  };

  const operationPending = (summary?.operation ?? null) !== null;
  const stateHints =
    access.hint !== null
      ? []
      : [
          {
            id: 'power-on',
            reason: stateReason('Power On', POWER_ON_STATES, state, operationPending),
          },
          { id: 'enable', reason: stateReason('Enable', ENABLE_STATES, state, operationPending) },
          {
            id: 'disable',
            reason: stateReason('Disable', DISABLE_STATES, state, operationPending),
          },
          {
            id: 'clear-errors',
            reason: stateReason('Clear Errors', CLEAR_ERRORS_STATES, state, operationPending),
          },
        ].filter((h): h is { id: string; reason: string } => h.reason !== null);

  const stateIn = (list: readonly string[]): boolean => state !== null && list.includes(state);

  return (
    <Panel title="Control" className="span-12" data-testid="panel-control">
      <div className="control-panel">
        <LockRow robot={robot} access={access} />
        <div className="control-row">
          <Button
            variant="primary"
            data-testid="power-on"
            disabled={!canCommand || !stateIn(POWER_ON_STATES)}
            onClick={operation('power-on')}
          >
            Power On
          </Button>
          <Button
            variant="primary"
            data-testid="enable"
            disabled={!canCommand || !stateIn(ENABLE_STATES)}
            onClick={askEnable}
          >
            Enable
          </Button>
          <Button
            data-testid="disable"
            data-press-free=""
            disabled={!canCommand || !stateIn(DISABLE_STATES)}
            onClick={operation('disable')}
          >
            Disable
          </Button>
          <Button
            data-testid="clear-errors"
            disabled={!canCommand || !stateIn(CLEAR_ERRORS_STATES)}
            onClick={operation('clear-errors')}
          >
            Clear Errors
          </Button>
        </div>
        {access.hint !== null && (
          <p className="control-hint" data-testid="control-hint">
            {access.hint}
          </p>
        )}
        {stateHints.length > 0 && (
          <div className="control-hints">
            {stateHints.map((h) => (
              <p className="control-hint" key={h.id} data-testid={`control-hint-${h.id}`}>
                {h.reason}
              </p>
            ))}
          </div>
        )}
        {error !== null && (
          <div data-testid="control-error">
            <Banner kind="warning" title={error} />
          </div>
        )}
        <OperationStatus robot={robot} />
        <SpeedControl
          robot={robot}
          summary={summary}
          disabled={!access.youHold || pending}
          send={send}
        />
        <PayloadSection robot={robot} access={access} pending={pending} send={send} />
      </div>
      <ConfirmDialog
        open={confirmation !== null}
        title="Enable the arm?"
        tone="warning"
        confirmLabel="Enable"
        confirmDisabled={dialogReason !== null}
        unavailableReason={dialogReason}
        onConfirm={confirmEnable}
        onCancel={() => {
          setConfirmation(null);
        }}
      >
        <div data-testid="confirm-enable">
          <p className="control-confirm-text">{confirmation?.message ?? ''}</p>
        </div>
      </ConfirmDialog>
    </Panel>
  );
}

function LockRow({
  robot,
  access,
}: {
  robot: RobotDescriptor;
  access: ControlAccess;
}): ReactElement {
  const store = useLiveStore();
  const disabled = !access.available || !access.socketOpen || access.settingUp;
  return (
    <div className="control-row" data-testid="lock-row">
      {access.youHold ? (
        <Button
          data-testid="lock-release"
          disabled={disabled}
          onClick={() => {
            store.releaseLock(robot.id);
          }}
        >
          Release control
        </Button>
      ) : access.free ? (
        <Button
          variant="primary"
          data-testid="lock-request"
          disabled={disabled}
          onClick={() => {
            store.requestLock(robot.id);
          }}
        >
          Take control
        </Button>
      ) : (
        <Button
          data-testid="lock-take-over"
          disabled={disabled}
          onClick={() => {
            store.takeOver(robot.id);
          }}
        >
          Take Over
        </Button>
      )}
      {access.lockMessage !== null && (
        <span className="control-note" role="alert" data-testid="lock-message">
          {access.lockMessage}
        </span>
      )}
    </div>
  );
}

/** The pending operation with a bar to its timeout, or the last result with its code in words. */
function OperationStatus({ robot }: { robot: RobotDescriptor }): ReactElement {
  const store = useLiveStore();
  const summary = useControlSummary(robot.id);
  const events = useEvents();
  const [nowMs, setNowMs] = useState(0);
  const operation = summary?.operation ?? null;

  useEffect(() => {
    if (operation === null) return undefined;
    const read = (): void => {
      setNowMs(store.getState(robot.id)?.t_ms ?? 0);
    };
    read();
    const id = setInterval(read, 200);
    return () => {
      clearInterval(id);
    };
  }, [store, robot.id, operation]);

  if (operation !== null) {
    const elapsedS = Math.max(0, (nowMs - operation.started_ms) / 1000);
    const fraction = Math.min(1, operation.timeout_s > 0 ? elapsedS / operation.timeout_s : 1);
    return (
      <div
        className="control-row"
        data-testid="operation-status"
        data-pending="true"
        data-kind={operation.kind}
      >
        <span>{OPERATION_WORDS[operation.kind]}</span>
        <div
          className="control-progress"
          role="progressbar"
          aria-label={`${OPERATION_NAMES[operation.kind]}: time used`}
          aria-valuemin={0}
          aria-valuemax={Math.round(operation.timeout_s)}
          aria-valuenow={Math.round(Math.min(elapsedS, operation.timeout_s))}
          data-testid="operation-progress"
        >
          <div className="control-progress__bar" style={{ width: `${String(fraction * 100)}%` }} />
        </div>
        <span className="control-note">up to {operation.timeout_s.toFixed(0)} s</span>
      </div>
    );
  }

  let last: { op: OperationInfo['kind']; ok: boolean; code: string | null } | null = null;
  for (let i = events.length - 1; i >= 0; i -= 1) {
    const e = events[i];
    if (e?.kind === 'operation' && e.robot_id === robot.id && e.data.what !== 'started') {
      last = { op: e.data.op, ok: e.data.what === 'succeeded', code: e.data.code };
      break;
    }
  }
  if (last === null) {
    return (
      <p className="control-note" data-testid="operation-status" data-pending="false">
        No operation yet.
      </p>
    );
  }
  const name = OPERATION_NAMES[last.op];
  return (
    <p
      className="control-note"
      data-testid="operation-status"
      data-pending="false"
      data-result={last.ok ? 'succeeded' : 'failed'}
      data-code={last.code ?? ''}
    >
      {last.ok ? `${name} succeeded.` : `${name} failed: ${codeWords(last.code)}.`}
    </p>
  );
}

const SPEED_MIN_PERCENT = 5;
const SPEED_MAX_PERCENT = 100;

function SpeedControl({
  robot,
  summary,
  disabled,
  send,
}: {
  robot: RobotDescriptor;
  summary: ControlSummary | null;
  disabled: boolean;
  send: <T>(method: 'POST' | 'PUT', path: string, body?: unknown) => Promise<T | null>;
}): ReactElement {
  const serverPercent = Math.round((summary?.speedFraction ?? 0.25) * 100);
  const [percent, setPercent] = useState(serverPercent);
  const [setting, setSetting] = useState<SpeedSetting | null>(null);
  const dragging = useRef(false);
  const latest = useRef(percent);
  const sent = useRef(serverPercent);

  // Follow the server's value except while this tab is moving the slider.
  useEffect(() => {
    if (dragging.current) return;
    setPercent(serverPercent);
    latest.current = serverPercent;
    sent.current = serverPercent;
  }, [serverPercent]);

  const release = (): void => {
    dragging.current = false;
    const value = latest.current;
    if (value === sent.current || disabled) return;
    sent.current = value;
    void send<SpeedSetting>('PUT', `/robots/${encodeURIComponent(robot.id)}/speed`, {
      fraction: value / 100,
    }).then((result) => {
      if (result !== null) {
        setSetting(result);
        return;
      }
      // Refused or unanswered: show the server's value again, and do not send it again.
      setPercent(serverPercent);
      latest.current = serverPercent;
      sent.current = serverPercent;
    });
  };

  const fraction = percent / 100;
  const shown =
    setting !== null && Math.abs(setting.fraction - fraction) < 1e-9
      ? setting
      : {
          fraction,
          joint_speed_deg_s: fraction * robot.joint_speed_cap_deg_s,
          tool_speed_mm_s: fraction * robot.tool_speed_cap_mm_s,
        };

  return (
    <div className="control-section">
      <div
        className="control-speed"
        onPointerDown={() => {
          dragging.current = true;
        }}
        onPointerUp={release}
        onPointerCancel={release}
        onKeyUp={release}
      >
        <span data-testid="speed-slider" data-fraction={fraction.toFixed(2)}>
          <Slider
            label="Dashboard move speed"
            value={percent}
            min={SPEED_MIN_PERCENT}
            max={SPEED_MAX_PERCENT}
            unit="%"
            disabled={disabled}
            onChange={(value) => {
              dragging.current = true;
              latest.current = value;
              setPercent(value);
            }}
          />
        </span>
        <span
          className="control-note"
          data-testid="speed-readout"
          data-fraction={fraction.toFixed(2)}
        >
          {Math.round(fraction * 100)} %: joints up to {shown.joint_speed_deg_s.toFixed(1)} deg/s,
          tool up to {shown.tool_speed_mm_s.toFixed(1)} mm/s
        </span>
      </div>
    </div>
  );
}
