import { useId, useState, type ReactElement } from 'react';
import type { ConfigChange, PayloadInfo, RobotDescriptor } from '../../api/types.ts';
import { Button } from '../../components/controls.tsx';
import { useRobot } from '../../live/hooks.ts';
import type { ControlAccess } from './access.ts';
import '../record/record.css';
import './control.css';

export const PAYLOAD_NOTE = 'Takes effect when the dashboard is restarted.';

const FIELDS = [
  { id: 'payload-mass', label: 'Mass (kg)' },
  { id: 'payload-cx', label: 'Centre x (mm)' },
  { id: 'payload-cy', label: 'Centre y (mm)' },
  { id: 'payload-cz', label: 'Centre z (mm)' },
] as const;

function formatPayload(p: PayloadInfo): string {
  const [x = 0, y = 0, z = 0] = p.center_mm;
  return `${String(p.mass_kg)} kg at (${String(x)}, ${String(y)}, ${String(z)}) mm`;
}

function parse(text: string): number | null {
  if (text.trim() === '') return null;
  const value = Number(text);
  return Number.isFinite(value) ? value : null;
}

export interface PayloadSectionProps {
  robot: RobotDescriptor;
  access: ControlAccess;
  pending: boolean;
  send: <T>(method: 'POST' | 'PUT', path: string, body?: unknown) => Promise<T | null>;
}

/** The configured and the reported payload, and the form that changes the configured one. */
export function PayloadSection({
  robot,
  access,
  pending,
  send,
}: PayloadSectionProps): ReactElement {
  const idPrefix = useId();
  const configured = robot.payload;
  const reportedKey = useRobot(
    robot.id,
    (s) => (s?.feedback ? JSON.stringify(s.feedback.payload) : ''),
    2,
  );
  const reported = reportedKey === '' ? null : (JSON.parse(reportedKey) as PayloadInfo);
  const [values, setValues] = useState<string[]>(() => [
    String(configured.mass_kg),
    ...[0, 1, 2].map((i) => String(configured.center_mm[i] ?? 0)),
  ]);
  const [saved, setSaved] = useState<string | null>(null);
  const [problem, setProblem] = useState<string | null>(null);

  const save = (): void => {
    const numbers = values.map(parse);
    if (numbers.some((n) => n === null)) {
      setProblem('Enter a number in every field.');
      return;
    }
    const [mass, x, y, z] = numbers as [number, number, number, number];
    setProblem(null);
    setSaved(null);
    void send<ConfigChange>('PUT', `/robots/${encodeURIComponent(robot.id)}/config/payload`, {
      mass_kg: mass,
      center_mm: [x, y, z],
    } satisfies PayloadInfo).then((result) => {
      if (result !== null) setSaved(`Saved. ${PAYLOAD_NOTE}`);
    });
  };

  return (
    <div className="control-section" data-testid="payload-section">
      <h3 className="control-section__title">Payload</h3>
      <p className="control-note" data-testid="payload-configured">
        Configured: {formatPayload(configured)}
      </p>
      <p className="control-note" data-testid="payload-reported">
        Reported by the robot: {reported === null ? 'not known yet' : formatPayload(reported)}
      </p>
      <div className="control-payload">
        {FIELDS.map((field, i) => (
          <div className="text-field" key={field.id}>
            <label htmlFor={`${idPrefix}-${field.id}`}>{field.label}</label>
            <input
              id={`${idPrefix}-${field.id}`}
              type="number"
              inputMode="decimal"
              step="any"
              data-testid={field.id}
              value={values[i] ?? ''}
              disabled={!access.youHold || pending}
              onChange={(e) => {
                const next = [...values];
                next[i] = e.target.value;
                setValues(next);
              }}
            />
          </div>
        ))}
        <Button data-testid="payload-save" disabled={!access.youHold || pending} onClick={save}>
          Save
        </Button>
      </div>
      <p className="control-note" data-testid="payload-note">
        {PAYLOAD_NOTE}
      </p>
      {problem !== null && (
        <p className="control-note" role="alert" data-testid="payload-problem">
          {problem}
        </p>
      )}
      {saved !== null && (
        <p className="control-note" role="status" data-testid="payload-saved">
          {saved}
        </p>
      )}
    </div>
  );
}
