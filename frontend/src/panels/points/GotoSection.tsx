import { useEffect, useRef, useState, type ReactElement } from 'react';
import type { MotionState, RobotDescriptor } from '../../api/types.ts';
import { HoldButton } from '../../components/HoldButton.tsx';
import { abortAllHolds } from '../../hold/holdToRun.ts';
import { useBootstrap, useConnection, useLiveStore } from '../../live/hooks.ts';
import type { MotionAccess } from '../jog/access.ts';
import { END_REASON_WORDS } from '../jog/text.ts';
import { DROP_CONTINUE_STATES } from './access.ts';
import { useNewEvents } from './events.ts';
import { GOTO_NO_PLAN, GOTO_NOTE, HINT_POINTS_HEARTBEAT_TIMING, voidWords } from './text.ts';
import type { GotoPath } from './types.ts';
import type { GotoPlan, PlanCard } from './useGotoPlan.ts';

type EndReason = NonNullable<MotionState['end_reason']>;

/** After these ends the arm stopped short of the point because the hold ended (`M6` 10). */
const CONTINUE_REASONS: readonly EndReason[] = ['released', 'heartbeat_lost', 'connection_closed'];

export interface GotoSectionProps {
  robot: RobotDescriptor;
  access: MotionAccess;
  goto: GotoPlan;
  holding: boolean;
  setHolding: (value: boolean) => void;
  /** Whether the point of the card still exists: a plan for a deleted point is not asked for. */
  pointExists: (pointId: string) => boolean;
}

function fmt(value: number, places = 1): string {
  return value.toFixed(places);
}

