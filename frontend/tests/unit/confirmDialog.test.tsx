/**
 * `ConfirmDialog` after ruling 138(b): `confirmDisabled` and `unavailableReason`, and Stop above the
 * dialog's layer while the confirm button is disabled (ruling 136(d)).
 */
import { readFileSync } from 'node:fs';
import { resolve } from 'node:path';
import { useState, type ReactElement } from 'react';
import { fireEvent, render, screen, within } from '@testing-library/react';
import { describe, expect, it, vi } from 'vitest';
import { ConfirmDialog } from '../../src/components/ConfirmDialog.tsx';
import { AppShell } from '../../src/shell/AppShell.tsx';
import { StopButton } from '../../src/shell/StopButton.tsx';

function Harness(props: {
  disabled?: boolean;
  reason?: string | null;
  onConfirm: () => void;
  onCancel?: () => void;
  onStop?: () => void;
}): ReactElement {
  const [open, setOpen] = useState(true);
  return (
    <AppShell
      title="T"
      stop={<StopButton onStop={props.onStop ?? (() => undefined)} />}
      controls={<span />}
    >
      <ConfirmDialog
        open={open}
        title="Do it?"
        confirmLabel="Do it"
        confirmDisabled={props.disabled ?? false}
        unavailableReason={props.reason ?? null}
        onConfirm={props.onConfirm}
        onCancel={() => {
          props.onCancel?.();
          setOpen(false);
        }}
      >
        body
      </ConfirmDialog>
    </AppShell>
  );
}

const confirmButton = (): HTMLButtonElement =>
  within(screen.getByRole('alertdialog')).getByRole<HTMLButtonElement>('button', { name: 'Do it' });

describe('ConfirmDialog: confirmDisabled and unavailableReason', () => {
  it('confirmDisabled disables the button, and no click, press or key reaches the handler', () => {
    const onConfirm = vi.fn();
    render(<Harness disabled onConfirm={onConfirm} />);
    const button = confirmButton();
    expect(button.disabled).toBe(true);
    fireEvent.pointerDown(button, { pointerId: 1, isPrimary: true, button: 0, buttons: 1 });
    fireEvent.pointerUp(button, { pointerId: 1, isPrimary: true, button: 0 });
    fireEvent.click(button);
    fireEvent.keyDown(button, { key: 'Enter' });
    fireEvent.keyDown(button, { key: ' ' });
    expect(onConfirm).not.toHaveBeenCalled();
  });

  it('without confirmDisabled the same click confirms (the control for the test above)', () => {
    const onConfirm = vi.fn();
    render(<Harness onConfirm={onConfirm} />);
    expect(confirmButton().disabled).toBe(false);
    fireEvent.click(confirmButton());
    expect(onConfirm).toHaveBeenCalledTimes(1);
  });

  it('unavailableReason renders the alert with its test id; null renders nothing', () => {
    const { rerender } = render(<Harness reason="Stop is set." onConfirm={() => undefined} />);
    const alert = screen.getByTestId('confirm-unavailable');
    expect(alert.textContent).toBe('Stop is set.');
    expect(alert.getAttribute('role')).toBe('alert');
    expect(screen.getByRole('alertdialog').contains(alert)).toBe(true);
    rerender(<Harness reason={null} onConfirm={() => undefined} />);
    expect(screen.queryByTestId('confirm-unavailable')).toBeNull();
  });

  it('only Cancel or Escape closes a dialog with a disabled confirm', () => {
    const onCancel = vi.fn();
    const { unmount } = render(
      <Harness disabled reason="x" onConfirm={vi.fn()} onCancel={onCancel} />,
    );
    fireEvent.click(
      screen.getByTestId('confirm-dialog').querySelector('.confirm-dialog__backdrop') as Element,
    );
    expect(screen.queryByRole('alertdialog')).not.toBeNull(); // the backdrop does not close it
    fireEvent.click(
      within(screen.getByRole('alertdialog')).getByRole('button', { name: 'Cancel' }),
    );
    expect(onCancel).toHaveBeenCalledTimes(1);
    expect(screen.queryByRole('alertdialog')).toBeNull();
    unmount();
    render(<Harness disabled reason="x" onConfirm={vi.fn()} onCancel={onCancel} />);
    fireEvent.keyDown(window, { key: 'Escape' });
    expect(onCancel).toHaveBeenCalledTimes(2);
    expect(screen.queryByRole('alertdialog')).toBeNull();
  });

  it('Stop stays outside the inert page and works while the confirm is disabled', () => {
    const onStop = vi.fn();
    const onConfirm = vi.fn();
    render(<Harness disabled reason="Stop is set." onConfirm={onConfirm} onStop={onStop} />);
    expect(document.querySelector('main')?.hasAttribute('inert')).toBe(true);
    const stop = screen.getByRole('button', { name: /^Stop/ });
    expect(stop.closest('[inert]')).toBeNull();
    fireEvent.pointerDown(stop, { button: 0 });
    fireEvent.click(stop, { detail: 1 });
    expect(onStop).toHaveBeenCalledTimes(1);
    expect(onConfirm).not.toHaveBeenCalled();
    expect(screen.getByRole('alertdialog')).toBeTruthy(); // Stop does not close it
  });

  it('the Stop region is stacked above the dialog layer (the CSS the browser test E52 relies on)', () => {
    const css = readFileSync(
      resolve(import.meta.dirname, '..', '..', 'src', 'shell', 'AppShell.css'),
      'utf-8',
    );
    const z = (name: string): number => Number(new RegExp(`--z-${name}:\\s*(\\d+)`).exec(css)?.[1]);
    expect(z('stop')).toBeGreaterThan(z('dialog'));
    expect(/\.app-shell__stop\s*\{[^}]*z-index:\s*var\(--z-stop\)/.test(css)).toBe(true);
    expect(/\.app-shell__dialog-layer\s*\{[^}]*z-index:\s*var\(--z-dialog\)/.test(css)).toBe(true);
  });
});
