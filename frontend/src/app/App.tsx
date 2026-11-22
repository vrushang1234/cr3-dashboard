import { useState, type ReactElement } from 'react';
import type { Bootstrap, RobotDescriptor, RobotStateName } from '../api/types.ts';
import { Select } from '../components/controls.tsx';
import { Badge, Banner, StatusPill } from '../components/display.tsx';
import { StatusIcon, type StatusLevel } from '../components/icons.tsx';
import { useBootstrap, useConnection, useRobot, useStale } from '../live/hooks.ts';
import type { Refusal } from '../live/store.ts';
import { DiagnosticsPanel } from '../panels/log/DiagnosticsPanel.tsx';
import { LogPanel } from '../panels/log/LogPanel.tsx';
import { SelfTestPanel } from '../panels/log/SelfTestPanel.tsx';
import { GripperPanel } from '../panels/gripper/GripperPanel.tsx';
import { PointsPanel } from '../panels/points/PointsPanel.tsx';
import { PlotsPanel } from '../panels/plots/PlotsPanel.tsx';
import { RecordPanel } from '../panels/record/RecordPanel.tsx';
import { useControlAccess, hasPower, powerAvailable } from '../panels/control/access.ts';
import { ExternalBanner, StopStatus } from '../panels/control/Banners.tsx';
import { hasJog, hasPoints } from '../panels/jog/access.ts';
import { JogPanel } from '../panels/jog/JogPanel.tsx';
import { ControlPanel } from '../panels/control/ControlPanel.tsx';
import { EstopOverlay, StopRegion } from '../panels/control/StopControl.tsx';
import { SimulatorPanel } from '../panels/simulator/SimulatorPanel.tsx';
import { HINT_SETTING_UP, STOP_PHASE_WORDS } from '../panels/control/text.ts';
import { StatusPanel } from '../panels/status/StatusPanel.tsx';
import { ViewerPanel } from '../panels/viewer/ViewerPanel.tsx';
import { AppShell } from '../shell/AppShell.tsx';
import { ThemeToggle } from '../shell/ThemeToggle.tsx';
import './app.css';

const STATE_STATUS: Record<RobotStateName, StatusLevel> = {
  enabled_idle: 'good',
  streaming: 'good',
  drag: 'good',
  disabled: 'warning',
  powered_off: 'warning',
  powering_on: 'warning',
  enabled_unclaimed: 'warning',
  paused: 'warning',
  stop_latched: 'warning',
  external_control: 'warning',
  error: 'critical',
  wrong_robot: 'critical',
  disconnected: 'serious',
  not_in_tcp_mode: 'serious',
  queue_move: 'good',
};

const BANNER_STATES: readonly RobotStateName[] = [
  'disconnected',
  'not_in_tcp_mode',
  'wrong_robot',
  'external_control',
];

/** The states of a robot that is not selected that the top bar names (ruling 152(e)). */
const OTHER_ROBOT_STATES: readonly RobotStateName[] = [
  'error',
  'stop_latched',
  'external_control',
  'disconnected',
];

/**
 * One line next to the selector for a robot that is not selected and needs attention: its state is
 * one of `OTHER_ROBOT_STATES`, or its E-stop instruction is up (`estop_required`). The words are the
 * top bar's own state words and the Stop sequence's. Nothing is shown for any other robot.
 */
function OtherRobotState({ robot }: { robot: RobotDescriptor }): ReactElement | null {
  const words = useRobot(
    robot.id,
    (s) => {
      if (s === null) return null;
      const parts: string[] = [];
      if (OTHER_ROBOT_STATES.includes(s.state)) parts.push(s.state.replace(/_/g, ' '));
      if (s.control.stop.phase === 'estop_required') {
        parts.push(STOP_PHASE_WORDS.estop_required ?? '');
      }
      return parts.length === 0 ? null : parts.join('; ');
    },
    5,
  );
  if (words === null) return null;
  return (
    <span
      className="topbar-text topbar-other"
      data-testid="robot-other-state"
      data-robot={robot.id}
    >
      <StatusIcon status="warning" size={14} /> {robot.name}: {words}
    </span>
  );
}

