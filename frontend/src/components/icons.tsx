import type { ReactElement } from 'react';

/** Status levels. Each has a reserved colour, an icon with a distinct shape and a word. */
export type StatusLevel = 'good' | 'warning' | 'serious' | 'critical' | 'info' | 'neutral';

export const STATUS_WORD: Record<StatusLevel, string> = {
  good: 'OK',
  warning: 'Warning',
  serious: 'Serious',
  critical: 'Critical',
  info: 'Info',
  neutral: 'Idle',
};

interface IconProps {
  size?: number;
  className?: string;
}

function Svg({
  size = 16,
  className,
  children,
}: IconProps & { children: ReactElement | ReactElement[] }): ReactElement {
  return (
    <svg
      className={className}
      width={size}
      height={size}
      viewBox="0 0 16 16"
      aria-hidden="true"
      focusable="false"
    >
      {children}
    </svg>
  );
}

/** Circle with a check mark. */
export function GoodIcon(p: IconProps): ReactElement {
  return (
    <Svg {...p}>
      <circle cx="8" cy="8" r="7" fill="currentColor" />
      <path
        d="M4.6 8.2 7 10.5l4.4-4.6"
        fill="none"
        stroke="var(--icon-inner, #fff)"
        strokeWidth="1.8"
        strokeLinecap="round"
        strokeLinejoin="round"
      />
    </Svg>
  );
}

/** Triangle with an exclamation mark. */
export function WarningIcon(p: IconProps): ReactElement {
  return (
    <Svg {...p}>
      <path d="M8 1.2 15.2 14.4H.8Z" fill="currentColor" strokeLinejoin="round" />
      <path
        d="M8 5.6v4.2"
        stroke="var(--icon-inner, #fff)"
        strokeWidth="1.8"
        strokeLinecap="round"
      />
      <circle cx="8" cy="12.1" r="1" fill="var(--icon-inner, #fff)" />
    </Svg>
  );
}

/** Diamond with an exclamation mark. */
export function SeriousIcon(p: IconProps): ReactElement {
  return (
    <Svg {...p}>
      <path d="M8 .6 15.4 8 8 15.4.6 8Z" fill="currentColor" />
      <path
        d="M8 4.4v4.4"
        stroke="var(--icon-inner, #fff)"
        strokeWidth="1.8"
        strokeLinecap="round"
      />
      <circle cx="8" cy="11.2" r="1" fill="var(--icon-inner, #fff)" />
    </Svg>
  );
}

/** Octagon with a cross. */
export function CriticalIcon(p: IconProps): ReactElement {
  return (
    <Svg {...p}>
      <path d="M5.1.8h5.8l4.1 4.1v5.8l-4.1 4.1H5.1L1 10.7V4.9Z" fill="currentColor" />
      <path
        d="m5.5 5.5 5 5m0-5-5 5"
        stroke="var(--icon-inner, #fff)"
        strokeWidth="1.8"
        strokeLinecap="round"
      />
    </Svg>
  );
}

/** Circle with an "i". */
export function InfoIcon(p: IconProps): ReactElement {
  return (
    <Svg {...p}>
      <circle cx="8" cy="8" r="7" fill="currentColor" />
      <path
        d="M8 7.2v4.4"
        stroke="var(--icon-inner, #fff)"
        strokeWidth="1.8"
        strokeLinecap="round"
      />
      <circle cx="8" cy="4.6" r="1" fill="var(--icon-inner, #fff)" />
    </Svg>
  );
}

/** Hollow circle with a dash. */
export function NeutralIcon(p: IconProps): ReactElement {
  return (
    <Svg {...p}>
      <circle cx="8" cy="8" r="6.2" fill="none" stroke="currentColor" strokeWidth="1.6" />
      <path d="M5 8h6" stroke="currentColor" strokeWidth="1.6" strokeLinecap="round" />
    </Svg>
  );
}

export function StatusIcon({ status, ...p }: IconProps & { status: StatusLevel }): ReactElement {
  switch (status) {
    case 'good':
      return <GoodIcon {...p} />;
    case 'warning':
      return <WarningIcon {...p} />;
    case 'serious':
      return <SeriousIcon {...p} />;
    case 'critical':
      return <CriticalIcon {...p} />;
    case 'info':
      return <InfoIcon {...p} />;
    case 'neutral':
      return <NeutralIcon {...p} />;
  }
}

/** Stop sign: an octagon outline with a bar. */
export function StopIcon(p: IconProps): ReactElement {
  return (
    <Svg {...p}>
      <path
        d="M5.1.8h5.8l4.1 4.1v5.8l-4.1 4.1H5.1L1 10.7V4.9Z"
        fill="none"
        stroke="currentColor"
        strokeWidth="1.6"
      />
      <rect x="4.2" y="6.9" width="7.6" height="2.2" rx="0.6" fill="currentColor" />
    </Svg>
  );
}

/** Hand: press and hold. */
export function HoldIcon(p: IconProps): ReactElement {
  return (
    <Svg {...p}>
      <circle cx="8" cy="8" r="6.4" fill="none" stroke="currentColor" strokeWidth="1.5" />
      <circle cx="8" cy="8" r="2.6" fill="currentColor" />
    </Svg>
  );
}
