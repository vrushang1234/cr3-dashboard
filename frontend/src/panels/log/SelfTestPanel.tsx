import { useEffect, useRef, useState, type ReactElement } from 'react';
import { ApiError } from '../../api/client.ts';
import type { SelfTestCheck, SelfTestRequest, SelfTestStatus } from '../../api/types.ts';
import { Button } from '../../components/controls.tsx';
import { DataTable, type DataColumn } from '../../components/DataTable.tsx';
import { Banner, Meter, Panel, StatusPill } from '../../components/display.tsx';
import type { StatusLevel } from '../../components/icons.tsx';
import { useApi, useSelfTestRunning } from '../../live/hooks.ts';
import '../record/record.css';

export const SELFTEST_DURATION_S = 60;
const POLL_MS = 1000;

const VERDICT_STATUS: Record<'pass' | 'fail' | 'incomplete', StatusLevel> = {
  pass: 'good',
  fail: 'critical',
  incomplete: 'warning',
};

function checkResult(check: SelfTestCheck): string {
  if (check.passed === null) return 'not measured';
  return check.passed ? 'pass' : 'fail';
}

/** The 60 s self-test: run it, watch it, read the verdict. */
export function SelfTestPanel(): ReactElement {
  const api = useApi();
  const storeRunning = useSelfTestRunning();
  const [status, setStatus] = useState<SelfTestStatus | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [starting, setStarting] = useState(false);
  const token = useRef(0);

  const running = storeRunning || (status?.running ?? false) || starting;

  const refresh = (): void => {
    const mine = ++token.current;
    api
      .get<SelfTestStatus>('/selftest')
      .then((s) => {
        if (mine === token.current) setStatus(s);
      })
      .catch(() => {
        /* the next poll asks again */
      });
  };

  // Read the status on mount and whenever the running flag changes (a finished test brings its
  // result), and every second while a test runs.
  useEffect(() => {
    refresh();
    if (!storeRunning) return undefined;
    const timer = setInterval(refresh, POLL_MS);
    return (): void => {
      clearInterval(timer);
    };
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [api, storeRunning]);

  const run = (): void => {
    setError(null);
    setStarting(true);
    const body: SelfTestRequest = { duration_s: SELFTEST_DURATION_S };
    api
      .send<SelfTestStatus>('POST', '/selftest', body)
      .then((s) => {
        setStatus(s);
      })
      .catch((e: unknown) => {
        setError(e instanceof ApiError ? e.body.message : 'The request failed.');
      })
      .finally(() => {
        setStarting(false);
      });
  };

  const latest = status?.latest ?? null;
  const checkColumns: DataColumn<SelfTestCheck>[] = [
    {
      key: 'name',
      header: 'Check',
      render: (c) => (c.robot_id === null ? c.name : `${c.name} (${c.robot_id})`),
    },
    {
      key: 'value',
      header: 'Value',
      render: (c) => (c.value === null ? '-' : c.value.toFixed(2)),
      align: 'right',
    },
    {
      key: 'limit',
      header: 'Limit',
      render: (c) => `${c.limit.toFixed(2)} ${c.unit}`,
      align: 'right',
    },
    { key: 'result', header: 'Result', render: checkResult },
  ];
  const unmet = latest?.conditions.filter((c) => !c.met) ?? [];
  const elapsed = status?.elapsed_s ?? 0;
  const duration = status?.duration_s ?? SELFTEST_DURATION_S;

  return (
    <Panel title="Self-test" className="span-6" data-testid="panel-selftest">
      <div className="record-panel">
        <div className="record-controls">
          <Button variant="primary" data-testid="selftest-run" disabled={running} onClick={run}>
            Run 60 s self-test
          </Button>
        </div>
        {error !== null && (
          <Banner kind="warning" title="The self-test could not start">
            {error}
          </Banner>
        )}
        <div data-testid="selftest-progress" data-running={String(running)}>
          {running ? (
            <>
              <p>Keep this tab in front with the plots and the 3D view visible.</p>
              <Meter
                label="Self-test progress"
                value={Math.min(elapsed, duration)}
                min={0}
                max={duration}
                unit="s"
                decimals={0}
              />
            </>
          ) : (
            <p className="record-note">Not running.</p>
          )}
        </div>
        {latest !== null && !running && (
          <div data-testid="selftest-result" data-verdict={latest.verdict}>
            <StatusPill
              status={VERDICT_STATUS[latest.verdict]}
              label={`Verdict: ${latest.verdict}`}
            />
            <DataTable
              caption="Self-test checks"
              columns={checkColumns}
              rows={latest.checks}
              rowKey={(c) => `${c.name}-${c.robot_id ?? ''}`}
              rowAttributes={(c) => ({ 'data-testid': 'selftest-check', 'data-name': c.name })}
              maxHeightPx={220}
            />
            {unmet.length > 0 && (
              <ul data-testid="selftest-conditions">
                {unmet.map((c) => (
                  <li key={c.name}>
                    Not met: {c.name}. {c.detail}
                  </li>
                ))}
              </ul>
            )}
            <p className="record-note">
              Result file: <span className="record-path">{latest.path}</span>
            </p>
          </div>
        )}
      </div>
    </Panel>
  );
}