/** The plan card, the hold-to-run button, and the status of the go-to motion. */
export function GotoSection({
  robot,
  access,
  goto,
  holding,
  setHolding,
  pointExists,
}: GotoSectionProps): ReactElement {
  const store = useLiveStore();
  const bootstrap = useBootstrap();
  const controlSocket = useConnection().control;
  const { card, request } = goto;

  const heartbeatMs = bootstrap?.control.heartbeat_interval_ms ?? 100;
  const heartbeatTimeoutMs = bootstrap?.control.heartbeat_timeout_ms ?? 300;
  // The stall limit is the midpoint rule of the jog buttons (ruling 103(b)); a timeout that is
  // not above the interval leaves no limit, and then there is no hold at all.
  const timingProblem = heartbeatTimeoutMs > heartbeatMs ? null : HINT_POINTS_HEARTBEAT_TIMING;
  const stallLimitMs =
    timingProblem === null ? (heartbeatMs + heartbeatTimeoutMs) / 2 : heartbeatMs * 2;

  const holdId = useRef<string | null>(null);
  const lastMotionId = useRef<string | null>(null);
  const run = useRef<{ pointId: string; path: GotoPath } | null>(null);
  const handledEnds = useRef(new Set<string>());
  const [motion, setMotion] = useState<MotionState | null>(null);
  const [arrival, setArrival] = useState<{
    motionId: string;
    errorDeg: number | null;
    fault: boolean;
  } | null>(null);
  const [continueFor, setContinueFor] = useState<{ pointId: string; path: GotoPath } | null>(null);

  // N1 (ruling 100): the status is cleared when the control socket closes.
  const [seenSocket, setSeenSocket] = useState(controlSocket);
  if (seenSocket !== controlSocket) {
    setSeenSocket(controlSocket);
    if (controlSocket !== 'open') setMotion(null);
  }

  /** The first word of an end, from the motion state or the event, decides about continuing. */
  const decide = (motionId: string, endReason: EndReason | null): void => {
    if (motionId !== lastMotionId.current || endReason === null) return;
    if (handledEnds.current.has(motionId)) return;
    handledEnds.current.add(motionId);
    const was = run.current;
    if (was !== null && CONTINUE_REASONS.includes(endReason)) setContinueFor({ ...was });
  };

  useEffect(
    () =>
      store.onMotionState(robot.id, (message) => {
        if (message.motion_id !== lastMotionId.current) return;
        setMotion(message);
        // A refused or ended motion ends the press, so a refused go-to never starts later.
        if (message.status === 'refused' || message.status === 'ended') {
          if (holdId.current === message.motion_id) abortAllHolds();
        }
        if (message.status === 'ended') decide(message.motion_id, message.end_reason);
      }),
    [store, robot.id],
  );

  useNewEvents(robot.id, (event) => {
    if (event.kind !== 'motion' || event.data.what !== 'ended') return;
    if (event.data.motion_id !== lastMotionId.current) return;
    // Ruling 125(e): a motion with a fault is a faulted motion, whatever its end_reason.
    const fault = event.data.fault != null;
    setArrival({
      motionId: event.data.motion_id,
      errorDeg: fault ? null : event.data.arrival_error_deg,
      fault,
    });
    decide(event.data.motion_id, fault ? 'fault' : event.data.end_reason);
  });

  // The one automatic request: once the arm is at rest and this tab still holds the lock. A
  // plan moves nothing; the motion still needs a new press. Asked once per ended motion.
  const canAsk =
    access.youHold && access.atRest && access.state === 'enabled_idle' && access.blocked === null;
  // Dropped, too, when Stop is latched, at an alarm and at Disable (R4C-N3): the page does not ask
  // for a plan by itself minutes after the operator ended the go-to some other way.
  const stillWanted =
    continueFor !== null &&
    access.youHold &&
    (access.state === null || !DROP_CONTINUE_STATES.includes(access.state)) &&
    pointExists(continueFor.pointId);
  if (continueFor !== null && !stillWanted) setContinueFor(null);
  const asked = useRef<object | null>(null);
  useEffect(() => {
    if (continueFor === null || !canAsk || asked.current === continueFor) return;
    asked.current = continueFor;
    request(continueFor.pointId, continueFor.path, true);
    // `request` is recreated each render; the effect is keyed on what decides to ask, and
    // `asked` keeps it to one request per ended motion.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [continueFor, canAsk]);

  const onStart = (): void => {
    const planId = card?.plan?.plan_id;
    setHolding(true);
    if (planId === undefined || card === null) {
      abortAllHolds();
      return;
    }
    const id = store.startMotion(robot.id, { kind: 'plan', plan_id: planId });
    holdId.current = id;
    if (id === null) {
      // Nothing was sent: the plan is not used up (R4C-N4).
      abortAllHolds();
      return;
    }
    goto.started(planId);
    lastMotionId.current = id;
    run.current = { pointId: card.pointId, path: card.path };
    setMotion(null);
    setArrival(null);
    setContinueFor(null);
  };
  const onHeartbeat = (): void => {
    const id = holdId.current;
    // A heartbeat that cannot be sent ends the press.
    if (id === null || !store.motionHeartbeat(robot.id, id)) abortAllHolds();
  };
  const onStop = (reason: string): void => {
    const id = holdId.current;
    holdId.current = null;
    setHolding(false);
    if (id !== null) store.stopMotion(robot.id, id, reason);
  };

  const ready = card?.status === 'ready';
  // "continue" belongs only to the plan asked for after a motion ended short of the point; once
  // that plan has been run (running, done) the button is the plain one again.
  const continuing = card?.continued === true && (ready || card.status === 'running');
  const stateOk = access.state === 'enabled_idle' || access.state === 'streaming';
  const runDisabled =
    access.blocked !== null ||
    timingProblem !== null ||
    (holding ? !stateOk : !(ready && access.busy === null));
  // Why the button is disabled, in words (ruling 152(f)): the access reasons, or no plan to run. A
  // plan that is being checked, void, refused or already run says so on its card.
  const hint =
    access.blocked ??
    timingProblem ??
    (ready ? access.busy : card === null && !holding ? GOTO_NO_PLAN : null);

  return (
    <div className="control-section" data-testid="goto-section">
      <h3 className="control-section__title">Go to a point</h3>
      <p className="control-note">{GOTO_NOTE}</p>
      <PlanCardView card={card} />
      <div className="control-row">
        <HoldButton
          data-testid="goto-run"
          size="lg"
          description="Run the checked path to the point"
          disabled={runDisabled}
          heartbeatIntervalMs={heartbeatMs}
          stallLimitMs={stallLimitMs}
          onStart={onStart}
          onHeartbeat={onHeartbeat}
          onStop={onStop}
        >
          {continuing ? 'Hold to continue' : 'Hold to run'}
        </HoldButton>
        {hint !== null && (
          <p className="control-hint" data-testid="goto-hint">
            {hint}
          </p>
        )}
      </div>
      <GotoStatus motion={motion} arrival={arrival} />
    </div>
  );
}

function PlanCardView({ card }: { card: PlanCard | null }): ReactElement | null {
  const nowMs = useNowMs(card?.status === 'ready');
  if (card === null) return null;
  const plan = card.plan;
  const summary = plan?.summary ?? null;
  let body: ReactElement;
  if (card.status === 'planning') {
    const progress = plan?.progress ?? 0;
    body = (
      <p className="control-note" data-testid="goto-progress" data-progress={String(progress)}>
        Checking the path: {String(Math.round(progress * 100))} %.
      </p>
    );
  } else if (card.status === 'ready' && summary !== null && plan !== null) {
    const left =
      plan.expires_in_s === null
        ? null
        : Math.max(
            0,
            Math.round(
              plan.expires_in_s - (Math.max(nowMs, card.receivedMs) - card.receivedMs) / 1000,
            ),
          );
    body = (
      <p className="control-note" data-testid="goto-summary">
        Path ready: {fmt(summary.duration_s)} s, tool travel {fmt(summary.tool_travel_mm)} mm, tool
        speed {fmt(summary.tool_speed_mm_s)} mm/s, largest joint travel{' '}
        {fmt(Math.max(0, ...summary.joint_travel_deg))} deg
        {left === null ? '.' : `, valid for ${String(left)} s.`}
      </p>
    );
  } else if (card.status === 'void') {
    body = (
      <p
        className="control-note jog-refusal"
        role="alert"
        data-testid="goto-refusal"
        data-code={plan?.void_reason ?? ''}
      >
        {voidWords(plan?.void_reason ?? null)}
      </p>
    );
  } else if (card.status === 'refused' || card.status === 'error') {
    body = (
      <p
        className="control-note jog-refusal"
        role="alert"
        data-testid="goto-refusal"
        data-code={card.refusal?.code ?? ''}
      >
        {card.refusal?.message ?? 'The path was refused.'}
      </p>
    );
  } else if (card.status === 'running') {
    body = <p className="control-note">The path is running.</p>;
  } else {
    body = <p className="control-note">The path was run. Check it again to move again.</p>;
  }
  return (
    <div
      className="goto-plan"
      data-testid="goto-plan"
      data-status={card.status}
      data-point-id={card.pointId}
      data-path={card.path}
    >
      {body}
    </div>
  );
}

/** `performance.now()` as of the last second while `active`, for the count-down. */
function useNowMs(active: boolean): number {
  const [nowMs, setNowMs] = useState(() => performance.now());
  useEffect(() => {
    if (!active) return undefined;
    const timer = setInterval(() => {
      setNowMs(performance.now());
    }, 1000);
    return () => {
      clearInterval(timer);
    };
  }, [active]);
  return nowMs;
}

function GotoStatus({
  motion,
  arrival,
}: {
  motion: MotionState | null;
  arrival: { motionId: string; errorDeg: number | null; fault: boolean } | null;
}): ReactElement {
  let text = 'No go-to motion yet.';
  if (motion !== null) {
    if (motion.status === 'started') text = 'Moving.';
    else if (motion.status === 'stopping') text = 'Stopping.';
    else if (motion.status === 'refused') text = motion.message || 'The motion was refused.';
    else if (motion.end_reason === null) text = 'Ended.';
    else if (arrival?.motionId === motion.motion_id && arrival.fault) text = END_REASON_WORDS.fault;
    else if (
      motion.end_reason === 'arrived' &&
      arrival?.motionId === motion.motion_id &&
      arrival.errorDeg !== null
    ) {
      text = `Arrived (within ${fmt(arrival.errorDeg, 2)} deg).`;
    } else text = END_REASON_WORDS[motion.end_reason];
  }
  return (
    <p
      className="control-note"
      role="status"
      data-testid="goto-status"
      data-status={motion?.status ?? 'none'}
      data-end-reason={motion?.end_reason ?? ''}
      data-code={motion?.code ?? ''}
    >
      {text}
    </p>
  );
}
