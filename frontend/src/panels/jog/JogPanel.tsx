import { useEffect, useRef, useState, type ReactElement } from 'react';
import { ApiError } from '../../api/client.ts';
import type {
  CartesianStepRequest,
  MotionState,
  Plan,
  RobotDescriptor,
  RobotState,
} from '../../api/types.ts';
import { Button, SegmentedControl } from '../../components/controls.tsx';
import { HoldButton } from '../../components/HoldButton.tsx';
import { Panel } from '../../components/display.tsx';
import { abortAllHolds } from '../../hold/holdToRun.ts';
import { useApi, useBootstrap, useConnection, useLiveStore, useRobot } from '../../live/hooks.ts';
import { useMotionAccess, type MotionAccess } from './access.ts';
import { LimitsSection } from './LimitsSection.tsx';
import { voidWords } from '../points/text.ts';
import { END_REASON_WORDS, HINT_HEARTBEAT_TIMING, HINT_PLANNING, PLAN_NOT_READY } from './text.ts';
import '../control/control.css';
import './jog.css';

export interface JogPanelProps {
  robot: RobotDescriptor;
}

/** How long a step plan may take to become ready before it is dropped (`M5` 8). */
export const PLAN_READY_WITHIN_MS = 2000;
const PLAN_POLL_MS = 100;

type Frame = 'base' | 'gripper';
const FRAME_OPTIONS = [
  { value: 'base', label: 'Base' },
  { value: 'gripper', label: 'Gripper' },
] as const;
const LINEAR_SIZES = [1, 5, 10] as const;
const ANGULAR_SIZES = [1, 5] as const;
const AXES = [
  { axis: 'x', label: 'X', unit: 'mm' },
  { axis: 'y', label: 'Y', unit: 'mm' },
  { axis: 'z', label: 'Z', unit: 'mm' },
  { axis: 'rx', label: 'Rx', unit: 'deg' },
  { axis: 'ry', label: 'Ry', unit: 'deg' },
  { axis: 'rz', label: 'Rz', unit: 'deg' },
] as const;

function messageOf(error: unknown): { code: string; message: string } {
  if (error instanceof ApiError) return { code: error.body.code, message: error.body.message };
  return { code: 'internal', message: 'The request failed.' };
}

function nowMs(): number {
  return performance.now();
}

function sleepMs(ms: number): Promise<void> {
  return new Promise((resolve) => {
    setTimeout(resolve, ms);
  });
}

interface PlanView {
  /** `none`, `planning`, a plan status, `not_ready` or `error`. */
  status: string;
  plan: Plan | null;
  note: string | null;
  refusal: { code: string; message: string } | null;
}

const NO_PLAN: PlanView = { status: 'none', plan: null, note: null, refusal: null };

/**
 * Jog and Cartesian steps (`M5` 8). Joint jog is hold-to-run: one `motion_start` at the press,
 * a heartbeat every interval while held, one `motion_stop` at the release. A step is one click:
 * a plan is requested, and when it is ready within 2 s it is started with one `motion_start`.
 * Nothing is ever queued or sent twice, and no key starts a motion.
 */
export function JogPanel({ robot }: JogPanelProps): ReactElement {
  const store = useLiveStore();
  const jog = useMotionAccess(robot, 'jog');
  const step = useMotionAccess(robot, 'step');
  const [holdingKey, setHoldingKey] = useState<string | null>(null);
  const [planning, setPlanning] = useState(false);
  const [motion, setMotion] = useState<MotionState | null>(null);
  const controlSocket = useConnection().control;

  // A motion's state arrives on the control socket only. Once the socket has closed, "Moving." or
  // "Stopping." can no longer be known to be true, so the status goes back to "No motion yet."
  const [seenSocket, setSeenSocket] = useState(controlSocket);
  if (seenSocket !== controlSocket) {
    setSeenSocket(controlSocket);
    if (controlSocket !== 'open') setMotion(null);
  }

  useEffect(
    () =>
      store.onMotionState(robot.id, (message) => {
        setMotion(message);
      }),
    [store, robot.id],
  );

  return (
    <Panel title="Jog and steps" className="span-8" data-testid="panel-jog">
      <div className="jog-panel">
        <JointSection
          robot={robot}
          access={jog}
          holdingKey={holdingKey}
          setHoldingKey={setHoldingKey}
          planning={planning}
        />
        <StepSection
          robot={robot}
          access={step}
          holding={holdingKey !== null}
          planning={planning}
          setPlanning={setPlanning}
        />
        <MotionStatus motion={motion} />
        <LimitsSection robot={robot} />
      </div>
    </Panel>
  );
}

