import { useState, type ReactElement } from 'react';
import { ApiError } from '../../api/client.ts';
import type { Alarm, LinkInfo, RobotDescriptor, RobotState } from '../../api/types.ts';
import { Button } from '../../components/controls.tsx';
import { DataTable, type DataColumn } from '../../components/DataTable.tsx';
import {
  BitGrid,
  Badge,
  Meter,
  NumericReadout,
  Panel,
  StatusPill,
} from '../../components/display.tsx';
import type { StatusLevel } from '../../components/icons.tsx';
import { useApi, useConnection, useRobot, useStale } from '../../live/hooks.ts';
import './status.css';

export interface StatusPanelProps {
  robot: RobotDescriptor;
}

const LINK_STATUS: Record<LinkInfo['state'], StatusLevel> = {
  up: 'good',
  connecting: 'warning',
  down: 'serious',
  off: 'neutral',
};

const POSE_NAMES = ['x', 'y', 'z', 'rx', 'ry', 'rz'] as const;
const POSE_UNITS = ['mm', 'mm', 'mm', 'deg', 'deg', 'deg'] as const;

function hexToBits(hex: string | undefined): bigint {
  if (hex === undefined || !/^[0-9a-f]+$/i.test(hex)) return 0n;
  return BigInt(`0x${hex}`);
}

function alarmText(alarm: Alarm): string {
  if (alarm.limit_joint !== null && alarm.limit_side !== null) {
    return `${alarm.description} (J${String(alarm.limit_joint)}, ${alarm.limit_side} side)`;
  }
  return alarm.description;
}

/** A value from `feedback`, with the test hooks of api section 4.2 of the task file. */
function Value({
  testid,
  label,
  value,
  unit,
  decimals,
  stale,
}: {
  testid: string;
  label: string;
  value: number | null;
  unit: string;
  decimals: number;
  stale: boolean;
}): ReactElement {
  return (
    <div
      data-testid={testid}
      data-value={value === null ? '' : String(value)}
      data-stale={stale ? 'true' : 'false'}
    >
      <NumericReadout label={label} value={value} unit={unit} decimals={decimals} stale={stale} />
    </div>
  );
}

function LinkRow({
  testid,
  label,
  link,
  stale,
}: {
  testid: string;
  label: string;
  link: LinkInfo;
  stale: boolean;
}): ReactElement {
  return (
    <div
      className="status-link"
      data-testid={testid}
      data-state={link.state}
      data-stale={String(stale)}
    >
      <StatusPill status={LINK_STATUS[link.state]} label={`${label}: ${link.state}`} />
      <span className="status-link__message">{link.message}</span>
    </div>
  );
}

function Flag({
  testid,
  label,
  on,
  critical = false,
}: {
  testid: string;
  label: string;
  on: boolean;
  critical?: boolean;
}): ReactElement {
  let status: StatusLevel = 'neutral';
  if (on) status = critical ? 'critical' : 'info';
  return (
    <span data-testid={testid} data-on={on ? 'true' : 'false'}>
      <StatusPill status={status} label={`${label}: ${on ? 'on' : 'off'}`} />
    </span>
  );
}

