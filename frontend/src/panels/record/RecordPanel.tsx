import { useCallback, useEffect, useId, useRef, useState, type ReactElement } from 'react';
import { ApiError } from '../../api/client.ts';
import type { RecordingInfo, RecordingList, RobotDescriptor } from '../../api/types.ts';
import { Button } from '../../components/controls.tsx';
import { ConfirmDialog } from '../../components/ConfirmDialog.tsx';
import { DataTable, type DataColumn } from '../../components/DataTable.tsx';
import { Banner, Panel, StatusPill } from '../../components/display.tsx';
import { useApi, useRobot } from '../../live/hooks.ts';
import './record.css';

export interface RecordPanelProps {
  robot: RobotDescriptor;
}

/** api.md 5.3: StartRecording.label. */
export const LABEL_PATTERN = /^[A-Za-z0-9_-]{1,32}$/;

/** The list shows at most this many recordings, the newest (ruling 160(d)); nothing is deleted. */
export const RECORDINGS_SHOWN_MAX = 50;

function errorText(error: unknown): string {
  return error instanceof ApiError ? error.body.message : 'The request failed.';
}

function formatBytes(bytes: number): string {
  if (bytes < 1024) return `${String(bytes)} B`;
  if (bytes < 1024 * 1024) return `${(bytes / 1024).toFixed(1)} kB`;
  return `${(bytes / (1024 * 1024)).toFixed(1)} MB`;
}

function formatDuration(seconds: number | null): string {
  return seconds === null ? '-' : `${seconds.toFixed(1)} s`;
}

