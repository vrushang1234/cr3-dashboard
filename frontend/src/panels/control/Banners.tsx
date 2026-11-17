import { useState, type ReactElement } from 'react';
import { ApiError } from '../../api/client.ts';
import type { RobotDescriptor } from '../../api/types.ts';
import { Button } from '../../components/controls.tsx';
import { Banner } from '../../components/display.tsx';
import { useApi } from '../../live/hooks.ts';
import { useControlAccess, useControlSummary } from './access.ts';
import { causeWords, externalMessage, STOP_PHASE_WORDS } from './text.ts';
import './control.css';

function messageOf(error: unknown): string {
  return error instanceof ApiError ? error.body.message : 'The request failed.';
}

/** Posts one request; the answer or the refusal is shown, and nothing is repeated. */
function useOneShot(path: string): { run: () => void; pending: boolean; error: string | null } {
  const api = useApi();
  const [pending, setPending] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const run = (): void => {
    setPending(true);
    setError(null);
    api.send('POST', path).then(
      () => {
        setPending(false);
      },
      (e: unknown) => {
        setPending(false);
        setError(messageOf(e));
      },
    );
  };
  return { run, pending, error };
}

/** Shown while the Stop latch is set: what the stop sequence is doing, and Clear Stop. */
export function StopStatus({ robot }: { robot: RobotDescriptor }): ReactElement | null {
  const summary = useControlSummary(robot.id);
  const access = useControlAccess(robot);
  const clear = useOneShot(`/robots/${encodeURIComponent(robot.id)}/clear-stop`);
  if (!summary?.latched) return null;
  const phase = summary.phase;
  const canClear =
    phase === 'at_rest' && access.youHold && !clear.pending && (summary.operation ?? null) === null;
  return (
    <div data-testid="stop-status" data-phase={phase ?? ''} data-cause={summary.cause ?? ''}>
      <Banner
        kind="warning"
        title={
          summary.cause === null
            ? 'Stop is set.'
            : `Stop is set because ${causeWords(summary.cause)}.`
        }
        actions={
          <Button data-testid="clear-stop" disabled={!canClear} onClick={clear.run}>
            Clear Stop
          </Button>
        }
      >
        <p className="control-note">
          {phase === null ? 'Waiting for the arm.' : (STOP_PHASE_WORDS[phase] ?? phase)}
        </p>
        {phase !== 'at_rest' && (
          <p className="control-note">Clear Stop is available when the arm is at rest.</p>
        )}
        {phase === 'at_rest' && !access.youHold && access.hint !== null && (
          <p className="control-note">{access.hint}</p>
        )}
        {clear.error !== null && (
          <p className="control-note" role="alert" data-testid="clear-stop-error">
            {clear.error}
          </p>
        )}
      </Banner>
    </div>
  );
}

/** The message of `core.md` 6.2 and the button that acknowledges it. */
export function ExternalBanner({ robot }: { robot: RobotDescriptor }): ReactElement | null {
  const summary = useControlSummary(robot.id);
  const access = useControlAccess(robot);
  const ack = useOneShot(`/robots/${encodeURIComponent(robot.id)}/external-control/acknowledge`);
  if (!summary?.externalLatched) return null;
  return (
    <div data-testid="banner-external" data-reason={summary.externalReason ?? ''}>
      <Banner
        kind="critical"
        title={externalMessage(summary.externalReason)}
        actions={
          <Button
            data-testid="external-acknowledge"
            disabled={!access.youHold || ack.pending}
            onClick={ack.run}
          >
            Acknowledge
          </Button>
        }
      >
        {!access.youHold && access.hint !== null && <p className="control-note">{access.hint}</p>}
        {ack.error !== null && (
          <p className="control-note" role="alert" data-testid="external-error">
            {ack.error}
          </p>
        )}
      </Banner>
    </div>
  );
}