/* Joint jog ------------------------------------------------------------------------------- */

function JointSection({
  robot,
  access,
  holdingKey,
  setHoldingKey,
  planning,
}: {
  robot: RobotDescriptor;
  access: MotionAccess;
  holdingKey: string | null;
  setHoldingKey: (key: string | null) => void;
  planning: boolean;
}): ReactElement {
  const bootstrap = useBootstrap();
  const heartbeatMs = bootstrap?.control.heartbeat_interval_ms ?? 100;
  // The page ends a press that stalls for half-way between the heartbeat interval and the server's
  // heartbeat timeout: the server would stop the motion at the timeout, so the page must not be
  // the later one. A timeout that is not above the interval leaves no such limit: no jog then.
  const heartbeatTimeoutMs = bootstrap?.control.heartbeat_timeout_ms ?? 300;
  const timingProblem = heartbeatTimeoutMs > heartbeatMs ? null : HINT_HEARTBEAT_TIMING;
  // With a timing problem every jog button is disabled and no press can start, so the limit is
  // never used; it only has to be one the hold controller accepts when it is built.
  const stallLimitMs =
    timingProblem === null ? (heartbeatMs + heartbeatTimeoutMs) / 2 : heartbeatMs * 2;
  const inForceKey = useRobot(robot.id, inForceKeyOf, 4);
  const inForce = JSON.parse(inForceKey) as InForce;
  const reason = access.blocked ?? timingProblem ?? (planning ? HINT_PLANNING : access.busy);
  return (
    <div className="control-section" data-testid="jog-section">
      <h3 className="control-section__title">Joint jog</h3>
      <p className="control-note">
        Hold a button to move a joint. The motion stops when you let go.
      </p>
      <p className="control-note" data-testid="jog-in-force">
        <span data-testid="jog-tool-reach" data-value={inForce.reachMm ?? ''}>
          Tool reach in use: {inForce.reachMm === null ? 'unknown' : `${fmt(inForce.reachMm)} mm`}.
        </span>{' '}
        <span
          data-testid="jog-calibration"
          data-applied={inForce.applied === null ? '' : String(inForce.applied)}
        >
          Motion calibration:{' '}
          {inForce.applied === null ? 'unknown' : inForce.applied ? 'applied' : 'provisional'}.
        </span>{' '}
        <span data-testid="jog-speed-basis">
          Jog speeds below are at Dashboard move speed{' '}
          {inForce.fraction === null
            ? 'unknown'
            : `${String(Math.round(inForce.fraction * 100))} %`}
          .
        </span>
      </p>
      <div className="jog-joints">
        {robot.joints.map((joint) => {
          const buttons = ([-1, 1] as const).map((direction) => {
            const key = `j${String(joint.index)}-${direction < 0 ? 'minus' : 'plus'}`;
            const mine = holdingKey === key;
            // The held button must survive its own motion and the robot state it causes.
            const stateOk = access.state === 'enabled_idle' || access.state === 'streaming';
            const disabled =
              access.blocked !== null ||
              timingProblem !== null ||
              (mine ? !stateOk : access.busy !== null || planning || holdingKey !== null);
            return (
              <JogButton
                key={key}
                robotId={robot.id}
                testKey={key}
                joint={joint.index}
                direction={direction}
                disabled={disabled}
                heartbeatMs={heartbeatMs}
                stallLimitMs={stallLimitMs}
                onHolding={setHoldingKey}
              />
            );
          });
          return (
            <div className="jog-joint" key={joint.index}>
              <span className="jog-joint__name">{joint.name}</span>
              <div className="jog-joint__buttons">{buttons}</div>
              <JointSpeed index={joint.index} inForce={inForce} />
            </div>
          );
        })}
      </div>
      {reason !== null && (
        <p className="control-hint" data-testid="jog-hint">
          {reason}
        </p>
      )}
    </div>
  );
}

