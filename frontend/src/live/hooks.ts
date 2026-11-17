import { createContext, createElement, useContext, useEffect, useRef, useState } from 'react';
import type { ReactElement, ReactNode } from 'react';
import { useSyncExternalStore } from 'react';
import type { ApiClient } from '../api/client.ts';
import type { Bootstrap, Event, RobotState } from '../api/types.ts';
import type { ConnectionStatus, ControlView, LiveStore } from './store.ts';

const LiveStoreContext = createContext<LiveStore | null>(null);
const ApiContext = createContext<ApiClient | null>(null);

export function ApiProvider({
  api,
  children,
}: {
  api: ApiClient;
  children: ReactNode;
}): ReactElement {
  return createElement(ApiContext.Provider, { value: api }, children);
}

/** The REST client; panels use it for the few requests of their own (recording, diagnostics). */
export function useApi(): ApiClient {
  const api = useContext(ApiContext);
  if (api === null) throw new Error('useApi needs an ApiProvider above it');
  return api;
}

export function LiveStoreProvider({
  store,
  children,
}: {
  store: LiveStore;
  children: ReactNode;
}): ReactElement {
  return createElement(LiveStoreContext.Provider, { value: store }, children);
}

export function useLiveStore(): LiveStore {
  const store = useContext(LiveStoreContext);
  if (store === null) throw new Error('useLiveStore needs a LiveStoreProvider above it');
  return store;
}

export function useConnection(): ConnectionStatus {
  const store = useLiveStore();
  return useSyncExternalStore(
    (listener) => store.subscribe('connection', listener),
    () => store.getConnection(),
  );
}

export function useBootstrap(): Bootstrap | null {
  const store = useLiveStore();
  return useSyncExternalStore(
    (listener) => store.subscribe('bootstrap', listener),
    () => store.getBootstrap(),
  );
}

export function useStale(robotId: string): boolean {
  const store = useLiveStore();
  return useSyncExternalStore(
    (listener) => store.subscribe(`stale:${robotId}`, listener),
    () => store.isStale(robotId),
  );
}

/** The newest `control_state` of a robot (who holds control), or null before the first. */
export function useControl(robotId: string): ControlView | null {
  const store = useLiveStore();
  return useSyncExternalStore(
    (listener) => store.subscribe(`control:${robotId}`, listener),
    () => store.getControl(robotId),
  );
}

export function useEvents(): readonly Event[] {
  const store = useLiveStore();
  return useSyncExternalStore(
    (listener) => store.subscribe('events', listener),
    () => store.getEvents(),
  );
}

export function useSelfTestRunning(): boolean {
  const store = useLiveStore();
  return useSyncExternalStore(
    (listener) => store.subscribe('events', listener),
    () => store.getSelfTestRunning(),
  );
}

function same(a: unknown, b: unknown): boolean {
  if (Object.is(a, b)) return true;
  if (Array.isArray(a) && Array.isArray(b)) {
    const x = a as unknown[];
    const y = b as unknown[];
    return x.length === y.length && x.every((value, index) => Object.is(value, y[index]));
  }
  return false;
}

/**
 * A selected part of one robot's newest state. The component re-renders only when the selected
 * value changes (`Object.is`, or element by element for arrays), and at most `maxHz` times a
 * second, so a 125 Hz stream does not re-render the page.
 */
export function useRobot<T>(
  robotId: string,
  select: (state: RobotState | null) => T,
  maxHz = 10,
): T {
  const store = useLiveStore();
  const selectRef = useRef(select);
  useEffect(() => {
    selectRef.current = select;
  });
  const [held, setHeld] = useState<{ robotId: string; value: T }>(() => ({
    robotId,
    value: select(store.getState(robotId)),
  }));

  const heldRef = useRef(held);
  useEffect(() => {
    heldRef.current = held;
  });

  useEffect(() => {
    const periodMs = 1000 / maxHz;
    let lastEmitMs = -Infinity;
    let timer: ReturnType<typeof setTimeout> | null = null;
    const evaluate = (): void => {
      timer = null;
      const next = selectRef.current(store.getState(robotId));
      lastEmitMs = performance.now();
      setHeld((current) =>
        current.robotId === robotId && same(current.value, next)
          ? current
          : { robotId, value: next },
      );
    };
    const onState = (): void => {
      if (timer !== null) return;
      const next = selectRef.current(store.getState(robotId));
      if (same(heldRef.current.value, next) && heldRef.current.robotId === robotId) return;
      const wait = lastEmitMs + periodMs - performance.now();
      if (wait <= 0) evaluate();
      else timer = setTimeout(evaluate, wait);
    };
    const unsubscribe = store.onState(robotId, onState);
    onState();
    return (): void => {
      unsubscribe();
      if (timer !== null) clearTimeout(timer);
    };
  }, [store, robotId, maxHz]);

  return held.robotId === robotId ? held.value : select(store.getState(robotId));
}