const REFUSAL_TEXT: Record<Refusal['kind'], string> = {
  server_unreachable:
    'The dashboard server is not running. Start it; this page will reconnect by itself.',
  server_restarted: 'The dashboard server was restarted. Reload this page.',
  build_mismatch: 'This page is from an older version of the dashboard. Reload it.',
  schema_mismatch: 'The user interface does not match the server. Run the update script.',
  server_stopped: 'The dashboard server has stopped. This page will reconnect by itself.',
};

function reloadPage(): void {
  location.reload();
}

export function RefusalPage({ refusal }: { refusal: Refusal }): ReactElement {
  return (
    <main className="refusal" data-testid="refusal" data-kind={refusal.kind}>
      <h1>CR3 Dashboard</h1>
      <p>{REFUSAL_TEXT[refusal.kind]}</p>
      {refusal.kind !== 'server_unreachable' && (
        <button
          type="button"
          className="btn btn--primary btn--md"
          data-testid="refusal-reload"
          data-press-free=""
          onClick={reloadPage}
        >
          <span className="btn__label">Reload</span>
        </button>
      )}
    </main>
  );
}

function TopBarStatus({ robot }: { robot: RobotDescriptor }): ReactElement {
  const connection = useConnection();
  const stale = useStale(robot.id);
  const view = useRobot(
    robot.id,
    (s) =>
      s === null
        ? null
        : {
            state: s.state,
            message: s.message,
            mode:
              s.feedback === null
                ? '-'
                : `${String(s.feedback.robot_mode)} ${s.feedback.robot_mode_name}`,
            speed: s.feedback === null ? null : s.feedback.speed_ratio_percent,
          },
    5,
  );
  // useRobot compares by identity; the object above is rebuilt, so this component renders at
  // most 5 times a second, which is enough for the top bar.
  return (
    <>
      <span
        data-testid="topbar-server"
        data-state={connection.telemetry === 'open' ? 'open' : 'closed'}
      >
        <StatusPill
          status={connection.telemetry === 'open' ? 'good' : 'serious'}
          label={connection.telemetry === 'open' ? 'Server connected' : 'Server not connected'}
        />
      </span>
      {view !== null && (
        <>
          <span data-testid="topbar-state" data-state={view.state}>
            <StatusPill status={STATE_STATUS[view.state]} label={view.state.replace(/_/g, ' ')} />
          </span>
          <span data-testid="topbar-message" className="topbar-text">
            {view.message}
          </span>
          <span data-testid="topbar-mode" data-stale={String(stale)} className="topbar-text">
            Mode {view.mode}
          </span>
          <span data-testid="topbar-speed-ratio" data-stale={String(stale)} className="topbar-text">
            Robot speed ratio {view.speed === null ? '-' : `${String(view.speed)}%`}
          </span>
          <TopBarControl robot={robot} />
        </>
      )}
      {robot.simulated && (
        <span data-testid="topbar-sim">
          <Badge>Simulated robot</Badge>
        </span>
      )}
    </>
  );
}

/** Who holds control of the robot (`topbar-control`); "Monitoring only" before Phase 2. */
function TopBarControl({ robot }: { robot: RobotDescriptor }): ReactElement {
  const access = useControlAccess(robot);
  if (!hasPower(robot) || !access.available) {
    return (
      <span data-testid="topbar-control" data-you-hold="false" className="topbar-text">
        Monitoring only
      </span>
    );
  }
  let text = 'Nobody has control';
  if (access.youHold) text = 'You have control';
  else if (access.settingUp) text = HINT_SETTING_UP;
  else if (!access.free) text = `Controlled by ${access.holderLabel ?? 'another tab'}`;
  return (
    <span
      data-testid="topbar-control"
      data-you-hold={String(access.youHold)}
      className="topbar-text"
    >
      {text}
    </span>
  );
}

function RobotBanner({ robot }: { robot: RobotDescriptor }): ReactElement | null {
  const view = useRobot(robot.id, (s) => (s === null ? null : `${s.state}|${s.message}`), 5);
  if (view === null) return null;
  const [state, ...rest] = view.split('|');
  if (state === undefined || !BANNER_STATES.includes(state as RobotStateName)) return null;
  return (
    <div data-testid="banner-robot">
      <Banner kind="critical" title={rest.join('|')} />
    </div>
  );
}

