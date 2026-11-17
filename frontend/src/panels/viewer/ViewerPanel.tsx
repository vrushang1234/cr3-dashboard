import { useEffect, useRef, useState, type ReactElement, type RefObject } from 'react';
import type { RobotDescriptor, RobotState } from '../../api/types.ts';
import { ArmViewer3D, type ArmViewer3DHandle } from '../../arm/ArmViewer3D.tsx';
import { CR3_URDF_URL } from '../../arm/robotAssets.ts';
import { Badge, Panel } from '../../components/display.tsx';
import { useLiveStore, useStale } from '../../live/hooks.ts';
import { reportVisibility, useOnScreen } from '../../live/visibility.ts';
import './viewer.css';

export interface ViewerPanelProps {
  robot: RobotDescriptor;
}

/** The 3D models this build contains, by the `ui_model` name a robot descriptor gives. */
const MODEL_URLS: Readonly<Record<string, string>> = { cr3: CR3_URDF_URL };

/** The model check passes at most this far apart (PLAN.md item 31). */
export const MODEL_CHECK_LIMIT_MM = 1.0;
const MODEL_CHECK_PERIOD_MS = 500;

export function hasUiModel(robot: RobotDescriptor): boolean {
  return robot.ui_model !== null && robot.ui_model in MODEL_URLS;
}

type CheckStatus = 'ok' | 'warning' | 'not_comparable';

interface CheckResult {
  status: CheckStatus;
  errorMm: number | null;
}

function evaluateCheck(
  state: RobotState | null,
  flangeMm: [number, number, number] | null,
): CheckResult {
  const feedback = state?.feedback ?? null;
  if (feedback === null || flangeMm === null) return { status: 'not_comparable', errorMm: null };
  if (feedback.user_index !== 0 || feedback.tool_index !== 0) {
    return { status: 'not_comparable', errorMm: null };
  }
  const [x, y, z] = feedback.tcp_pose;
  if (x === undefined || y === undefined || z === undefined) {
    return { status: 'not_comparable', errorMm: null };
  }
  const errorMm = Math.hypot(flangeMm[0] - x, flangeMm[1] - y, flangeMm[2] - z);
  return { status: errorMm <= MODEL_CHECK_LIMIT_MM ? 'ok' : 'warning', errorMm };
}

function ModelCheck({
  robotId,
  handle,
}: {
  robotId: string;
  handle: RefObject<ArmViewer3DHandle | null>;
}): ReactElement {
  const store = useLiveStore();
  const [result, setResult] = useState<CheckResult>({ status: 'not_comparable', errorMm: null });
  useEffect(() => {
    const timer = setInterval(() => {
      const next = evaluateCheck(
        store.getState(robotId),
        handle.current?.getFlangePositionMm() ?? null,
      );
      setResult((current) =>
        current.status === next.status && current.errorMm === next.errorMm ? current : next,
      );
    }, MODEL_CHECK_PERIOD_MS);
    return (): void => {
      clearInterval(timer);
    };
  }, [store, robotId, handle]);
  const text =
    result.status === 'not_comparable'
      ? 'Model check: not comparable'
      : `Model check: ${result.errorMm?.toFixed(2) ?? '-'} mm (${result.status})`;
  return (
    <p
      className="viewer-check"
      data-testid="viewer-model-check"
      data-status={result.status}
      data-error-mm={result.errorMm === null ? '' : String(result.errorMm)}
    >
      {text}
    </p>
  );
}

/** The 3D view of the arm, posed from every `state` that has fresh feedback. */
export function ViewerPanel({ robot }: ViewerPanelProps): ReactElement | null {
  const store = useLiveStore();
  const robotId = robot.id;
  const stale = useStale(robotId);
  const handle = useRef<ArmViewer3DHandle | null>(null);
  const bodyRef = useRef<HTMLDivElement>(null);
  const onScreen = useOnScreen(bodyRef);
  const modelUrl = robot.ui_model === null ? undefined : MODEL_URLS[robot.ui_model];

  useEffect(() => {
    reportVisibility(store, 'viewer', onScreen);
    return (): void => {
      reportVisibility(store, 'viewer', false);
    };
  }, [store, onScreen]);

  useEffect(() => {
    const apply = (state: RobotState | null): void => {
      const feedback = state?.feedback;
      if (feedback?.fresh === true) handle.current?.setJointsDeg(feedback.joints_deg);
    };
    apply(store.getState(robotId));
    return store.onState(robotId, apply);
  }, [store, robotId]);

  if (modelUrl === undefined) return null;

  return (
    <Panel
      title="3D view"
      className="span-4"
      data-testid="panel-viewer"
      actions={
        stale ? (
          <span data-testid="viewer-stale">
            <Badge>stale</Badge>
          </span>
        ) : undefined
      }
    >
      <div ref={bodyRef} className="viewer-body">
        <ArmViewer3D ref={handle} urdfUrl={modelUrl} heightPx={300} />
        <ModelCheck robotId={robotId} handle={handle} />
      </div>
    </Panel>
  );
}
