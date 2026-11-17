import { useId, type ReactElement, type ReactNode } from 'react';
import { STATUS_WORD, StatusIcon, type StatusLevel } from './icons.tsx';
import { formatFixed } from '../lib/format.ts';
import './display.css';

/* Panel ----------------------------------------------------------------------------------- */

export interface PanelProps {
  title: string;
  /** Controls shown at the right of the header. */
  actions?: ReactNode;
  children: ReactNode;
  className?: string;
  /** Remove the body padding (for tables and plots that run to the edges). */
  flush?: boolean;
  'data-testid'?: string;
}

export function Panel({
  title,
  actions,
  children,
  className,
  flush = false,
  ...rest
}: PanelProps): ReactElement {
  const headingId = useId();
  return (
    <section
      className={['panel', className].filter(Boolean).join(' ')}
      aria-labelledby={headingId}
      data-testid={rest['data-testid']}
    >
      <header className="panel__header">
        <h2 id={headingId} className="panel__title">
          {title}
        </h2>
        {actions !== undefined && <div className="panel__actions">{actions}</div>}
      </header>
      <div className={flush ? 'panel__body panel__body--flush' : 'panel__body'}>{children}</div>
    </section>
  );
}

/* StatusPill ------------------------------------------------------------------------------ */

export interface StatusPillProps {
  status: StatusLevel;
  /** The word shown. Defaults to the status name; always present, so colour is never alone. */
  label?: string;
  /** Optional detail after the word, for example "mode 5". */
  detail?: string;
}

export function StatusPill({ status, label, detail }: StatusPillProps): ReactElement {
  return (
    <span className={`status-pill status-pill--${status}`} data-status={status}>
      <StatusIcon status={status} size={14} className="status-pill__icon" />
      <span className="status-pill__label">{label ?? STATUS_WORD[status]}</span>
      {detail !== undefined && <span className="status-pill__detail">{detail}</span>}
    </span>
  );
}

/* Badge ----------------------------------------------------------------------------------- */

export interface BadgeProps {
  children: ReactNode;
  /** Neutral for tags and counts; accent to draw the eye. Never a status. */
  tone?: 'neutral' | 'accent';
}

export function Badge({ children, tone = 'neutral' }: BadgeProps): ReactElement {
  return <span className={`badge badge--${tone}`}>{children}</span>;
}

/* Banner ---------------------------------------------------------------------------------- */

export type BannerKind = 'info' | 'warning' | 'critical';

export interface BannerProps {
  kind: BannerKind;
  title: string;
  children?: ReactNode;
  actions?: ReactNode;
}

const BANNER_WORD: Record<BannerKind, string> = {
  info: 'Information',
  warning: 'Warning',
  critical: 'Critical',
};

/** A page-level message. Warnings and critical messages are announced immediately. */
export function Banner({ kind, title, children, actions }: BannerProps): ReactElement {
  return (
    <div className={`banner banner--${kind}`} role={kind === 'info' ? 'status' : 'alert'}>
      <StatusIcon status={kind} size={18} className="banner__icon" />
      <div className="banner__text">
        <p className="banner__title">
          <span className="banner__kind">{BANNER_WORD[kind]}:</span> {title}
        </p>
        {children !== undefined && <div className="banner__body">{children}</div>}
      </div>
      {actions !== undefined && <div className="banner__actions">{actions}</div>}
    </div>
  );
}

/* NumericReadout -------------------------------------------------------------------------- */

export interface NumericReadoutProps {
  label: string;
  /** null shows a dash: no value has been received. */
  value: number | null;
  unit?: string;
  decimals: number;
  /** The value is old: data has stopped arriving. Shown with an icon and the word "stale". */
  stale?: boolean;
  size?: 'md' | 'lg';
}

export function NumericReadout({
  label,
  value,
  unit = '',
  decimals,
  stale = false,
  size = 'md',
}: NumericReadoutProps): ReactElement {
  const text = value === null ? '—' : formatFixed(value, decimals);
  return (
    <div
      className={`readout readout--${size}`}
      data-stale={stale ? 'true' : 'false'}
      role="group"
      aria-label={`${label}: ${value === null ? 'no value' : `${text} ${unit}`}${stale ? ', stale' : ''}`}
    >
      <span className="readout__label">{label}</span>
      <span className="readout__value num" aria-hidden="true">
        {text}
        {unit !== '' && <span className="readout__unit">{unit}</span>}
      </span>
      {stale && (
        <span className="readout__stale" aria-hidden="true">
          <StatusIcon status="warning" size={12} />
          stale
        </span>
      )}
    </div>
  );
}

/* Meter ----------------------------------------------------------------------------------- */

export interface MeterProps {
  label: string;
  value: number | null;
  /** The full range (for a joint, its hard limits). */
  min: number;
  max: number;
  /** Optional soft limits inside the range; beyond them the meter warns. */
  softMin?: number;
  softMax?: number;
  unit?: string;
  decimals?: number;
  stale?: boolean;
}