function hasCapability(robot: RobotDescriptor, name: string): boolean {
  return robot.capabilities.some((c) => c.name === name && c.implemented);
}

function Dashboard({ bootstrap }: { bootstrap: Bootstrap }): ReactElement | null {
  const connection = useConnection();
  const [selected, setSelected] = useState<string | null>(null);
  const robot = bootstrap.robots.find((r) => r.id === selected) ?? bootstrap.robots[0];
  if (robot === undefined) return null;
  // BOARD.md ruling 167: only a robot with `power` available has a Stop latch. Stop, its status,
  // Clear Stop and the E-stop instruction are for those robots and no other.
  const commanded = bootstrap.robots.filter(powerAvailable);

  return (
    <AppShell
      title="CR3 Dashboard"
      status={<TopBarStatus key={robot.id} robot={robot} />}
      controls={
        <>
          {bootstrap.robots
            .filter((r) => r.id !== robot.id)
            .map((r) => (
              <OtherRobotState key={`other-${r.id}`} robot={r} />
            ))}
          {bootstrap.robots.length > 1 && (
            <span data-testid="robot-select" data-press-free="">
              <Select
                label="Robot"
                value={robot.id}
                onChange={setSelected}
                options={bootstrap.robots.map((r) => ({ value: r.id, label: r.name }))}
              />
            </span>
          )}
          <span data-testid="theme-toggle" data-press-free="">
            <ThemeToggle />
          </span>
        </>
      }
      stop={
        commanded.length > 0 ? (
          <StopRegion stopped={commanded} total={bootstrap.robots.length} />
        ) : (
          <p className="stop-note" data-testid="stop-region">
            Monitoring only. This dashboard is not controlling the robot. To stop the robot use the
            physical E-stop.
          </p>
        )
      }
      banners={
        <>
          {connection.phase === 'reconnecting' && (
            <div data-testid="banner-connection">
              <Banner
                kind="warning"
                title="Connection to the dashboard server lost. Reconnecting."
              />
            </div>
          )}
          <RobotBanner key={robot.id} robot={robot} />
          {hasPower(robot) && <ExternalBanner key={`external-${robot.id}`} robot={robot} />}
          {powerAvailable(robot) && <StopStatus key={`stopstatus-${robot.id}`} robot={robot} />}
        </>
      }
    >
      {hasPower(robot) && <ControlPanel key={`control-${robot.id}`} robot={robot} />}
      {hasJog(robot) && <JogPanel key={`jog-${robot.id}`} robot={robot} />}
      <ViewerPanel key={`viewer-${robot.id}`} robot={robot} />
      {hasPoints(robot) && <PointsPanel key={`points-${robot.id}`} robot={robot} />}
      {robot.end_effector !== null && <GripperPanel key={`gripper-${robot.id}`} robot={robot} />}
      {hasCapability(robot, 'monitor') && <StatusPanel key={`status-${robot.id}`} robot={robot} />}
      <PlotsPanel key={`plots-${robot.id}`} robot={robot} />
      {hasCapability(robot, 'record') && <RecordPanel key={`record-${robot.id}`} robot={robot} />}
      <LogPanel />
      <DiagnosticsPanel />
      <SelfTestPanel />
      {robot.simulated && <SimulatorPanel key={`sim-${robot.id}`} robot={robot} />}
      {commanded.map((r) => (
        <EstopOverlay key={`estop-${r.id}`} robot={r} many={bootstrap.robots.length > 1} />
      ))}
    </AppShell>
  );
}

export function App(): ReactElement {
  const connection = useConnection();
  const bootstrap = useBootstrap();
  let body: ReactElement;
  if (connection.refusal !== null) {
    body = <RefusalPage refusal={connection.refusal} />;
  } else if (bootstrap === null || connection.phase === 'booting') {
    body = (
      <main className="boot" data-testid="boot">
        <p>Connecting to the dashboard server.</p>
      </main>
    );
  } else {
    body = <Dashboard bootstrap={bootstrap} />;
  }
  return (
    <div className="app-root" data-testid="app" data-phase={connection.phase}>
      {body}
    </div>
  );
}
