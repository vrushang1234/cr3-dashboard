import { useEffect, useRef, useState, type ReactElement } from 'react';
import { createPortal } from 'react-dom';
import type { RobotDescriptor } from '../../api/types.ts';
import { StatusIcon } from '../../components/icons.tsx';
import { useApi, useRobot } from '../../live/hooks.ts';
import { StopButton } from '../../shell/StopButton.tsx';
import { ESTOP_TEXT, STOP_UNCONFIRMED_TEXT } from './text.ts';
import './control.css';

/** The wait for the server's answer to a Stop request before the operator is told. */
export const STOP_ANSWER_WAIT_MS = 1000;

/**
 * The content of the fixed Stop region: the software Stop and, when the server did not answer,
 * the instruction to use the emergency stop button. One press sends one `POST /stop`; nothing
 * is repeated. The software Stop is a convenience; the physical E-stop is the safety device.
 *
 * `stopped` are the robots with `power` available, the only ones Stop latches (BOARD.md ruling
 * 167), out of `total` robots. The caption says "all robots" only when that is true; otherwise it
 * says how many of how many, and the button's description names them.
 */
export function StopRegion({
  stopped,
  total,
}: {
  stopped: readonly RobotDescriptor[];
  total: number;
}): ReactElement {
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

  const all = stopped.length === total;
  return (
    <div className="stop-region" data-testid="stop-region">
      <StopButton
        onStop={onStop}
        caption={all ? 'all robots' : `${String(stopped.length)} of ${String(total)} robots`}
        robotNames={all ? [] : stopped.map((r) => r.name)}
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
