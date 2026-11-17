import { useId, useState, type ReactElement } from 'react';
import { ApiError } from '../../api/client.ts';
import type { DiagnosticsRequest, StoredFile } from '../../api/types.ts';
import { Button } from '../../components/controls.tsx';
import { Banner, Panel } from '../../components/display.tsx';
import { useApi } from '../../live/hooks.ts';
import '../record/record.css';

export const NOTE_MAX_LENGTH = 500;

/** Saves a diagnostics file on the server's PC and shows where it is. Nothing is downloaded. */
export function DiagnosticsPanel(): ReactElement {
  const api = useApi();
  const noteId = useId();
  const [note, setNote] = useState('');
  const [file, setFile] = useState<StoredFile | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);

  const save = (): void => {
    setError(null);
    setBusy(true);
    const body: DiagnosticsRequest = { note: note === '' ? null : note };
    api
      .send<StoredFile>('POST', '/diagnostics', body)
      .then((stored) => {
        setFile(stored);
      })
      .catch((e: unknown) => {
        setError(e instanceof ApiError ? e.body.message : 'The request failed.');
      })
      .finally(() => {
        setBusy(false);
      });
  };

  return (
    <Panel title="Diagnostics" className="span-6" data-testid="panel-diagnostics">
      <div className="record-panel">
        <div className="record-controls">
          <div className="text-field">
            <label htmlFor={noteId}>Note (optional)</label>
            <input
              id={noteId}
              type="text"
              data-testid="diagnostics-note"
              value={note}
              maxLength={NOTE_MAX_LENGTH}
              autoComplete="off"
              onChange={(e) => {
                setNote(e.target.value);
              }}
            />
          </div>
          <Button variant="primary" data-testid="diagnostics-save" disabled={busy} onClick={save}>
            Save diagnostics
          </Button>
        </div>
        {error !== null && (
          <Banner kind="warning" title="Diagnostics could not be saved">
            {error}
          </Banner>
        )}
        {file !== null && (
          <p className="record-note">
            Saved to{' '}
            <span data-testid="diagnostics-path" className="record-path">
              {file.path}
            </span>
            . Upload this file by hand.
          </p>
        )}
      </div>
    </Panel>
  );
}
