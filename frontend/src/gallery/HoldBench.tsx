import { useCallback, useState, type ReactElement } from 'react';
import { HoldButton } from '../components/HoldButton.tsx';
import { Button, Toggle } from '../components/controls.tsx';
import { NumericReadout, Panel } from '../components/display.tsx';
import { LogList, type LogEntry } from '../components/LogList.tsx';
import { abortAllHolds, type HoldStopReason } from '../hold/holdToRun.ts';
import type { HoldEvent } from './testApi.ts';

/** Every callback of the bench control, for the browser tests. Module-level, never trimmed. */
const events: HoldEvent[] = [];

export function holdEvents(): HoldEvent[] {
  return events.map((e) => ({ ...e }));
}

export function clearHoldEvents(): void {
  events.length = 0;
}

const SHOWN = 300;

export interface HoldBenchProps {
  onOpenDialog: () => void;
}

/**
 * A HoldButton wired to a recorder instead of a robot. Shows every start, heartbeat and stop
 * with its reason, and the longest gap between heartbeats.
 */
export function HoldBench({ onOpenDialog }: HoldBenchProps): ReactElement {
  const [disabled, setDisabled] = useState(false);
  const [log, setLog] = useState<LogEntry[]>([]);
  const [stats, setStats] = useState({ runs: 0, beats: 0, maxGapMs: 0, last: '—' });

  const record = useCallback((type: HoldEvent['type'], reason?: HoldStopReason): void => {
    const atMs = performance.now();
    const prev = events.at(-1);
    const e: HoldEvent = { seq: events.length, type, atMs };
    if (reason !== undefined) e.reason = reason;
    events.push(e);
    setLog((l) => {
      const text =
        type === 'stop'
          ? `stop: ${reason ?? ''}`
          : type === 'start'
            ? 'start'
            : `heartbeat (+${(atMs - (prev?.atMs ?? atMs)).toFixed(1)} ms)`;
      const next: LogEntry = {
        seq: e.seq,
        timeMs: Date.now(),
        level: type === 'stop' ? 'warning' : type === 'start' ? 'command' : 'info',
        text,
      };
      return [...l.slice(-(SHOWN - 1)), next];
    });
    setStats((s) => {
      if (type === 'start')
        return { runs: s.runs + 1, beats: s.beats, maxGapMs: 0, last: 'running' };
      if (type === 'heartbeat') {
        const gap = prev !== undefined ? atMs - prev.atMs : 0;
        return { ...s, beats: s.beats + 1, maxGapMs: Math.max(s.maxGapMs, gap) };
      }
      return { ...s, last: reason ?? '' };
    });
  }, []);

  return (
    <Panel
      title="Hold-to-run bench"
      className="span-12"
      data-testid="hold-bench-panel"
      actions={
        <>
          <Toggle label="Disable the control" checked={disabled} onChange={setDisabled} />
          <Button
            size="sm"
            onClick={() => {
              window.setTimeout(onOpenDialog, 2000);
            }}
          >
            Open a dialog in 2 s
          </Button>
          <Button
            size="sm"
            onClick={() => {
              window.setTimeout(() => {
                setDisabled(true);
              }, 2000);
            }}
          >
            Disable in 2 s
          </Button>
          <Button
            size="sm"
            onClick={() => {
              window.setTimeout(abortAllHolds, 2000);
            }}
          >
            Abort in 2 s
          </Button>
        </>
      }
    >
      <div className="gallery-bench">
        <div className="gallery-bench__control">
          <HoldButton
            size="lg"
            data-testid="hold-bench"
            description="Bench control: records events, moves nothing"
            disabled={disabled}
            onStart={() => {
              record('start');
            }}
            onHeartbeat={() => {
              record('heartbeat');
            }}
            onStop={(reason) => {
              record('stop', reason);
            }}
          >
            Hold to run
          </HoldButton>
          <p className="gallery-note">
            Press and hold with the mouse. Try: release, drag out of the window, switch tabs,
            right-click, Space/Enter while focused (nothing happens), a second mouse button.
          </p>
        </div>
        <div className="gallery-bench__stats">
          <NumericReadout label="Runs" value={stats.runs} decimals={0} />
          <NumericReadout label="Heartbeats" value={stats.beats} decimals={0} />
          <NumericReadout label="Longest gap" value={stats.maxGapMs} unit="ms" decimals={1} />
          <div className="readout">
            <span className="readout__label">Last stop</span>
            <span className="readout__value" data-testid="hold-last">
              {stats.last}
            </span>
          </div>
        </div>
        <LogList entries={log} label="Hold-to-run events" heightPx={180} />
      </div>
    </Panel>
  );
}