export function StatusPanel({ robot }: StatusPanelProps): ReactElement {
  const robotId = robot.id;
  const api = useApi();
  const state: RobotState | null = useRobot(robotId, (s) => s, 5);
  const feedbackStale = useStale(robotId);
  const connection = useConnection();
  const [refreshError, setRefreshError] = useState<string | null>(null);

  const feedback = state?.feedback ?? null;
  // Values that come from the server itself are stale only when the server's data is
  // (telemetry socket down, or no state message), not when the robot's feedback is not fresh.
  const serverStale =
    feedbackStale && (connection.telemetry !== 'open' || feedback?.fresh === true);
  const stale = feedbackStale;

  const alarms = state?.alarms.items ?? [];
  const alarmColumns: DataColumn<Alarm>[] = [
    { key: 'source', header: 'Source', render: (a) => a.source },
    {
      key: 'joint',
      header: 'Joint',
      render: (a) => (a.joint === null ? '' : `J${String(a.joint)}`),
    },
    { key: 'id', header: 'Id', render: (a) => a.id, align: 'right' },
    { key: 'description', header: 'Description', render: alarmText },
    { key: 'cause', header: 'Cause', render: (a) => a.cause },
    { key: 'solution', header: 'Solution', render: (a) => a.solution },
  ];

  const refreshAlarms = (): void => {
    setRefreshError(null);
    api
      .send('POST', `/robots/${encodeURIComponent(robotId)}/alarms/refresh`)
      .catch((error: unknown) => {
        setRefreshError(error instanceof ApiError ? error.body.message : 'Request failed.');
      });
  };

  const health = state?.health;
  const flags = feedback?.flags;

  return (
    <Panel title="Status" className="span-12" data-testid="panel-status">
      <div className="status-panel">
        <div className="status-joints" role="table" aria-label="Joints">
          {robot.joints.map((joint, i) => {
            const n = joint.index;
            const key = String(n);
            return (
              <div className="status-joint" role="row" key={key}>
                <div className="status-joint__name" role="rowheader">
                  {joint.name}
                  {!joint.limits_configured && <Badge>limits not set</Badge>}
                </div>
                <Value
                  testid={`joint-${key}-angle`}
                  label={`${joint.name} angle`}
                  value={feedback?.joints_deg[i] ?? null}
                  unit="deg"
                  decimals={2}
                  stale={stale}
                />
                <div
                  data-testid={`joint-${key}-travel`}
                  data-limits-configured={String(joint.limits_configured)}
                >
                  <Meter
                    label={`${joint.name} travel`}
                    value={feedback?.joints_deg[i] ?? null}
                    min={joint.limit_lower_deg}
                    max={joint.limit_upper_deg}
                    softMin={joint.limit_lower_deg + joint.margin_deg}
                    softMax={joint.limit_upper_deg - joint.margin_deg}
                    unit="deg"
                    decimals={1}
                    stale={stale}
                  />
                </div>
                <Value
                  testid={`joint-${key}-speed`}
                  label="Speed"
                  value={feedback?.joint_speeds_deg_s[i] ?? null}
                  unit="deg/s"
                  decimals={2}
                  stale={stale}
                />
                <Value
                  testid={`joint-${key}-current`}
                  label="Current"
                  value={feedback?.joint_currents[i] ?? null}
                  unit="raw"
                  decimals={2}
                  stale={stale}
                />
                <Value
                  testid={`joint-${key}-temperature`}
                  label="Temperature"
                  value={feedback?.joint_temperatures_c[i] ?? null}
                  unit="deg C"
                  decimals={1}
                  stale={stale}
                />
              </div>
            );
          })}
        </div>

        <div className="status-tcp">
          {POSE_NAMES.map((name, i) => (
            <Value
              key={name}
              testid={`tcp-${name}`}
              label={name.toUpperCase()}
              value={feedback?.tcp_pose[i] ?? null}
              unit={POSE_UNITS[i] ?? ''}
              decimals={2}
              stale={stale}
            />
          ))}
          <div data-testid="frames" className="status-frames">
            {feedback === null
              ? 'user -, tool -'
              : `user ${String(feedback.user_index)}, tool ${String(feedback.tool_index)}`}
          </div>
        </div>

        <div className="status-flags" data-stale={String(stale)}>
          <Flag testid="flag-enabled" label="Enabled" on={flags?.enabled ?? false} />
          <Flag testid="flag-error" label="Error" on={flags?.error ?? false} critical />
          <Flag testid="flag-drag" label="Drag" on={flags?.drag ?? false} />
          <Flag testid="flag-running" label="Running" on={flags?.running ?? false} />
          <Flag
            testid="flag-queue-running"
            label="Queue running"
            on={flags?.queue_running ?? false}
          />
        </div>

        <div className="status-io">
          <div data-testid="di-grid" data-mask={feedback?.digital_inputs_hex ?? '0000000000000000'}>
            <BitGrid
              title="Digital inputs"
              prefix="DI"
              bits={hexToBits(feedback?.digital_inputs_hex)}
              count={robot.digital_input_count}
              stale={stale}
            />
          </div>
          <div
            data-testid="do-grid"
            data-mask={feedback?.digital_outputs_hex ?? '0000000000000000'}
          >
            <BitGrid
              title="Digital outputs"
              prefix="DO"
              bits={hexToBits(feedback?.digital_outputs_hex)}
              count={robot.digital_output_count}
              stale={stale}
            />
          </div>
        </div>

        <div className="status-alarms">
          <div className="status-alarms__head">
            <h3>Alarms</h3>
            <Button size="sm" data-testid="alarm-refresh" onClick={refreshAlarms}>
              Refresh alarms
            </Button>
            {serverStale && <Badge>stale</Badge>}
            {refreshError !== null && <span role="alert">{refreshError}</span>}
          </div>
          <div data-testid="alarm-list" data-count={String(alarms.length)}>
            <DataTable
              caption="Alarms"
              hideCaption
              columns={alarmColumns}
              rows={alarms}
              rowKey={(a) => `${a.source}-${String(a.joint)}-${String(a.id)}`}
              rowAttributes={(a) => ({ 'data-testid': `alarm-${a.source}-${String(a.id)}` })}
              emptyText="No alarms."
              maxHeightPx={180}
            />
          </div>
        </div>

        <div className="status-links">
          {state !== null && (
            <>
              <LinkRow
                testid="link-dashboard"
                label="Dashboard link"
                link={state.dashboard}
                stale={serverStale}
              />
              <LinkRow
                testid="link-feedback"
                label="Feedback link"
                link={state.feedback_link}
                stale={serverStale}
              />
            </>
          )}
        </div>

        <dl
          className="status-health"
          data-testid="health"
          data-packet-rate-hz={String(health?.packet_rate_hz ?? '')}
          data-lag-ms={String(feedback?.lag_ms ?? '')}
          data-backlog-events={String(health?.backlog_events ?? '')}
          data-resync-events={String(health?.resync_events ?? '')}
          data-reconnects={String(
            health === undefined ? '' : Math.max(0, health.feedback_connections - 1),
          )}
          data-stale={String(serverStale)}
        >
          <div>
            <dt>Packet rate</dt>
            <dd className="num">
              {health === undefined ? '-' : `${health.packet_rate_hz.toFixed(1)} Hz`}
            </dd>
          </div>
          <div>
            <dt>Lag</dt>
            <dd className="num">{feedback === null ? '-' : `${feedback.lag_ms.toFixed(1)} ms`}</dd>
          </div>
          <div>
            <dt>Backlog events</dt>
            <dd className="num">{health?.backlog_events ?? '-'}</dd>
          </div>
          <div>
            <dt>Resync events</dt>
            <dd className="num">{health?.resync_events ?? '-'}</dd>
          </div>
          <div>
            <dt>Reconnects</dt>
            <dd className="num">
              {health === undefined ? '-' : Math.max(0, health.feedback_connections - 1)}
            </dd>
          </div>
        </dl>
      </div>
    </Panel>
  );
}