function pct(v: number, min: number, max: number): number {
  return max > min ? (Math.min(max, Math.max(min, v)) - min) / (max - min) : 0;
}

/**
 * A value against a range, with optional soft-limit marks. Used for joint travel: the marker
 * shows where the joint is between its limits, the shaded ends are beyond the soft limits.
 */
export function Meter({
  label,
  value,
  min,
  max,
  softMin,
  softMax,
  unit = '',
  decimals = 1,
  stale = false,
}: MeterProps): ReactElement {
  const zero = pct(min <= 0 && max >= 0 ? 0 : min, min, max);
  const pos = value === null ? null : pct(value, min, max);
  let status: StatusLevel | null = null;
  let word = '';
  if (value !== null) {
    if (value < min || value > max) {
      status = 'critical';
      word = 'Out of range';
    } else if (
      (softMin !== undefined && value < softMin) ||
      (softMax !== undefined && value > softMax)
    ) {
      status = 'warning';
      word = 'Near limit';
    }
  }
  const text = value === null ? '—' : formatFixed(value, decimals);
  const lowZone = softMin !== undefined ? pct(softMin, min, max) : 0;
  const highZone = softMax !== undefined ? pct(softMax, min, max) : 1;
  return (
    <div
      className="meter"
      data-status={status ?? 'normal'}
      data-stale={stale ? 'true' : 'false'}
      role="meter"
      aria-label={label}
      aria-valuemin={min}
      aria-valuemax={max}
      aria-valuenow={value ?? undefined}
      aria-valuetext={`${text} ${unit}${word !== '' ? `, ${word}` : ''}${stale ? ', stale' : ''}`}
    >
      <span className="meter__label">{label}</span>
      <span className="meter__bar" aria-hidden="true">
        {lowZone > 0 && (
          <span className="meter__zone" style={{ left: 0, width: `${String(lowZone * 100)}%` }} />
        )}
        {highZone < 1 && (
          <span className="meter__zone" style={{ left: `${String(highZone * 100)}%`, right: 0 }} />
        )}
        {pos !== null && (
          <span
            className="meter__fill"
            style={{
              left: `${String(Math.min(zero, pos) * 100)}%`,
              width: `${String(Math.abs(pos - zero) * 100)}%`,
            }}
          />
        )}
        <span className="meter__zero" style={{ left: `${String(zero * 100)}%` }} />
        {pos !== null && (
          <span className="meter__marker" style={{ left: `${String(pos * 100)}%` }} />
        )}
      </span>
      <span className="meter__value num" aria-hidden="true">
        {text}
        {unit !== '' && <span className="meter__unit">{unit}</span>}
      </span>
      <span className="meter__status" aria-hidden="true">
        {status !== null && (
          <>
            <StatusIcon status={status} size={12} />
            {word}
          </>
        )}
        {status === null && stale && (
          <>
            <StatusIcon status="warning" size={12} />
            stale
          </>
        )}
      </span>
    </div>
  );
}

/* BitGrid --------------------------------------------------------------------------------- */

export interface BitGridProps {
  title: string;
  /** Up to 64 bits, bit 0 is input/output 1. */
  bits: bigint;
  /** Prefix for default labels, for example "DI" or "DO". */
  prefix: string;
  /** Optional names for individual bits, by index (0-based). */
  names?: Readonly<Record<number, string>>;
  count?: number;
  stale?: boolean;
}

/** 64 read-only indicator lamps. On is a filled lamp, off is a hollow ring. */
export function BitGrid({
  title,
  bits,
  prefix,
  names = {},
  count = 64,
  stale = false,
}: BitGridProps): ReactElement {
  const items: ReactElement[] = [];
  for (let i = 0; i < count; i++) {
    const on = ((bits >> BigInt(i)) & 1n) === 1n;
    const name = names[i];
    const tag = `${prefix}${String(i + 1)}`;
    items.push(
      <li
        key={i}
        className="bitgrid__item"
        data-on={on ? 'true' : 'false'}
        aria-label={`${tag}${name !== undefined ? ` ${name}` : ''}: ${on ? 'on' : 'off'}`}
        title={name !== undefined ? `${tag} ${name}` : tag}
      >
        <span className="bitgrid__lamp" aria-hidden="true" />
        <span className="bitgrid__tag num" aria-hidden="true">
          {i + 1}
        </span>
      </li>,
    );
  }
  return (
    <figure className="bitgrid" data-stale={stale ? 'true' : 'false'}>
      <figcaption className="bitgrid__caption">
        <span>{title}</span>
        <span className="bitgrid__legend" aria-hidden="true">
          <span className="bitgrid__lamp bitgrid__lamp--on" /> on
          <span className="bitgrid__lamp" /> off
        </span>
        {stale && (
          <span className="readout__stale">
            <StatusIcon status="warning" size={12} />
            stale
          </span>
        )}
      </figcaption>
      <ul className="bitgrid__grid">{items}</ul>
    </figure>
  );
}