export function RecordPanel({ robot }: RecordPanelProps): ReactElement {
  const api = useApi();
  const robotId = robot.id;
  const base = `/robots/${encodeURIComponent(robotId)}/recordings`;
  const recording = useRobot(robotId, (s) => s?.recording ?? null, 4);
  const active = recording?.status === 'recording' ? recording : null;
  const activeName = active?.name ?? null;

  const labelId = useId();
  const [label, setLabel] = useState('');
  const [items, setItems] = useState<readonly RecordingInfo[]>([]);
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const [toDelete, setToDelete] = useState<RecordingInfo | null>(null);
  const loadToken = useRef(0);

  // The server lists newest first (`core/recording.py`).
  const shown = items.slice(0, RECORDINGS_SHOWN_MAX);
  const notListed = items.length - shown.length;

  const labelValid = label === '' || LABEL_PATTERN.test(label);
  const capability = robot.capabilities.find((c) => c.name === 'record');
  const available = capability?.available ?? false;

  const reload = useCallback((): void => {
    const token = ++loadToken.current;
    api
      .get<RecordingList>(base)
      .then((list) => {
        if (token === loadToken.current) setItems(list.items);
      })
      .catch((e: unknown) => {
        if (token === loadToken.current) setError(errorText(e));
      });
  }, [api, base]);

  // The list is read again on mount and whenever a recording starts or stops.
  useEffect(() => {
    reload();
  }, [reload, activeName]);

  const start = (): void => {
    setError(null);
    setBusy(true);
    api
      .send<RecordingInfo>('POST', base, { label: label === '' ? null : label })
      .then(() => {
        reload();
      })
      .catch((e: unknown) => {
        setError(errorText(e));
      })
      .finally(() => {
        setBusy(false);
      });
  };

  const stop = (): void => {
    setError(null);
    setBusy(true);
    api
      .send<RecordingInfo>('POST', `${base}/stop`)
      .then(() => {
        reload();
      })
      .catch((e: unknown) => {
        setError(errorText(e));
      })
      .finally(() => {
        setBusy(false);
      });
  };

  const confirmDelete = (): void => {
    const target = toDelete;
    setToDelete(null);
    if (target === null) return;
    setError(null);
    api
      .send('DELETE', `${base}/${encodeURIComponent(target.name)}`)
      .then(() => {
        reload();
      })
      .catch((e: unknown) => {
        setError(errorText(e));
      });
  };

  const columns: DataColumn<RecordingInfo>[] = [
    { key: 'name', header: 'Name', render: (r) => r.name },
    { key: 'started', header: 'Started', render: (r) => r.started_utc },
    {
      key: 'duration',
      header: 'Duration',
      render: (r) => formatDuration(r.duration_s),
      align: 'right',
    },
    { key: 'rows', header: 'Rows', render: (r) => r.rows ?? '-', align: 'right' },
    { key: 'dropped', header: 'Dropped', render: (r) => r.dropped_rows, align: 'right' },
    { key: 'size', header: 'Size', render: (r) => formatBytes(r.size_bytes), align: 'right' },
    { key: 'status', header: 'Status', render: (r) => r.status },
    {
      key: 'actions',
      header: '',
      render: (r) =>
        r.status === 'recording' ? null : (
          <Button
            size="sm"
            variant="ghost"
            data-testid="record-delete"
            onClick={() => {
              setToDelete(r);
            }}
          >
            Delete
          </Button>
        ),
    },
  ];

  return (
    <Panel title="Recording" className="span-6" data-testid="panel-record">
      <div className="record-panel">
        <div className="record-controls">
          <div className="text-field">
            <label htmlFor={labelId}>Label (optional)</label>
            <input
              id={labelId}
              type="text"
              data-testid="record-label"
              value={label}
              maxLength={32}
              autoComplete="off"
              aria-invalid={!labelValid}
              disabled={active !== null}
              onChange={(e) => {
                setLabel(e.target.value);
              }}
            />
            {!labelValid && (
              <span role="alert" className="text-field__error">
                Use 1 to 32 letters, digits, - or _.
              </span>
            )}
          </div>
          <Button
            variant="primary"
            data-testid="record-start"
            disabled={active !== null || busy || !labelValid || !available}
            onClick={start}
          >
            Start recording
          </Button>
          <Button data-testid="record-stop" disabled={active === null || busy} onClick={stop}>
            Stop recording
          </Button>
        </div>
        {!available && (
          <p className="record-note">
            {capability !== undefined && capability.message !== ''
              ? capability.message
              : 'Not available'}
          </p>
        )}

        <div
          className="record-status"
          data-testid="record-status"
          data-status={active === null ? 'idle' : 'recording'}
        >
          {active === null ? (
            <StatusPill status="neutral" label="Not recording" />
          ) : (
            <>
              <StatusPill status="info" label="Recording" />
              <span>
                Rows{' '}
                <span className="num" data-testid="record-rows">
                  {active.rows ?? 0}
                </span>
              </span>
              <span>
                Duration{' '}
                <span className="num" data-testid="record-duration">
                  {formatDuration(active.duration_s ?? 0)}
                </span>
              </span>
              <span data-testid="record-dropped" data-count={String(active.dropped_rows)}>
                {active.dropped_rows > 0 ? (
                  <StatusPill
                    status="critical"
                    label={`Dropped rows: ${String(active.dropped_rows)}`}
                  />
                ) : (
                  <>Dropped rows 0</>
                )}
              </span>
              <span className="record-path">
                File <span data-testid="record-path">{active.path}</span>
              </span>
            </>
          )}
        </div>

        {error !== null && (
          <Banner kind="warning" title="Recording request failed">
            {error}
          </Banner>
        )}

        <div
          data-testid="record-list"
          data-count={String(shown.length)}
          data-total={String(items.length)}
        >
          <DataTable
            caption="Recordings"
            columns={columns}
            rows={shown}
            rowKey={(r) => r.name}
            rowAttributes={(r) => ({ 'data-testid': 'record-item', 'data-name': r.name })}
            emptyText="No recordings yet."
            maxHeightPx={200}
          />
        </div>
        {notListed > 0 && (
          <p className="record-note" data-testid="recordings-more" data-count={String(notListed)}>
            {notListed === 1
              ? '1 older recording is not listed here. It is a CSV file'
              : `${String(notListed)} older recordings are not listed here. They are CSV files`}{' '}
            on the PC that runs the server.
          </p>
        )}
        <p className="record-note">
          Recordings are CSV files on the PC that runs the server. The file path is shown so you can
          upload it by hand.
        </p>
      </div>
      <ConfirmDialog
        open={toDelete !== null}
        title="Delete this recording?"
        confirmLabel="Delete"
        tone="warning"
        onConfirm={confirmDelete}
        onCancel={() => {
          setToDelete(null);
        }}
      >
        <p>{toDelete?.name} will be deleted from disk. This cannot be undone.</p>
      </ConfirmDialog>
    </Panel>
  );
}
