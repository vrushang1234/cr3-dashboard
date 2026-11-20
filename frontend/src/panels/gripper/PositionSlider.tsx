import {
  useCallback,
  useEffect,
  useId,
  useRef,
  useState,
  type CSSProperties,
  type ReactElement,
} from 'react';
import { isRealPress } from '../points/PressButton.tsx';

/** Least time between two moves sent while the slider is dragged (four a second, `M6` 11). */
export const SLIDER_MIN_INTERVAL_MS = 250;

export interface PositionSliderProps {
  /** The opening to show while no pointer holds the slider, 0 to 1000; null: none was read. */
  value: number | null;
  disabled: boolean;
  /** Called with a position: at most four a second while dragged, and the final one on release. */
  onMove: (permille: number) => void;
}

/**
 * The gripper's position slider. It reacts to a real pointer only: a key on the focused slider
 * changes nothing and sends nothing (ruling 48, decision 17). While a pointer holds it, a move is
 * sent at most every `SLIDER_MIN_INTERVAL_MS` (the newest value wins); on a real release the final value is
 * sent once, unless it is the one already sent; a cancelled pointer or a lost focus sends nothing. The page never retries.
 */
export function PositionSlider({ value, disabled, onMove }: PositionSliderProps): ReactElement {
  const id = useId();
  const [dragValue, setDragValue] = useState<number | null>(null);
  const dragging = useRef(false);
  const latest = useRef<number | null>(null);
  const lastSent = useRef<number | null>(null);
  const lastSentAt = useRef(-Infinity);
  const timer = useRef<ReturnType<typeof setTimeout> | null>(null);
  const finishRef = useRef<() => void>(() => undefined);
  const cancelRef = useRef<() => void>(() => undefined);
  const onUp = useCallback(() => {
    finishRef.current();
  }, []);
  const onCancel = useCallback(() => {
    cancelRef.current();
  }, []);
  const onMoveRef = useRef(onMove);
  useEffect(() => {
    onMoveRef.current = onMove;
  });

  const clearTimer = (): void => {
    if (timer.current !== null) clearTimeout(timer.current);
    timer.current = null;
  };
  const send = (permille: number): void => {
    clearTimer();
    lastSent.current = permille;
    lastSentAt.current = performance.now();
    onMoveRef.current(permille);
  };
  const finish = (): void => {
    window.removeEventListener('pointerup', onUp);
    window.removeEventListener('pointercancel', onCancel);
    clearTimer();
    const final = latest.current;
    const wasDragging = dragging.current;
    dragging.current = false;
    latest.current = null;
    setDragValue(null);
    if (wasDragging && final !== null && final !== lastSent.current) send(final);
  };
  /** A cancelled pointer or a lost focus ends the drag and sends nothing (R4C-N7). */
  const cancel = (): void => {
    window.removeEventListener('pointerup', onUp);
    window.removeEventListener('pointercancel', onCancel);
    clearTimer();
    dragging.current = false;
    latest.current = null;
    setDragValue(null);
  };
  useEffect(() => {
    finishRef.current = finish;
    cancelRef.current = cancel;
  });
  useEffect(
    () => () => {
      clearTimer();
      window.removeEventListener('pointerup', onUp);
      window.removeEventListener('pointercancel', onCancel);
    },
    [onUp, onCancel],
  );

  // Disabling the control (a Stop, a state change) ends the drag without sending.
  useEffect(() => {
    if (!disabled || !dragging.current) return;
    clearTimer();
    window.removeEventListener('pointerup', onUp);
    window.removeEventListener('pointercancel', onCancel);
    dragging.current = false;
    latest.current = null;
    setDragValue(null);
  }, [disabled, onUp, onCancel]);

  const shown = dragValue ?? value;
  const fraction = Math.min(1, Math.max(0, (shown ?? 0) / 1000));
  return (
    <div
      className="slider"
      data-disabled={disabled ? 'true' : 'false'}
      data-empty={shown === null ? 'true' : 'false'}
    >
      <div className="slider__head">
        <label htmlFor={id} className="field-label">
          Position (0 closed, 1000 open)
        </label>
        <output htmlFor={id} className="slider__value num" data-testid="gripper-slider-value">
          {shown ?? '-'}
        </output>
      </div>
      <input
        id={id}
        type="range"
        className="slider__input"
        data-testid="gripper-slider"
        min={0}
        max={1000}
        step={1}
        value={shown ?? 0}
        disabled={disabled}
        aria-valuetext={shown === null ? 'no value' : String(shown)}
        style={{ '--fill': `${String(fraction * 100)}%` } as CSSProperties}
        onPointerDown={(e) => {
          if (disabled || dragging.current) return;
          if (
            !isRealPress({
              isPrimary: e.isPrimary,
              button: e.button,
              isTrusted: e.nativeEvent.isTrusted,
            })
          ) {
            return;
          }
          dragging.current = true;
          latest.current = null;
          lastSent.current = null;
          lastSentAt.current = -Infinity;
          window.addEventListener('pointerup', onUp);
          window.addEventListener('pointercancel', onCancel);
        }}
        onBlur={() => {
          if (dragging.current) cancel();
        }}
        onKeyDown={(e) => {
          // A key never moves the slider, and never adds to a drag in progress.
          e.preventDefault();
        }}
        onChange={(e) => {
          if (!dragging.current) return;
          const next = Number(e.currentTarget.value);
          if (!Number.isFinite(next)) return;
          latest.current = next;
          setDragValue(next);
          const wait = lastSentAt.current + SLIDER_MIN_INTERVAL_MS - performance.now();
          if (wait <= 0) send(next);
          else {
            timer.current ??= setTimeout(() => {
              timer.current = null;
              if (latest.current !== null && latest.current !== lastSent.current) {
                send(latest.current);
              }
            }, wait);
          }
        }}
      />
    </div>
  );
}
