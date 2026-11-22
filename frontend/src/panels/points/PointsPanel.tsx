import { useEffect, useId, useRef, useState, type ReactElement } from 'react';
import { ApiError } from '../../api/client.ts';
import type { RobotDescriptor } from '../../api/types.ts';
import { ConfirmDialog } from '../../components/ConfirmDialog.tsx';
import { Button } from '../../components/controls.tsx';
import { Badge, Panel } from '../../components/display.tsx';
import { useApi } from '../../live/hooks.ts';
import { isImplemented, useMotionAccess } from '../jog/access.ts';
import {
  CLEARING_STATES,
  forPointsPanel,
  framesMoved,
  framesOf,
  usePointsAccess,
  usePointsView,
  type FramesSeen,
  type PointsView,
} from './access.ts';
import { DragSection } from './DragSection.tsx';
import { useNewEvents } from './events.ts';
import { GotoSection } from './GotoSection.tsx';
import { useClearWhenChanged } from './panelState.ts';
import {
  CONFIRM_CONTROL_LOST,
  HINT_POINT_NAME,
  NAME_TOO_LONG,
  PLAN_FRAMES_DIFFER,
  PLAN_OUTSIDE_LIMITS,
  POINT_NAME_MAX,
} from './text.ts';
import type { GotoPath, PointView } from './types.ts';
import { useGotoPlan } from './useGotoPlan.ts';
import '../control/control.css';
import '../jog/jog.css';
import './points.css';

export interface PointsPanelProps {
  robot: RobotDescriptor;
}

/** The arm is "here" when every measured joint is this close to the point's (`M6` 10). */
export const HERE_TOLERANCE_DEG = 0.1;

const POSE_LABELS = ['X', 'Y', 'Z', 'Rx', 'Ry', 'Rz'] as const;

const fixed = (value: number): string => value.toFixed(2);

/** The server names a name that is too long as the field problem `too_long`, with any message. */
function isNameTooLong(error: ApiError): boolean {
  const fields = (error.body.details as { fields?: unknown } | null | undefined)?.fields;
  return (
    error.body.code === 'invalid_request' &&
    Array.isArray(fields) &&
    fields.some(
      (f: unknown) =>
        typeof f === 'object' &&
        f !== null &&
        (f as { path?: unknown }).path === 'name' &&
        (f as { problem?: unknown }).problem === 'too_long',
    )
  );
}

function messageOf(error: unknown): string {
  if (!(error instanceof ApiError)) return 'The request failed.';
  return isNameTooLong(error) ? NAME_TOO_LONG : error.body.message;
}

function isHere(point: PointView, view: PointsView | null): boolean {
  const joints = view?.joints ?? null;
  if (view === null || !view.fresh || joints === null) return false;
  if (joints.length !== point.joints_deg.length) return false;
  return point.joints_deg.every(
    (j, i) => Math.abs(j - (joints[i] ?? Infinity)) <= HERE_TOLERANCE_DEG,
  );
}

type Dialog =
  | { kind: 'save' }
  | { kind: 'rename'; point: PointView }
  | { kind: 'reteach'; point: PointView }
  | { kind: 'delete'; point: PointView };

/**
 * Saved points, the check of a path to one, the hold-to-run go-to, and the drag toggle (`M6` 10).
 * Every request is sent once and never repeated. Nothing here moves the arm except the hold-to-run
 * button, which needs a pointer held on it; no key starts a motion (ruling 48).
 */
