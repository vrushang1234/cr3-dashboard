import { useEffect, useRef } from 'react';
import type { Event } from '../../api/types.ts';
import { useEvents } from '../../live/hooks.ts';

/**
 * Calls `handler` once for every event of the robot that arrives after this hook was first
 * rendered, oldest first. Events already in the log at that moment are not replayed.
 */
export function useNewEvents(robotId: string, handler: (event: Event) => void): void {
  const events = useEvents();
  const lastSeq = useRef<number | null>(null);
  lastSeq.current ??= events.at(-1)?.seq ?? 0;
  const handlerRef = useRef(handler);
  useEffect(() => {
    handlerRef.current = handler;
  });
  useEffect(() => {
    const seen = lastSeq.current ?? 0;
    const fresh: Event[] = [];
    for (let i = events.length - 1; i >= 0; i -= 1) {
      const event = events[i];
      if (event === undefined || event.seq <= seen) break;
      fresh.push(event);
    }
    const newest = fresh[0];
    if (newest === undefined) return;
    lastSeq.current = newest.seq;
    for (const event of fresh.reverse()) {
      if (event.robot_id === robotId) handlerRef.current(event);
    }
  }, [events, robotId]);
}
