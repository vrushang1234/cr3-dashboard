import { useId, useRef, type ReactElement } from 'react';
import { StopIcon } from '../components/icons.tsx';
import './StopButton.css';

export interface StopButtonProps {
  /** Called once per press. Must never throw and never be slow; it only sends the request. */
  onStop: () => void;
  /** Small text under the word STOP, for example "all robots". */
  caption?: string;
  /**
   * The robots the button stops, named in its accessible description when it does not stop every
   * robot (BOARD.md ruling 167). Empty: the description names none.
   */
  robotNames?: readonly string[];
  'data-testid'?: string;
}

const STOP_NOTE = 'Software stop. The physical E-stop is the safety device.';

/**
 * The software Stop. A convenience, not a safety function: the physical E-stop is the safety
 * device. It acts on pointerdown (no wait for release) and is never disabled.
 */
export function StopButton({
  onStop,
  caption = 'all robots',
  robotNames = [],
  ...rest
}: StopButtonProps): ReactElement {
  const firedByPointer = useRef(false);
  const noteId = useId();
  const note = robotNames.length === 0 ? STOP_NOTE : `Stops ${robotNames.join(', ')}. ${STOP_NOTE}`;
  return (
    <button
      type="button"
      data-press-free=""
      className="stop-button"
      data-testid={rest['data-testid']}
      aria-label={`Stop ${caption}`}
      aria-describedby={noteId}
      title={STOP_NOTE}
      onPointerDown={(e) => {
        if (e.button !== 0) return;
        firedByPointer.current = true;
        onStop();
      }}
      onClick={(e) => {
        // The pointer already fired on press; a click from the keyboard (detail 0) fires here.
        if (firedByPointer.current) {
          firedByPointer.current = false;
          return;
        }
        if (e.detail === 0) onStop();
      }}
    >
      <StopIcon size={26} className="stop-button__icon" />
      <span className="stop-button__text">
        <span className="stop-button__word">STOP</span>
        <span className="stop-button__caption">{caption}</span>
      </span>
      <span id={noteId} className="visually-hidden">
        {note}
      </span>
    </button>
  );
}