/** What is in force for jogging, from the robot's newest state (ruling 71, F11 and F12). */
interface InForce {
  /** Each joint's jog cap, deg/s, before the Dashboard move speed; null until known. */
  caps: number[] | null;
  fraction: number | null;
  reachMm: number | null;
  /** True: the applied motion calibration; false: the provisional one; null before any state. */
  applied: boolean | null;
}

function inForceKeyOf(state: RobotState | null): string {
  const control = state?.control;
  return JSON.stringify({
    caps: control?.jog_caps_deg_s ?? null,
    fraction: control?.speed_fraction ?? null,
    reachMm: control?.tool_reach_mm ?? null,
    applied: control?.calibration_applied ?? null,
  } satisfies InForce);
}

const fmt = (value: number): string => String(Math.round(value * 10) / 10);

function JointSpeed({ index, inForce }: { index: number; inForce: InForce }): ReactElement {
  const cap = inForce.caps?.[index - 1];
  const speed = cap === undefined || inForce.fraction === null ? null : cap * inForce.fraction;
  return (
    <span
      className="jog-joint__speed"
      data-testid={`jog-speed-j${String(index)}`}
      data-deg-s={speed === null ? '' : speed.toFixed(2)}
    >
      {speed === null ? 'speed unknown' : `${fmt(speed)} deg/s`}
    </span>
  );
}

interface JogButtonProps {
  robotId: string;
  testKey: string;
  joint: number;
  direction: -1 | 1;
  disabled: boolean;
  heartbeatMs: number;
  stallLimitMs: number;
  onHolding: (key: string | null) => void;
}

function JogButton({
  robotId,
  testKey,
  joint,
  direction,
  disabled,
  heartbeatMs,
  stallLimitMs,
  onHolding,
}: JogButtonProps): ReactElement {
  const store = useLiveStore();
  const motionId = useRef<string | null>(null);

  // A refused or ended motion ends the press, so a refused jog never starts later.
  useEffect(
    () =>
      store.onMotionState(robotId, (message) => {
        if (message.motion_id !== motionId.current) return;
        if (message.status === 'refused' || message.status === 'ended') abortAllHolds();
      }),
    [store, robotId],
  );

  const onStart = (): void => {
    onHolding(testKey);
    motionId.current = store.startMotion(robotId, { kind: 'joint_jog', joint, direction });
    // No motion was started (the control socket is closed): end the press, send nothing more.
    if (motionId.current === null) abortAllHolds();
  };
  const onHeartbeat = (): void => {
    const id = motionId.current;
    // A heartbeat that cannot be sent ends the press.
    if (id === null || !store.motionHeartbeat(robotId, id)) abortAllHolds();
  };
  const onStop = (reason: string): void => {
    const id = motionId.current;
    motionId.current = null;
    onHolding(null);
    if (id !== null) store.stopMotion(robotId, id, reason);
  };

  return (
    <HoldButton
      data-testid={`jog-${testKey}`}
      description={`Jog joint ${String(joint)} ${direction < 0 ? 'negative' : 'positive'}`}
      disabled={disabled}
      heartbeatIntervalMs={heartbeatMs}
      stallLimitMs={stallLimitMs}
      onStart={onStart}
      onHeartbeat={onHeartbeat}
      onStop={onStop}
    >
      {`J${String(joint)} ${direction < 0 ? '−' : '+'}`}
    </HoldButton>
  );
}

/* Cartesian steps ------------------------------------------------------------------------- */

