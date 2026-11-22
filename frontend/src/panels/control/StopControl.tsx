import { useEffect, useRef, useState, type ReactElement } from 'react';
import { createPortal } from 'react-dom';
import type { RobotDescriptor } from '../../api/types.ts';
import { StatusIcon } from '../../components/icons.tsx';
import { useApi, useRobot } from '../../live/hooks.ts';
import { STOP_NOTE, StopButton } from '../../shell/StopButton.tsx';
import { powerAvailable } from './access.ts';
import { ESTOP_TEXT, STOP_UNCONFIRMED_TEXT } from './text.ts';
import './control.css';

/** The wait for the server's answer to a Stop request before the operator is told. */
export const STOP_ANSWER_WAIT_MS = 1000;

/**
 * The content of the fixed Stop region: the software Stop and, when the server did not answer,
 * the instruction to use the emergency stop button. One press sends one `POST /stop`; nothing
 * is repeated. The software Stop is a convenience; the physical E-stop is the safety device.
 *
 * `robots` are the server's robots in configuration order. Only a stoppable robot (`power`
 * available) has a Stop latch (BOARD.md ruling 167; `ui.md` 6.2): the caption says "all robots"
 * only when every robot is stoppable; with robots mixed it says "{n} of {m} robots" and the
 * hidden description names the stoppable robots and those only the physical E-stop stops.
 */
export function StopRegion({ robots }: { robots: readonly RobotDescriptor[] }): ReactElement {
  const api = useApi();
  const [unconfirmed, setUnconfirmed] = useState(false);
  const latest = useRef(0);
  const timer = useRef<ReturnType<typeof setTimeout> | null>(null);

  useEffect(
    () => () => {
      if (timer.current !== null) clearTimeout(timer.current);
    },
    [],
  );

  const onStop = (): void => {
    latest.current += 1;
    const mine = latest.current;
    if (timer.current !== null) clearTimeout(timer.current);
    timer.current = setTimeout(() => {
      if (latest.current === mine) setUnconfirmed(true);
    }, STOP_ANSWER_WAIT_MS);
    api.send('POST', '/stop', { reason: 'Stop button' }).then(
      () => {
        if (latest.current !== mine) return;
        if (timer.current !== null) clearTimeout(timer.current);
        timer.current = null;
        setUnconfirmed(false);
      },
      () => {
        if (latest.current !== mine) return;
        if (timer.current !== null) clearTimeout(timer.current);
        timer.current = null;
        setUnconfirmed(true);
      },
    );
  };

  const stoppable = robots.filter(powerAvailable).map((r) => r.name);
  const others = robots.filter((r) => !powerAvailable(r)).map((r) => r.name);
  const all = others.length === 0;
  return (
    <div className="stop-region" data-testid="stop-region">
      <StopButton
        onStop={onStop}
        caption={
          all ? 'all robots' : `${String(stoppable.length)} of ${String(robots.length)} robots`
        }
        description={
          all
            ? STOP_NOTE
            : `Software stop for ${stoppable.join(', ')} only; ${others.join(', ')} can be stopped only with the physical E-stop. The physical E-stop is the safety device.`
        }
        data-testid="stop-button"
      />
      {unconfirmed && (
        <p className="stop-unconfirmed" role="alert" data-testid="stop-unconfirmed">
          <StatusIcon status="critical" size={16} /> {STOP_UNCONFIRMED_TEXT}
        </p>
      )}
    </div>
  );
}

/**
 * Covers the page, except the Stop region, while the Stop sequence has reached
 * `estop_required`. Everything beneath it is out of reach of the pointer and the keyboard.
 */
export function EstopOverlay({
  robot,
  many,
}: {
  robot: RobotDescriptor;
  many: boolean;
}): ReactElement | null {
  const required = useRobot(robot.id, (s) => s?.control.stop.phase === 'estop_required', 5);
  const ref = useRef<HTMLDivElement>(null);

  useEffect(() => {
    if (!required) return undefined;
    const keepFocusAway = (): void => {
      const active = document.activeElement;
      if (active === null || active === document.body) return;
      if (ref.current?.contains(active) === true) return;
      if (active.closest('.app-shell__stop') !== null) return;
      if (active instanceof HTMLElement) active.blur();
      ref.current?.focus();
    };
    keepFocusAway();
    document.addEventListener('focusin', keepFocusAway);
    return () => {
      document.removeEventListener('focusin', keepFocusAway);
    };
  }, [required]);

  if (!required) return null;
  return createPortal(
    <div
      ref={ref}
      className="estop-overlay"
      role="alertdialog"
      aria-modal="true"
      aria-label="Emergency stop required"
      tabIndex={-1}
      data-testid="estop-overlay"
    >
      <div className="estop-overlay__box">
        <StatusIcon status="critical" size={48} />
        <h2 className="estop-overlay__title">Press the emergency stop button</h2>
        {many && <p className="estop-overlay__robot">{robot.name}</p>}
        <p className="estop-overlay__text">{ESTOP_TEXT}</p>
      </div>
    </div>,
    document.body,
  );
}