export function PointsPanel({ robot }: PointsPanelProps): ReactElement {
  const api = useApi();
  const view = usePointsView(robot.id);
  const access = usePointsAccess(robot, view);
  const gotoAccess = forPointsPanel(useMotionAccess(robot, 'goto'));
  const dragAccess = forPointsPanel(useMotionAccess(robot, 'drag'));
  const goto = useGotoPlan(robot);
  const hasGoto = isImplemented(robot, 'goto');
  const hasDrag = isImplemented(robot, 'drag');

  const [points, setPoints] = useState<PointView[] | null>(null);
  const [loadError, setLoadError] = useState<string | null>(null);
  const [name, setName] = useState('');
  const [dialog, setDialog] = useState<Dialog | null>(null);
  const [renameValue, setRenameValue] = useState('');
  const [dialogProblem, setDialogProblem] = useState<string | null>(null);
  const [pending, setPending] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [holding, setHolding] = useState(false);
  const nameId = useId();
  const renameId = useId();

  const base = `/robots/${encodeURIComponent(robot.id)}/points`;

  // The list is loaded at start and after every `point` event of the robot. A slow answer to an
  // older read never replaces a newer one.
  const loadSeq = useRef(0);
  const alive = useRef(true);
  useEffect(() => {
    alive.current = true;
    return () => {
      alive.current = false;
    };
  }, []);
  // The active frames as of the newest message and as of the last read of the list.
  const framesNow = useRef<FramesSeen | null>(null);
  const framesAtFetch = useRef<FramesSeen | null>(null);
  const load = (): void => {
    framesAtFetch.current = framesNow.current;
    loadSeq.current += 1;
    const mine = loadSeq.current;
    api
      .get<PointView[]>(base)
      .then((list) => {
        if (!alive.current || mine !== loadSeq.current) return;
        setPoints(list);
        setLoadError(null);
        // The list changed (or was read again): an error about the list's old state is gone.
        setError(null);
      })
      .catch((e: unknown) => {
        if (!alive.current || mine !== loadSeq.current) return;
        setLoadError(messageOf(e));
      });
  };
  useEffect(() => {
    load();
    // Once at start; later reads follow the `point` events.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [robot.id]);
  useNewEvents(robot.id, (event) => {
    if (event.kind === 'point') load();
  });

  // `frames_match` is the server's, computed from the active frames: the list is read again when
  // an active frame's index changed or a component of its definition moved by more than the
  // server's tolerance since the LAST read (a slow drift still reads once it has moved that far; a
  // value that jitters across a rounding boundary never reads).
  useEffect(() => {
    const frames = framesOf(view);
    framesNow.current = frames;
    if (frames === null) return;
    if (framesAtFetch.current === null) framesAtFetch.current = frames;
    else if (framesMoved(framesAtFetch.current, frames)) load();
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [view]);

  // The plan card is cleared when the state becomes drag, stop_latched, error or disconnected.
  if (view !== null && CLEARING_STATES.includes(view.state) && goto.card !== null) goto.clear();

  // The row a plan was made for stays findable inside the scrolling list: it is scrolled into
  // view when a plan is asked for. The user's own scrolling is not touched afterwards.
  const listRef = useRef<HTMLUListElement>(null);
  const plannedPointId = goto.card?.pointId ?? null;
  const plannedPlanId = goto.card?.plan?.plan_id ?? null;
  useEffect(() => {
    if (plannedPointId === null) return;
    const rows = listRef.current?.querySelectorAll<HTMLElement>('[data-testid="point-item"]');
    const row = Array.from(rows ?? []).find((el) => el.dataset.pointId === plannedPointId);
    // jsdom has no scrollIntoView.
    if (row !== undefined && 'scrollIntoView' in row) row.scrollIntoView({ block: 'nearest' });
  }, [plannedPointId, plannedPlanId]);

  // R4C-N6: `point-error` goes when its cause is gone: the list was read again (a `point` event, a
  // frame change), or what the controls need changed (lock, fresh data, at rest).
  useClearWhenChanged(`${access.blocked ?? ''}|${access.notAtRest ?? ''}`, () => {
    setError(null);
  });

  // Ruling 136(d): a dialog stays on the screen while its action is not possible: its confirm button
  // is disabled and the reason is shown. Only Cancel (or Escape) closes it. It no longer judges "at
  // rest" itself: the server's answer at confirm decides. These dialogs hold no server token. A
  // latched Stop does not disable them (ruling 152(b)): they send nothing to the robot and the core
  // allows them under a latch; only lost control does.
  const dialogReason: string | null = !access.youHold
    ? (access.blocked ?? CONFIRM_CONTROL_LOST)
    : null;

  /** Sends one request. Never repeated; the answer is shown and nothing else happens. */
  const act = async (
    method: 'POST' | 'PATCH' | 'DELETE',
    path: string,
    body?: unknown,
  ): Promise<{ value: PointView } | null> => {
    setPending(true);
    setError(null);
    try {
      return { value: await api.send<PointView>(method, path, body) };
    } catch (e) {
      setError(messageOf(e));
      return null;
    } finally {
      if (alive.current) setPending(false);
    }
  };

  const replace = (point: PointView): void => {
    setPoints((list) => {
      const current = list ?? [];
      return current.some((p) => p.point_id === point.point_id)
        ? current.map((p) => (p.point_id === point.point_id ? point : p))
        : [...current, point];
    });
  };

  const closeDialog = (): void => {
    setDialog(null);
    setDialogProblem(null);
  };

  const confirmSave = (): void => {
    if (dialogReason !== null) return;
    const wanted = name;
    closeDialog();
    if (wanted.trim().length > POINT_NAME_MAX) {
      setError(NAME_TOO_LONG);
      return;
    }
    void act('POST', base, { name: wanted }).then((result) => {
      if (result === null) return;
      replace(result.value);
      setName('');
    });
  };

  const confirmRename = (): void => {
    if (dialogReason !== null || dialog?.kind !== 'rename') return;
    const wanted = renameValue.trim();
    if (wanted === '' || wanted === dialog.point.name) {
      setDialogProblem(wanted === '' ? 'Type a name.' : 'The name is the same as before.');
      return;
    }
    if (wanted.length > POINT_NAME_MAX) {
      setDialogProblem(NAME_TOO_LONG);
      return;
    }
    const target = dialog.point;
    closeDialog();
    void act('PATCH', `${base}/${encodeURIComponent(target.point_id)}`, {
      name: wanted,
    }).then((result) => {
      if (result !== null) replace(result.value);
    });
  };

  const confirmReteach = (): void => {
    if (dialogReason !== null || dialog?.kind !== 'reteach') return;
    const target = dialog.point;
    closeDialog();
    void act('PATCH', `${base}/${encodeURIComponent(target.point_id)}`, {
      reteach: true,
    }).then((result) => {
      if (result !== null) replace(result.value);
    });
  };

  const confirmDelete = (): void => {
    if (dialogReason !== null || dialog?.kind !== 'delete') return;
    const target = dialog.point;
    closeDialog();
    void act('DELETE', `${base}/${encodeURIComponent(target.point_id)}`).then((result) => {
      if (result !== null) {
        setPoints((list) => (list ?? []).filter((p) => p.point_id !== target.point_id));
      }
    });
  };

  const goReason = hasGoto ? (gotoAccess.blocked ?? gotoAccess.busy) : null;
  // Under Save only what prevents saving; the reason a path cannot be checked is shown with the list.
  const saveHint = access.blocked ?? access.notAtRest;
  const listHint = saveHint === null ? goReason : null;
  const saveDisabled =
    pending || access.blocked !== null || access.notAtRest !== null || name.trim() === '';
  const editDisabled = pending || access.blocked !== null;
  const reteachDisabled = editDisabled || access.notAtRest !== null;

  return (
    <Panel
      title="Points"
      className={robot.end_effector === null ? 'span-12' : 'span-8'}
      data-testid="panel-points"
    >
      <div className="points-panel">
        {/* T6.24b (ruling 133(a)): the sections that matter with a hand on a compliant arm come first, in the
            teaching order (drag, save, go to); the list of points, the only part that grows, comes last. */}
        {hasDrag && <DragSection robot={robot} access={dragAccess} view={view} />}
        <div className="control-section" data-testid="point-save-section">
          <h3 className="control-section__title">Save the arm&apos;s position</h3>
          <div className="control-row">
            <div className="text-field">
              <label htmlFor={nameId}>Point name</label>
              <input
                id={nameId}
                type="text"
                data-testid="point-name"
                value={name}
                autoComplete="off"
                onChange={(e) => {
                  setName(e.target.value);
                }}
              />
            </div>
            <Button
              variant="primary"
              data-testid="point-save"
              disabled={saveDisabled}
              onClick={() => {
                setDialog({ kind: 'save' });
              }}
            >
              Save
            </Button>
            {saveHint === null && name.trim() === '' && (
              <p className="control-hint" data-testid="point-name-hint">
                {HINT_POINT_NAME}
              </p>
            )}
          </div>
          {saveHint !== null && (
            <p className="control-hint" data-testid="points-hint">
              {saveHint}
            </p>
          )}
          {error !== null && (
            <p className="control-note jog-refusal" role="alert" data-testid="point-error">
              {error}
            </p>
          )}
        </div>

        {hasGoto && (
          <GotoSection
            robot={robot}
            access={gotoAccess}
            goto={goto}
            holding={holding}
            setHolding={setHolding}
            pointExists={(id) => (points ?? []).some((p) => p.point_id === id)}
          />
        )}
        <div className="control-section" data-testid="point-list-section">
          <h3 className="control-section__title">Saved points</h3>
          {loadError !== null && (
            <p className="control-note jog-refusal" role="alert" data-testid="point-load-error">
              {loadError}
            </p>
          )}
          {points !== null && points.length === 0 && (
            <p className="control-note" data-testid="point-empty">
              No points are saved yet.
            </p>
          )}
          {listHint !== null && (
            <p className="control-hint" data-testid="points-hint">
              {listHint}
            </p>
          )}
          <ul
            className="points-list"
            data-testid="point-list"
            tabIndex={0}
            aria-label="Saved points"
            ref={listRef}
          >
            {(points ?? []).map((point) => (
              <PointRow
                key={point.point_id}
                point={point}
                view={view}
                hasGoto={hasGoto}
                editDisabled={editDisabled}
                reteachDisabled={reteachDisabled}
                planDisabled={pending || holding || goReason !== null || access.blocked !== null}
                onRename={() => {
                  setRenameValue(point.name);
                  setDialogProblem(null);
                  setDialog({ kind: 'rename', point });
                }}
                onReteach={() => {
                  setDialog({ kind: 'reteach', point });
                }}
                onDelete={() => {
                  setDialog({ kind: 'delete', point });
                }}
                planned={goto.card?.pointId === point.point_id}
                onPlan={(path) => {
                  goto.request(point.point_id, path);
                }}
              />
            ))}
          </ul>
        </div>
      </div>

      <ConfirmDialog
        open={dialog?.kind === 'save'}
        title="Save this position?"
        confirmLabel="Save point"
        confirmDisabled={dialogReason !== null}
        unavailableReason={dialogReason}
        onConfirm={confirmSave}
        onCancel={closeDialog}
      >
        <div data-testid="confirm-point-save">
          <p className="control-confirm-text">
            The arm&apos;s present position will be stored under the name{' '}
            <strong data-testid="confirm-point-name">{name.trim()}</strong>.
          </p>
          <PositionTable title="Position as reported now" view={view} />
        </div>
      </ConfirmDialog>

      <ConfirmDialog
        open={dialog?.kind === 'rename'}
        title="Rename the point"
        confirmLabel="Rename"
        confirmDisabled={dialogReason !== null}
        unavailableReason={dialogReason}
        onConfirm={confirmRename}
        onCancel={closeDialog}
      >
        <div data-testid="confirm-point-rename">
          <div className="text-field">
            <label htmlFor={renameId}>New name</label>
            <input
              id={renameId}
              type="text"
              data-testid="point-rename-input"
              value={renameValue}
              autoComplete="off"
              onChange={(e) => {
                setRenameValue(e.target.value);
                setDialogProblem(null);
              }}
            />
          </div>
          {dialogProblem !== null && (
            <p className="control-hint" role="alert" data-testid="point-rename-problem">
              {dialogProblem}
            </p>
          )}
        </div>
      </ConfirmDialog>

      <ConfirmDialog
        open={dialog?.kind === 'reteach'}
        title="Replace the stored position?"
        tone="warning"
        confirmLabel="Re-teach"
        confirmDisabled={dialogReason !== null}
        unavailableReason={dialogReason}
        onConfirm={confirmReteach}
        onCancel={closeDialog}
      >
        <div data-testid="confirm-point-reteach">
          {dialog?.kind === 'reteach' && (
            <>
              <p className="control-confirm-text">
                The position stored for <strong>{dialog.point.name}</strong> will be replaced by the
                arm&apos;s present one.
              </p>
              <PositionTable
                title="Stored and present joints"
                view={view}
                stored={dialog.point.joints_deg}
              />
            </>
          )}
        </div>
      </ConfirmDialog>

      <ConfirmDialog
        open={dialog?.kind === 'delete'}
        title="Delete the point?"
        tone="warning"
        confirmLabel="Delete point"
        confirmDisabled={dialogReason !== null}
        unavailableReason={dialogReason}
        onConfirm={confirmDelete}
        onCancel={closeDialog}
      >
        <div data-testid="confirm-point-delete">
          {dialog?.kind === 'delete' && (
            <p className="control-confirm-text">
              Delete the point <strong>{dialog.point.name}</strong>? This cannot be undone.
            </p>
          )}
        </div>
      </ConfirmDialog>
    </Panel>
  );
}

function PositionTable({
  title,
  view,
  stored,
}: {
  title: string;
  view: PointsView | null;
  stored?: number[];
}): ReactElement {
  const joints = view?.joints ?? null;
  const pose = view?.pose ?? null;
  return (
    <div className="points-position" data-testid="point-position">
      <p className="control-note">{title}</p>
      <table className="points-table">
        <thead>
          <tr>
            <th scope="col">Joint</th>
            {stored !== undefined && <th scope="col">Stored (deg)</th>}
            <th scope="col">{stored !== undefined ? 'Present (deg)' : 'Angle (deg)'}</th>
          </tr>
        </thead>
        <tbody>
          {(joints ?? []).map((angle, i) => (
            <tr key={i}>
              <th scope="row">{`J${String(i + 1)}`}</th>
              {stored !== undefined && (
                <td data-testid={`point-stored-j${String(i + 1)}`}>
                  {stored[i] === undefined ? '-' : fixed(stored[i])}
                </td>
              )}
              <td data-testid={`point-present-j${String(i + 1)}`}>{fixed(angle)}</td>
            </tr>
          ))}
        </tbody>
      </table>
      {stored === undefined && (
        <>
          <p className="control-note" data-testid="point-present-pose">
            Pose:{' '}
            {pose === null
              ? 'unknown'
              : pose.map((v, i) => `${POSE_LABELS[i] ?? ''} ${fixed(v)}`).join(', ')}
          </p>
          <p className="control-note" data-testid="point-present-frames">
            Active user frame {view?.userIndex ?? '?'}, active tool {view?.toolIndex ?? '?'}.
          </p>
        </>
      )}
    </div>
  );
}

interface PointRowProps {
  point: PointView;
  view: PointsView | null;
  hasGoto: boolean;
  editDisabled: boolean;
  reteachDisabled: boolean;
  planDisabled: boolean;
  /** The plan card is for this point. */
  planned: boolean;
  onRename: () => void;
  onReteach: () => void;
  onDelete: () => void;
  onPlan: (path: GotoPath) => void;
}

function PointRow({
  point,
  view,
  hasGoto,
  editDisabled,
  reteachDisabled,
  planDisabled,
  planned,
  onRename,
  onReteach,
  onDelete,
  onPlan,
}: PointRowProps): ReactElement {
  const framesDiffer = point.frames_match === false;
  const outsideLimits = point.inside_limits === false;
  const here = isHere(point, view);
  const checkDisabled = planDisabled || framesDiffer || outsideLimits;
  let checkReason: string | null = null;
  if (framesDiffer) checkReason = PLAN_FRAMES_DIFFER;
  else if (outsideLimits) checkReason = PLAN_OUTSIDE_LIMITS;
  return (
    <li
      className="points-row"
      data-testid="point-item"
      data-point-id={point.point_id}
      data-revision={String(point.revision)}
      data-planned={planned ? 'true' : undefined}
    >
      <div className="points-row__head">
        <strong className="points-row__name" data-testid="point-item-name">
          {point.name}
        </strong>
        {here && (
          <span data-testid="point-here">
            <Badge tone="accent">arm is here</Badge>
          </span>
        )}
        {framesDiffer && (
          <span data-testid="point-frames">
            <Badge>frames differ</Badge>
          </span>
        )}
        {outsideLimits && (
          <span data-testid="point-limits">
            <Badge>outside the joint limits</Badge>
          </span>
        )}
      </div>
      <p className="points-row__values" data-testid="point-item-joints">
        Joints (deg): {point.joints_deg.map(fixed).join(', ')}
      </p>
      <p className="points-row__values" data-testid="point-item-pose">
        Pose: {point.pose.map((v, i) => `${POSE_LABELS[i] ?? ''} ${fixed(v)}`).join(', ')} (user{' '}
        {point.user_index}, tool {point.tool_index})
      </p>
      <div className="control-row">
        {hasGoto && (
          <>
            <Button
              size="sm"
              data-testid="point-plan-joint"
              disabled={checkDisabled}
              title={checkReason ?? undefined}
              onClick={() => {
                onPlan('joint');
              }}
            >
              Check joint path
            </Button>
            <Button
              size="sm"
              data-testid="point-plan-linear"
              disabled={checkDisabled}
              title={checkReason ?? undefined}
              onClick={() => {
                onPlan('linear');
              }}
            >
              Check linear path
            </Button>
          </>
        )}
        <Button size="sm" data-testid="point-rename" disabled={editDisabled} onClick={onRename}>
          Rename
        </Button>
        <Button
          size="sm"
          data-testid="point-reteach"
          disabled={reteachDisabled}
          onClick={onReteach}
        >
          Re-teach
        </Button>
        <Button size="sm" data-testid="point-delete" disabled={editDisabled} onClick={onDelete}>
          Delete
        </Button>
      </div>
      {checkReason !== null && hasGoto && (
        <p className="control-hint" data-testid="point-plan-hint">
          {checkReason}
        </p>
      )}
    </li>
  );
}