function StepSection({
  robot,
  access,
  holding,
  planning,
  setPlanning,
}: {
  robot: RobotDescriptor;
  access: MotionAccess;
  holding: boolean;
  planning: boolean;
  setPlanning: (value: boolean) => void;
}): ReactElement {
  const api = useApi();
  const store = useLiveStore();
  const [frame, setFrame] = useState<Frame>('base');
  const [linearMm, setLinearMm] = useState<number>(1);
  const [angularDeg, setAngularDeg] = useState<number>(1);
  const [view, setView] = useState<PlanView>(NO_PLAN);
  const alive = useRef(true);
  const pressed = useRef(false);
  const accessRef = useRef(access);
  useEffect(() => {
    accessRef.current = access;
  });
  useEffect(() => {
    alive.current = true;
    return () => {
      alive.current = false;
    };
  }, []);

  const base = `/robots/${encodeURIComponent(robot.id)}/plans`;
  const disabled = access.blocked !== null || access.busy !== null || planning || holding;
  const reason = access.blocked ?? (planning ? HINT_PLANNING : access.busy);

  /** One click: plan, wait up to 2 s for `ready`, start it once; otherwise delete the plan. */
  const runStep = async (request: CartesianStepRequest): Promise<void> => {
    setPlanning(true);
    setView({ ...NO_PLAN, status: 'planning' });
    let plan: Plan | null = null;
    try {
      const deadline = nowMs() + PLAN_READY_WITHIN_MS;
      plan = await api.send<Plan>('POST', base, request);
      while (alive.current && plan.status === 'planning' && nowMs() < deadline) {
        await sleepMs(PLAN_POLL_MS);
        plan = await api.get<Plan>(`${base}/${encodeURIComponent(plan.plan_id)}`);
      }
      if (!alive.current) return;
      const result = plan;
      if (result.status === 'refused') {
        setView({ status: 'refused', plan: result, note: null, refusal: result.refusal });
        return;
      }
      const stillAllowed = accessRef.current.blocked === null && accessRef.current.busy === null;
      if (result.status === 'ready' && stillAllowed) {
        const id = store.startMotion(robot.id, { kind: 'plan', plan_id: result.plan_id });
        if (id !== null) {
          setView({ status: 'ready', plan: result, note: null, refusal: null });
          return;
        }
      }
      // Not ready in time, void, or no longer allowed: drop the plan and say to click again.
      const note = result.status === 'void' ? voidWords(result.void_reason) : PLAN_NOT_READY;
      void api.send('DELETE', `${base}/${encodeURIComponent(result.plan_id)}`).catch(() => {
        /* the plan expires by itself */
      });
      setView({ status: 'not_ready', plan: result, note, refusal: null });
    } catch (error) {
      if (!alive.current) return;
      if (plan !== null && plan.status === 'planning') {
        void api.send('DELETE', `${base}/${encodeURIComponent(plan.plan_id)}`).catch(() => {
          /* the plan expires by itself */
        });
      }
      setView({ status: 'error', plan: null, note: null, refusal: messageOf(error) });
    } finally {
      if (alive.current) setPlanning(false);
    }
  };

  const click = (axis: (typeof AXES)[number], direction: -1 | 1): void => {
    const linear = axis.unit === 'mm';
    void runStep({
      kind: 'cartesian_step',
      frame: frame === 'base' ? 'base' : 'tool',
      axis: axis.axis,
      direction,
      step: linear ? linearMm : angularDeg,
    });
  };

  return (
    <div className="control-section" data-testid="step-section">
      <h3 className="control-section__title">Cartesian steps</h3>
      <div className="jog-step-options">
        <span data-testid="step-frame" data-value={frame}>
          <SegmentedControl
            label="Frame"
            value={frame}
            options={FRAME_OPTIONS}
            onChange={setFrame}
            disabled={planning}
          />
        </span>
        <span data-testid="step-size-linear" data-value={String(linearMm)}>
          <SegmentedControl
            label="Linear step (mm)"
            value={String(linearMm)}
            options={LINEAR_SIZES.map((s) => ({ value: String(s), label: `${String(s)} mm` }))}
            onChange={(v) => {
              setLinearMm(Number(v));
            }}
            disabled={planning}
          />
        </span>
        <span data-testid="step-size-angular" data-value={String(angularDeg)}>
          <SegmentedControl
            label="Angular step (deg)"
            value={String(angularDeg)}
            options={ANGULAR_SIZES.map((s) => ({ value: String(s), label: `${String(s)} deg` }))}
            onChange={(v) => {
              setAngularDeg(Number(v));
            }}
            disabled={planning}
          />
        </span>
      </div>
      <div className="jog-steps">
        {AXES.map((axis) => (
          <div className="jog-joint" key={axis.axis}>
            <span className="jog-joint__name">{axis.label}</span>
            <div className="jog-joint__buttons">
              {([-1, 1] as const).map((direction) => (
                <Button
                  key={direction}
                  data-testid={`step-${axis.axis}-${direction < 0 ? 'minus' : 'plus'}`}
                  disabled={disabled}
                  onPointerDown={(e) => {
                    // Only a real pointer press arms the click that follows it.
                    pressed.current = e.isPrimary && e.button === 0;
                  }}
                  onKeyDown={() => {
                    pressed.current = false;
                  }}
                  onBlur={() => {
                    pressed.current = false;
                  }}
                  onClick={() => {
                    // A click with no pointer press behind it (keyboard, element.click()) does nothing.
                    if (!pressed.current) return;
                    pressed.current = false;
                    click(axis, direction);
                  }}
                >
                  {`${axis.label} ${direction < 0 ? '−' : '+'}`}
                </Button>
              ))}
            </div>
          </div>
        ))}
      </div>
      <p className="control-note" data-testid="mouse-only-note">
        Steps and jogging need the mouse or touch. Keys do not move the arm.
      </p>
      {reason !== null && (
        <p className="control-hint" data-testid="step-hint">
          {reason}
        </p>
      )}
      <PlanResult view={view} />
    </div>
  );
}

