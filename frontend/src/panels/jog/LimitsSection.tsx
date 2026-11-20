import { useId, useState, type ReactElement } from 'react';
import { ApiError } from '../../api/client.ts';
import type { ConfigChange, JointLimitsRequest, RobotDescriptor } from '../../api/types.ts';
import { Button } from '../../components/controls.tsx';
import { useApi } from '../../live/hooks.ts';
import { useControlAccess } from '../control/access.ts';
import { motionCapability } from './access.ts';
import { LIMITS_NOTE } from './text.ts';
import '../control/control.css';
import '../record/record.css';
import './jog.css';

function parse(text: string): number | null {
  if (text.trim() === '') return null;
  const value = Number(text);
  return Number.isFinite(value) ? value : null;
}

/**
 * The soft joint limits read from DobotStudio Pro (`core.md` 5: `joint_limits_deg`). Shown while
 * any joint has none configured, or on request. A joint with no limit configured starts with empty
 * fields (the model's ceilings are never pre-filled: ruling 98); a configured one shows its limits.
 * Saving first shows the numbers back and asks for confirmation. It only writes the configuration
 * file; the values take effect after a restart, and nothing is sent to the robot.
 */
export function LimitsSection({ robot }: { robot: RobotDescriptor }): ReactElement {
  const api = useApi();
  const access = useControlAccess(robot);
  const idPrefix = useId();
  const notConfigured = robot.joints.some((j) => !j.limits_configured);
  const [requested, setRequested] = useState(false);
  const [values, setValues] = useState<string[][]>(() =>
    robot.joints.map((j) =>
      j.limits_configured ? [String(j.limit_lower_deg), String(j.limit_upper_deg)] : ['', ''],
    ),
  );
  const [confirming, setConfirming] = useState<number[][] | null>(null);
  const [pending, setPending] = useState(false);
  const [problem, setProblem] = useState<string | null>(null);
  const [saved, setSaved] = useState(false);

  const shown = notConfigured || requested;
  const caps = (['jog', 'step'] as const).map((n) => motionCapability(robot, n));
  const reachable = caps.some(
    (c) => c !== undefined && c.reason !== 'phase_locked' && c.reason !== 'not_implemented',
  );
  const phaseMessage = caps.find((c) => c?.message)?.message ?? 'Not available';
  const blocked = !reachable ? phaseMessage : access.hint;

  const review = (): void => {
    const pairs: number[][] = [];
    for (const [i, joint] of robot.joints.entries()) {
      const lower = parse(values[i]?.[0] ?? '');
      const upper = parse(values[i]?.[1] ?? '');
      if (lower === null || upper === null) {
        setProblem(`Enter a number for both limits of ${joint.name}.`);
        return;
      }
      if (lower >= upper) {
        setProblem(`${joint.name}: the lower limit must be below the upper limit.`);
        return;
      }
      if (lower < joint.ceiling_lower_deg || upper > joint.ceiling_upper_deg) {
        setProblem(
          `${joint.name}: limits must stay within ${String(joint.ceiling_lower_deg)} to ${String(joint.ceiling_upper_deg)} deg.`,
        );
        return;
      }
      pairs.push([lower, upper]);
    }
    setProblem(null);
    setSaved(false);
    setConfirming(pairs);
  };

  const save = (pairs: number[][]): void => {
    setConfirming(null);
    setPending(true);
    void api
      .send<ConfigChange>('PUT', `/robots/${encodeURIComponent(robot.id)}/config/joint-limits`, {
        joint_limits_deg: pairs,
      } satisfies JointLimitsRequest)
      .then(() => {
        setSaved(true);
      })
      .catch((error: unknown) => {
        setProblem(error instanceof ApiError ? error.body.message : 'The request failed.');
      })
      .finally(() => {
        setPending(false);
      });
  };

  return (
    <div className="control-section" data-testid="limits-section">
      <div className="control-row">
        <h3 className="control-section__title">Joint limits</h3>
        {!notConfigured && (
          <Button
            size="sm"
            data-testid="limits-toggle"
            data-press-free=""
            aria-expanded={shown}
            onClick={() => {
              setRequested((v) => !v);
            }}
          >
            {shown ? 'Hide' : 'Show'}
          </Button>
        )}
      </div>
      {shown && (
        <>
          <p className="control-note">
            Enter the soft limits read in DobotStudio Pro, in degrees. No motion is possible until
            they are configured.
          </p>
          <div className="jog-limits">
            {robot.joints.map((joint, i) => (
              <div className="jog-limits__joint" key={joint.index}>
                <span className="jog-joint__name">{joint.name}</span>
                {(['lower', 'upper'] as const).map((side, s) => (
                  <div className="text-field" key={side}>
                    <label htmlFor={`${idPrefix}-${String(joint.index)}-${side}`}>
                      {side === 'lower' ? 'Lower (deg)' : 'Upper (deg)'}
                    </label>
                    <input
                      id={`${idPrefix}-${String(joint.index)}-${side}`}
                      type="number"
                      inputMode="decimal"
                      step="any"
                      data-testid={`limits-j${String(joint.index)}-${side}`}
                      value={values[i]?.[s] ?? ''}
                      onChange={(e) => {
                        setConfirming(null);
                        setValues((current) =>
                          current.map((row, r) =>
                            r === i ? row.map((v, c) => (c === s ? e.target.value : v)) : row,
                          ),
                        );
                      }}
                    />
                  </div>
                ))}
              </div>
            ))}
          </div>
          {confirming !== null && (
            <div data-testid="limits-confirm">
              <p className="control-note">
                These limits will be saved. Check every number against DobotStudio Pro.
              </p>
              <ul className="jog-limits-review">
                {robot.joints.map((joint, i) => (
                  <li key={joint.index}>
                    {joint.name}: {String(confirming[i]?.[0])} to {String(confirming[i]?.[1])} deg
                  </li>
                ))}
              </ul>
              <div className="control-row">
                <Button
                  data-testid="limits-confirm-save"
                  disabled={blocked !== null || pending}
                  onClick={() => {
                    save(confirming);
                  }}
                >
                  Confirm and save
                </Button>
                <Button
                  data-testid="limits-confirm-back"
                  data-press-free=""
                  onClick={() => {
                    setConfirming(null);
                  }}
                >
                  Back
                </Button>
              </div>
            </div>
          )}
          <div className="control-row">
            <Button
              data-testid="limits-save"
              disabled={blocked !== null || pending || confirming !== null}
              onClick={review}
            >
              Save
            </Button>
            {blocked !== null && (
              <span className="control-note" data-testid="limits-hint">
                {blocked}
              </span>
            )}
          </div>
          <p className="control-note" data-testid="limits-note">
            {LIMITS_NOTE}
          </p>
          {problem !== null && (
            <p className="control-note" role="alert" data-testid="limits-problem">
              {problem}
            </p>
          )}
          {saved && (
            <p className="control-note" role="status" data-testid="limits-saved">
              Saved. {LIMITS_NOTE}
            </p>
          )}
        </>
      )}
    </div>
  );
}
