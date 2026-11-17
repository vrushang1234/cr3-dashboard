import { useId, type ReactElement, type ReactNode } from 'react';
import { useHoldToRun, type UseHoldToRunOptions } from '../hold/useHoldToRun.ts';
import { HoldIcon } from './icons.tsx';
import './HoldButton.css';

export interface HoldButtonProps extends UseHoldToRunOptions {
  /** Visible label, for example "J3 +". */
  children: ReactNode;
  /** Extra context for assistive technology, for example "Jog joint 3 positive". */
  description?: string;
  size?: 'md' | 'lg';
  className?: string;
  /** Forwarded to the button element (tests, layout). */
  'data-testid'?: string;
}

/**
 * A press-and-hold control. Motion it starts lasts only while the primary mouse button (or one
 * finger) is held on it; see useHoldToRun for every way a run ends. Keyboard activation does
 * nothing by design (no keyboard shortcuts, decision 24).
 */
export function HoldButton(props: HoldButtonProps): ReactElement {
  const { children, description, size = 'md', className, disabled = false, ...hold } = props;
  const { bind, running } = useHoldToRun({ ...hold, disabled });
  const hintId = useId();
  return (
    <button
      type="button"
      className={['hold-button', `hold-button--${size}`, className].filter(Boolean).join(' ')}
      data-running={running ? 'true' : 'false'}
      data-testid={props['data-testid']}
      disabled={disabled}
      aria-describedby={hintId}
      {...bind}
    >
      <HoldIcon size={size === 'lg' ? 18 : 14} className="hold-button__icon" />
      <span className="hold-button__label">{children}</span>
      <span id={hintId} className="visually-hidden">
        {description !== undefined ? `${description}. ` : ''}Press and hold with the mouse; motion
        stops on release. The keyboard does not operate this control.
      </span>
    </button>
  );
}
