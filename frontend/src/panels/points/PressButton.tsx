import { useEffect, useLayoutEffect, useRef, type ReactElement, type ReactNode } from 'react';
import { Button } from '../../components/controls.tsx';
import { ALLOW_UNTRUSTED } from '../../hold/holdToRun.ts';

/**
 * A real press: the primary button of the primary pointer, from the user and not from a script,
 * while the document has focus. The press that brings a window back is not a press (ruling 136(c)).
 */
export function isRealPress(event: {
  isPrimary: boolean;
  button: number;
  isTrusted: boolean;
}): boolean {
  return (
    event.isPrimary &&
    event.button === 0 &&
    (event.isTrusted || ALLOW_UNTRUSTED.value) &&
    document.hasFocus()
  );
}

export interface PressButtonProps {
  onPress: () => void;
  disabled?: boolean;
  variant?: 'primary' | 'secondary' | 'ghost';
  'data-testid'?: string;
  'aria-pressed'?: boolean;
  'data-on'?: string;
  children: ReactNode;
}

/**
 * A button that reacts to a real pointer press only (ruling 48): Enter, Space, any other key,
 * a script's `click()` and a click with no press behind it do nothing. Used for the drag toggle.
 */
export function PressButton({
  onPress,
  disabled = false,
  variant = 'secondary',
  children,
  ...rest
}: PressButtonProps): ReactElement {
  const pressed = useRef(false);
  return (
    <Button
      variant={variant}
      disabled={disabled}
      data-testid={rest['data-testid']}
      aria-pressed={rest['aria-pressed']}
      data-on={rest['data-on']}
      onPointerDown={(e) => {
        pressed.current = isRealPress({
          isPrimary: e.isPrimary,
          button: e.button,
          isTrusted: e.nativeEvent.isTrusted,
        });
      }}
      onPointerLeave={() => {
        pressed.current = false;
      }}
      onPointerCancel={() => {
        pressed.current = false;
      }}
      onKeyDown={() => {
        pressed.current = false;
      }}
      onBlur={() => {
        pressed.current = false;
      }}
      onClick={(e) => {
        if (!pressed.current || !(e.nativeEvent.isTrusted || ALLOW_UNTRUSTED.value)) return;
        pressed.current = false;
        onPress();
      }}
    >
      {children}
    </Button>
  );
}

/**
 * For the confirm button of a `ConfirmDialog`, which this package cannot change: while the dialog
 * is open, remembers whether the newest pointer press was a real one on the dialog's confirm
 * button and no key was pressed since. The returned function answers once and forgets.
 */
export function usePressedConfirm(open: boolean): () => boolean {
  const flag = useRef(false);
  useEffect(() => {
    if (!open) return undefined;
    flag.current = false;
    const down = (event: PointerEvent): void => {
      const target = event.target;
      flag.current =
        isRealPress(event) &&
        target instanceof Element &&
        target.closest('.confirm-dialog__actions .btn--primary') !== null;
    };
    const key = (): void => {
      flag.current = false;
    };
    window.addEventListener('pointerdown', down, true);
    window.addEventListener('keydown', key, true);
    return () => {
      window.removeEventListener('pointerdown', down, true);
      window.removeEventListener('keydown', key, true);
    };
  }, [open]);
  return () => {
    const value = flag.current;
    flag.current = false;
    return value;
  };
}

/**
 * Inside a `ConfirmDialog`'s body (ruling 136(d)): while `reason` is not null the dialog stays, its
 * confirm button is disabled and the reason is shown in words. `ConfirmDialog` has no prop for a
 * disabled confirm button, so this sets the attribute on the dialog's own primary button.
 */
export function DialogReason({ reason }: { reason: string | null }): ReactElement {
  const slot = useRef<HTMLDivElement>(null);
  useLayoutEffect(() => {
    const button = slot.current
      ?.closest('.confirm-dialog__box')
      ?.querySelector<HTMLButtonElement>('.confirm-dialog__actions .btn--primary');
    if (button) button.disabled = reason !== null;
  }, [reason]);
  return (
    <div ref={slot}>
      {reason !== null && (
        <p className="control-hint" role="alert" data-testid="confirm-unavailable">
          {reason}
        </p>
      )}
    </div>
  );
}
