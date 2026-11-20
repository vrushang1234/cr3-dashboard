import {
  useContext,
  useEffect,
  useId,
  useLayoutEffect,
  useRef,
  type ReactElement,
  type ReactNode,
} from 'react';
import { createPortal } from 'react-dom';
import { abortAllHolds } from '../hold/holdToRun.ts';
import { ThemeScopeContext, useModalHost } from '../shell/modal.ts';
import { Button } from './controls.tsx';
import { StatusIcon } from './icons.tsx';
import './ConfirmDialog.css';

export interface ConfirmDialogProps {
  open: boolean;
  title: string;
  children: ReactNode;
  confirmLabel: string;
  cancelLabel?: string;
  onConfirm: () => void;
  onCancel: () => void;
  /** Disables the confirm button (ruling 138(b)); a press already under way sends nothing. */
  confirmDisabled?: boolean;
  /** Why the confirm button is unavailable, in words (role alert). Cancel still closes. */
  unavailableReason?: string | null;
  /** A warning tone for confirmations with physical consequences (enable, drag mode). */
  tone?: 'default' | 'warning';
}

/**
 * A modal confirmation. While open, everything is inert except the dialog and the Stop
 * region: Stop stays visible, enabled and clickable. Opening a dialog stops every hold-to-run
 * control in progress (reason `aborted`), so no motion continues behind a dialog.
 *
 * Focus starts on Cancel. Escape cancels (cancelling is always safe); nothing confirms from the
 * keyboard except activating the Confirm button itself.
 */
export function ConfirmDialog({
  open,
  title,
  children,
  confirmLabel,
  cancelLabel = 'Cancel',
  onConfirm,
  onCancel,
  confirmDisabled = false,
  unavailableReason = null,
  tone = 'default',
}: ConfirmDialogProps): ReactElement | null {
  const host = useModalHost();
  const themeScope = useContext(ThemeScopeContext);
  const titleId = useId();
  const bodyId = useId();
  const cancelRef = useRef<HTMLButtonElement>(null);
  const returnFocus = useRef<Element | null>(null);

  // Stop holds before the browser paints the dialog.
  useLayoutEffect(() => {
    if (!open) return undefined;
    abortAllHolds();
    returnFocus.current = document.activeElement;
    const unregister = host?.register();
    cancelRef.current?.focus();
    return () => {
      unregister?.();
      const el = returnFocus.current;
      if (el instanceof HTMLElement && el.isConnected) el.focus();
    };
  }, [open, host]);

  useEffect(() => {
    if (!open) return undefined;
    const onKey = (e: KeyboardEvent): void => {
      if (e.key === 'Escape') {
        e.preventDefault();
        onCancel();
      }
    };
    window.addEventListener('keydown', onKey);
    return () => {
      window.removeEventListener('keydown', onKey);
    };
  }, [open, onCancel]);

  if (!open) return null;

  const dialog = (
    <div
      className="confirm-dialog"
      data-theme={themeScope ?? undefined}
      data-testid="confirm-dialog"
    >
      <div className="confirm-dialog__backdrop" aria-hidden="true" />
      <div
        className={`confirm-dialog__box confirm-dialog__box--${tone}`}
        role="alertdialog"
        aria-modal="true"
        aria-labelledby={titleId}
        aria-describedby={bodyId}
      >
        <h2 id={titleId} className="confirm-dialog__title">
          {tone === 'warning' && (
            <span className="confirm-dialog__tone">
              <StatusIcon status="warning" size={18} />
              <span className="visually-hidden">Warning: </span>
            </span>
          )}
          {title}
        </h2>
        <div id={bodyId} className="confirm-dialog__body">
          {children}
          {unavailableReason !== null && (
            <p className="control-hint" role="alert" data-testid="confirm-unavailable">
              {unavailableReason}
            </p>
          )}
        </div>
        <div className="confirm-dialog__actions">
          <Button ref={cancelRef} data-press-free="" onClick={onCancel}>
            {cancelLabel}
          </Button>
          <Button variant="primary" disabled={confirmDisabled} onClick={onConfirm}>
            {confirmLabel}
          </Button>
        </div>
      </div>
    </div>
  );

  return createPortal(dialog, host?.layer ?? document.body);
}
