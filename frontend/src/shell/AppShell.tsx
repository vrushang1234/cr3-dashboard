import { useCallback, useMemo, useState, type ReactElement, type ReactNode } from 'react';
import { ModalHostContext, type ModalHost } from './modal.ts';
import './AppShell.css';

export interface AppShellProps {
  /** Product or page name, shown at the left of the top bar. */
  title: string;
  /** Connection, robot mode, control holder: the live status strip of the top bar. */
  status?: ReactNode;
  /** Top-bar controls (Enable, speed, theme). They sit left of the Stop region, never under it. */
  controls?: ReactNode;
  /** The Stop button. Rendered in a fixed region that is always on screen and never covered. */
  stop: ReactNode;
  /** Page-level banners shown above the panel grid. */
  banners?: ReactNode;
  /** The panels. */
  children: ReactNode;
}

/**
 * The page frame: a top bar, a scrolling panel grid and the fixed Stop region.
 *
 * Layout rules:
 * - The shell is exactly one viewport tall; only the panel grid scrolls, so the top bar and the
 *   Stop region never scroll away. Supported window sizes are 1280x720 and larger.
 * - The Stop region is fixed at the top right, above every other layer, including dialogs and
 *   their backdrop. The top bar reserves its width, so no control is laid out under it.
 * - While a dialog is open, the top bar and panel grid are inert (no pointer, focus or
 *   keyboard). The Stop region is never inert.
 */
export function AppShell({
  title,
  status,
  controls,
  stop,
  banners,
  children,
}: AppShellProps): ReactElement {
  const [openDialogs, setOpenDialogs] = useState(0);
  const [layer, setLayer] = useState<HTMLElement | null>(null);

  const register = useCallback(() => {
    setOpenDialogs((n) => n + 1);
    let done = false;
    return () => {
      if (done) return;
      done = true;
      setOpenDialogs((n) => n - 1);
    };
  }, []);

  const host = useMemo<ModalHost>(() => ({ layer, register }), [layer, register]);
  const modal = openDialogs > 0;

  return (
    <ModalHostContext.Provider value={host}>
      <div className="app-shell" data-modal={modal ? 'true' : 'false'}>
        <header className="app-shell__topbar" inert={modal}>
          <span className="app-shell__title">{title}</span>
          <div className="app-shell__status">{status}</div>
          <div className="app-shell__controls">{controls}</div>
        </header>
        <main className="app-shell__main" inert={modal}>
          {banners !== undefined && <div className="app-shell__banners">{banners}</div>}
          <div className="app-shell__grid">{children}</div>
        </main>
        <div className="app-shell__dialog-layer" ref={setLayer} />
        <aside className="app-shell__stop" aria-label="Stop">
          {stop}
        </aside>
      </div>
    </ModalHostContext.Provider>
  );
}