function PlanResult({ view }: { view: PlanView }): ReactElement {
  const summary = view.plan?.summary ?? null;
  let text = 'No step planned yet.';
  if (view.status === 'planning') text = 'Planning the step.';
  else if (view.status === 'refused') text = 'The step was refused.';
  else if (view.status === 'error') text = 'The step could not be planned.';
  else if (view.status === 'not_ready') text = view.note ?? PLAN_NOT_READY;
  else if (view.plan !== null) {
    text = `Plan ${view.plan.status}`;
    if (summary !== null) {
      text += `: ${summary.duration_s.toFixed(1)} s at ${summary.tool_speed_mm_s.toFixed(1)} mm/s tool speed`;
    }
    text += '.';
  }
  return (
    <>
      <p className="control-note" data-testid="plan-status" data-status={view.status}>
        {text}
      </p>
      {view.refusal !== null && (
        <p
          className="control-note jog-refusal"
          role="alert"
          data-testid="plan-refusal"
          data-code={view.refusal.code}
        >
          {view.refusal.message}
        </p>
      )}
    </>
  );
}

/* Motion status --------------------------------------------------------------------------- */

function MotionStatus({ motion }: { motion: MotionState | null }): ReactElement {
  let text = 'No motion yet.';
  if (motion !== null) {
    if (motion.status === 'started') text = 'Moving.';
    else if (motion.status === 'stopping') text = 'Stopping.';
    else if (motion.status === 'refused') text = motion.message || 'The motion was refused.';
    else text = motion.end_reason === null ? 'Ended.' : END_REASON_WORDS[motion.end_reason];
  }
  return (
    <p
      className="control-note"
      role="status"
      data-testid="motion-status"
      data-status={motion?.status ?? 'none'}
      data-end-reason={motion?.end_reason ?? ''}
      data-code={motion?.code ?? ''}
    >
      {text}
    </p>
  );
}
