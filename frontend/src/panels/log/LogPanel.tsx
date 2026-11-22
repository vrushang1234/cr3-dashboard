import { useMemo, useState, type ReactElement } from 'react';
import type { Event } from '../../api/types.ts';
import { SegmentedControl, Toggle } from '../../components/controls.tsx';
import { LogList, type LogEntry } from '../../components/LogList.tsx';
import { Panel } from '../../components/display.tsx';
import { useEvents } from '../../live/hooks.ts';

type Filter = 'all' | 'warnings';

function toEntry(event: Event): LogEntry {
  const parsed = Date.parse(event.utc);
  return {
    seq: event.seq,
    timeMs: Number.isNaN(parsed) ? 0 : parsed,
    level: event.level,
    text: event.robot_id === null ? event.message : `${event.robot_id}: ${event.message}`,
    attributes: {
      'data-testid': 'log-entry',
      'data-seq': String(event.seq),
      'data-kind': event.kind,
      'data-level': event.level,
    },
  };
}

/** The event log: the server's events as they arrive, filtered by level and kind. */
export function LogPanel(): ReactElement {
  const events = useEvents();
  const [filter, setFilter] = useState<Filter>('all');
  const [hideExchanges, setHideExchanges] = useState(false);

  const entries = useMemo(
    () =>
      events
        .filter((e) => !(hideExchanges && e.kind === 'exchange'))
        .filter((e) => filter === 'all' || e.level !== 'info')
        .map(toEntry),
    [events, filter, hideExchanges],
  );

  return (
    <Panel
      title="Log"
      className="span-6"
      data-testid="panel-log"
      actions={
        <>
          <span data-testid="log-filter" data-press-free="">
            <SegmentedControl<Filter>
              label="Show"
              hideLabel
              size="sm"
              value={filter}
              onChange={setFilter}
              options={[
                { value: 'all', label: 'All' },
                { value: 'warnings', label: 'Warnings and errors' },
              ]}
            />
          </span>
          <span data-testid="log-exchanges" data-press-free="">
            <Toggle
              label="Hide exchanges"
              checked={hideExchanges}
              onChange={setHideExchanges}
              onText="hidden"
              offText="shown"
            />
          </span>
        </>
      }
    >
      <LogList entries={entries} label="Event log" heightPx={300} />
    </Panel>
  );
}
