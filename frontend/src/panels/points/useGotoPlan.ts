import { useCallback, useEffect, useRef, useState } from 'react';
import { ApiError } from '../../api/client.ts';
import type { Plan, RobotDescriptor } from '../../api/types.ts';
import { useApi } from '../../live/hooks.ts';
import { useNewEvents } from './events.ts';
import type { GotoPath } from './types.ts';

/** How often a plan that is still being planned is read (`M6` 10). The page sets no deadline. */
export const PLAN_POLL_MS = 250;

export interface PlanCard {
  /** `planning` before the server has answered; `error` when the request itself failed. */
  status: Plan['status'] | 'error';
  pointId: string;
  path: GotoPath;
  plan: Plan | null;
  refusal: { code: string; message: string } | null;
  /** `performance.now()` when `plan` was received, for the "valid for n s" count-down. */
  receivedMs: number;
  /** The plan was asked for by the page after a release short of the point. */
  continued: boolean;
}

export interface GotoPlan {
  card: PlanCard | null;
  /** One request for a plan; the plan shown so far is deleted. Never repeated. */
  request: (pointId: string, path: GotoPath, continued?: boolean) => void;
  /** Forgets the card without sending anything. */
  clear: () => void;
  /**
   * A motion was started from this plan, so the server has used it up (`session.md` 7) and answers
   * a DELETE for it "not found": the page does not ask.
   */
  started: (planId: string) => void;
}

function fromPlan(plan: Plan, pointId: string, path: GotoPath, continued: boolean): PlanCard {
  return {
    status: plan.status,
    pointId,
    path,
    plan,
    refusal:
      plan.refusal === null ? null : { code: plan.refusal.code, message: plan.refusal.message },
    receivedMs: performance.now(),
    continued,
  };
}

function errorOf(error: unknown): { code: string; message: string } {
  if (error instanceof ApiError) return { code: error.body.code, message: error.body.message };
  return { code: 'internal', message: 'The request failed.' };
}

/**
 * The one plan card of the Points panel (`M6` 10): a request for a `goto_point` plan, the
 * progress while it is planned (the `plan` events and one read every 250 ms), and its end.
 * A new request replaces the card and deletes the plan it showed. A plan moves nothing.
 */
export function useGotoPlan(robot: RobotDescriptor): GotoPlan {
  const api = useApi();
  const [card, setCard] = useState<PlanCard | null>(null);
  const cardRef = useRef<PlanCard | null>(null);
  const requestSeq = useRef(0);
  const usedPlans = useRef(new Set<string>());
  const alive = useRef(true);
  useEffect(() => {
    cardRef.current = card;
  });
  useEffect(() => {
    alive.current = true;
    return () => {
      alive.current = false;
    };
  }, []);

  const base = `/robots/${encodeURIComponent(robot.id)}/plans`;
  const planPath = (id: string): string => `${base}/${encodeURIComponent(id)}`;

  const apply = useCallback((plan: Plan): void => {
    setCard((current) =>
      current?.plan?.plan_id === plan.plan_id
        ? fromPlan(plan, current.pointId, current.path, current.continued)
        : current,
    );
  }, []);

  const request = (pointId: string, path: GotoPath, continued = false): void => {
    const shown = cardRef.current?.plan ?? null;
    if (
      shown !== null &&
      !usedPlans.current.has(shown.plan_id) &&
      (shown.status === 'planning' || shown.status === 'ready')
    ) {
      void api.send('DELETE', planPath(shown.plan_id)).catch(() => {
        /* the plan expires by itself */
      });
    }
    requestSeq.current += 1;
    const mine = requestSeq.current;
    const pending: PlanCard = {
      status: 'planning',
      pointId,
      path,
      plan: null,
      refusal: null,
      receivedMs: performance.now(),
      continued,
    };
    cardRef.current = pending;
    setCard(pending);
    api
      .send<Plan>('POST', base, { kind: 'goto_point', point_id: pointId, path })
      .then((plan) => {
        if (!alive.current) return;
        if (mine !== requestSeq.current) {
          // Replaced while it was on its way: do not leave the superseded plan behind.
          void api.send('DELETE', planPath(plan.plan_id)).catch(() => {
            /* the plan expires by itself */
          });
          return;
        }
        const next = fromPlan(plan, pointId, path, continued);
        cardRef.current = next;
        setCard(next);
      })
      .catch((error: unknown) => {
        if (!alive.current || mine !== requestSeq.current) return;
        const next: PlanCard = {
          ...pending,
          status: 'error',
          refusal: errorOf(error),
          receivedMs: performance.now(),
        };
        cardRef.current = next;
        setCard(next);
      });
  };

  const clear = (): void => {
    requestSeq.current += 1;
    cardRef.current = null;
    setCard(null);
  };

  // Progress while planning: one read every 250 ms. Errors end the card; nothing is repeated.
  const planning = card?.status === 'planning' && card.plan !== null;
  const planId = card?.plan?.plan_id ?? null;
  useEffect(() => {
    if (!planning || planId === null) return undefined;
    let cancelled = false;
    let timer: ReturnType<typeof setTimeout> | null = null;
    const tick = (): void => {
      timer = setTimeout(() => {
        if (cancelled) return;
        api
          .get<Plan>(planPath(planId))
          .then((plan) => {
            if (cancelled) return;
            apply(plan);
            tick();
          })
          .catch((error: unknown) => {
            if (cancelled) return;
            setCard((current) =>
              current?.plan?.plan_id === planId
                ? { ...current, status: 'error', refusal: errorOf(error) }
                : current,
            );
          });
      }, PLAN_POLL_MS);
    };
    tick();
    return () => {
      cancelled = true;
      if (timer !== null) clearTimeout(timer);
    };
    // planPath only depends on the robot id, which keys this panel.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [planning, planId, api, apply]);

  useNewEvents(robot.id, (event) => {
    if (event.kind === 'plan') apply(event.data.plan);
  });

  const started = (planId: string): void => {
    usedPlans.current.add(planId);
  };

  return { card, request, clear, started };
}
