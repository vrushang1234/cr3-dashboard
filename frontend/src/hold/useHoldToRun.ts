import { useCallback, useLayoutEffect, useRef, useState } from 'react';
import type { KeyboardEvent, MouseEvent, PointerEvent as ReactPointerEvent } from 'react';
import {
  HoldToRunController,
  type HoldCallbacks,
  type HoldEnvironment,
  type HoldStopReason,
  type HoldTiming,
} from './holdToRun.ts';

export interface UseHoldToRunOptions extends HoldCallbacks, Partial<HoldTiming> {
  /** When true, no run starts, and a run in progress stops with reason `disabled`. */
  disabled?: boolean;
  /** Test seam: replaces window, document and timers. */
  environment?: HoldEnvironment;
}

export interface HoldBindings {
  onPointerDown: (event: ReactPointerEvent<HTMLElement>) => void;
  onKeyDown: (event: KeyboardEvent<HTMLElement>) => void;
  onClick: (event: MouseEvent<HTMLElement>) => void;
  onContextMenu: (event: MouseEvent<HTMLElement>) => void;
}

export interface UseHoldToRunResult {
  /** Spread onto the control element. */
  bind: HoldBindings;
  /** True while a run is in progress. */
  running: boolean;
  /** Stops a run in progress with reason `aborted` (connection lost, dialog opened). */
  abort: () => void;
}

export type { HoldStopReason };

/**
 * Binds a HoldToRunController to a control element. The controller is created once per
 * component and stopped with reason `unmount` when the component unmounts.
 */
export function useHoldToRun(options: UseHoldToRunOptions): UseHoldToRunResult {
  const {
    onStart,
    onHeartbeat,
    onStop,
    disabled = false,
    environment,
    heartbeatIntervalMs,
    stallLimitMs,
  } = options;
  const [running, setRunning] = useState(false);
  const controllerRef = useRef<HoldToRunController | null>(null);

  const timing: Partial<HoldTiming> = {};
  if (heartbeatIntervalMs !== undefined) timing.heartbeatIntervalMs = heartbeatIntervalMs;
  if (stallLimitMs !== undefined) timing.stallLimitMs = stallLimitMs;

  const getController = (): HoldToRunController => {
    controllerRef.current ??= new HoldToRunController(
      { onStart, onHeartbeat, onStop },
      timing,
      environment,
    );
    return controllerRef.current;
  };

  // Keep the controller's callbacks, timing and disabled state current. Layout effects run
  // synchronously after the DOM commit, so a control that becomes disabled stops before the
  // browser paints it as disabled.
  useLayoutEffect(() => {
    const c = getController();
    c.setCallbacks({ onStart, onHeartbeat, onStop });
    c.setTiming(timing);
    c.setDisabled(disabled);
  });

  useLayoutEffect(() => {
    const c = getController();
    c.setRunningListener(setRunning);
    return () => {
      c.setRunningListener(null);
      c.dispose();
    };
    // getController is stable in effect: it only reads a ref.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, []);

  const onPointerDown = useCallback((event: ReactPointerEvent<HTMLElement>) => {
    const c = controllerRef.current;
    if (c === null) return;
    if (c.pointerDown(event.nativeEvent, event.currentTarget)) {
      // Keep the press from selecting text or starting a drag.
      event.preventDefault();
    }
  }, []);

  const onKeyDown = useCallback((event: KeyboardEvent<HTMLElement>) => {
    // Decision 24: no keyboard activation. Swallow the keys that would click a button.
    if (event.key === ' ' || event.key === 'Enter' || event.key === 'Spacebar') {
      event.preventDefault();
    }
  }, []);

  const onClick = useCallback((event: MouseEvent<HTMLElement>) => {
    // A click (including one synthesised from the keyboard) never does anything.
    event.preventDefault();
  }, []);

  const onContextMenu = useCallback((event: MouseEvent<HTMLElement>) => {
    // Suppress the menu over the control; the run itself is stopped by the window listener.
    event.preventDefault();
  }, []);

  const abort = useCallback(() => {
    controllerRef.current?.abort();
  }, []);

  return { bind: { onPointerDown, onKeyDown, onClick, onContextMenu }, running, abort };
}
