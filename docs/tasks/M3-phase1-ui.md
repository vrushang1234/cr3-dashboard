# Milestone 3 — the Phase 1 user interface

Wires the monitor-only dashboard onto the components of `T3.0-frontend-foundation.md`: generated
API types, the two WebSockets, the panels, stale-data handling, the version handshake, recording
controls, diagnostics export, the self-test, and browser tests against the real server with a fake
robot. Tag when the gate is green: `phase-1`.

Specifications: `docs/architecture/api.md` (the contract; the UI is built against it and nothing
else), `session.md` sections 2 and 4, `core.md` sections 7.1, 10 and 13 for meaning. `PLAN.md`
section 5 and section 10 items 22, 29 to 33. Where a document is silent or wrong, stop and report.

Rules for the whole milestone:

- **No keyboard shortcuts** (decision 24). Every action is a mouse action on a visible control.
- **No robot fact is compiled in.** Joint count, limits, names, capabilities, the 3D model and the
  presence of every panel come from `Bootstrap` (`api.md` 8).
- **The UI never retries or queues a command.** `GET` requests and socket connections may be
  retried; nothing else.
- API types come only from `src/api/generated/` (`api.md` 10).
- Phase 2–4 controls are not built here. The UI shows nothing for a capability that is not
  `implemented`.
- Only T3.0 components are used for controls, readouts, plots and the 3D view. A missing component
  is reported, not improvised.

## 1. Work packages

| Task | Owner | Model | Wave | Files (nobody else edits these) | Needs |
|---|---|---|---|---|---|
| T3.1 Generated types and REST client | implementer | Opus | A | `frontend/package.json`, `package-lock.json`, `index.html`, `tools/gen-api.ts`, `tools/build-info-plugin.ts`, `src/api/**`, `tests/unit/api/**` | T2.4 (`openapi.json`) |
| T3.2 Live data layer | implementer | Opus | A | `frontend/src/live/**`, `tests/unit/live/**` | section 2 interfaces |
| T3.3 Shell, top bar, boot and refusal pages | implementer | Sonnet | B | `frontend/src/app/**`, `src/main.tsx`, `tests/unit/app/**` | section 2 |
| T3.4 Status panel | implementer | Sonnet | B | `frontend/src/panels/status/**`, `tests/unit/panels/status/**` | section 2 |
| T3.5 Plots and 3D view panels | implementer | Opus | B | `frontend/src/panels/plots/**`, `src/panels/viewer/**`, their unit tests | section 2 |
| T3.6 Record, Log, Diagnostics and Self-test panels | implementer | Sonnet | B | `frontend/src/panels/record/**`, `src/panels/log/**`, their unit tests | section 2 |
| T3.7 Simulator panel | implementer | Sonnet | B | `frontend/src/panels/simulator/**`, its unit tests | section 2 |
| T3.8 Browser tests | tester | Opus | A–C | `tests/e2e/**` | this file only, to write; the merged UI and M2 server, to run |

Wave B packages are built in parallel against the interfaces of section 2, each with a small fake
of `LiveStore` in its own unit tests. T3.3 owns the one file that mounts the panels; a panel
exports a single component and registers nothing itself. T3.8 is written from sections 4 to 6
without reading the UI's source.

## 2. Interfaces between the packages

### 2.1 T3.1: `src/api/`

```ts
// src/api/generated/schema.ts, meta.ts      generated; never edited (api.md 10)
// src/api/types.ts                          re-exports with short names, no new shapes:
export type { Bootstrap, RobotDescriptor, RobotState, Event, PlotMessage, RecordingInfo,
              SelfTestStatus, StoredFile, ErrorBody, ErrorCode /* ... */ };

// src/api/client.ts
export class ApiError extends Error { readonly status: number; readonly body: ErrorBody; }
export interface ApiClient {
  readonly clientId: string;
  readonly buildId: string;
  get<T>(path: string): Promise<T>;                     // may be retried by the caller
  send<T>(method: 'POST' | 'PUT' | 'PATCH' | 'DELETE', path: string, body?: unknown): Promise<T>;  // sent once
}
export function createApiClient(): ApiClient;           // token from <meta name="cr3-token">, client id from sessionStorage
export function newClientId(): string;                  // replaces the stored id (after close code 4410)
```

- Every request carries `X-CR3-Token`, `X-CR3-Client` and `X-CR3-Build`. A response that is not
  2xx throws `ApiError` with the parsed `ErrorResponse`; a response that cannot be parsed throws
  `ApiError` with code `internal`.
- `package.json` gains the development dependency `openapi-typescript`, the script `gen:api`, and
  a `prebuild` that runs `gen:api -- --check`. `build-info-plugin.ts` adds `apiSchemaSha256`.
  `index.html` gains `<meta name="cr3-token" content="__CR3_SESSION_TOKEN__">`, exactly once.

### 2.2 T3.2: `src/live/`

```ts
export type SocketStatus = 'connecting' | 'open' | 'closed';
export type Refusal =
  | { kind: 'server_unreachable' } | { kind: 'server_restarted' } | { kind: 'build_mismatch' }
  | { kind: 'schema_mismatch' }    | { kind: 'server_stopped' };
export interface ConnectionStatus {
  phase: 'booting' | 'live' | 'reconnecting' | 'refused';
  telemetry: SocketStatus;
  control: SocketStatus;
  refusal: Refusal | null;
  timeSynced: boolean;
  lastPongAgeMs: number | null;
}
export interface LiveStore {
  start(): void;                                        // bootstrap, then both sockets
  stop(): void;
  getBootstrap(): Bootstrap | null;
  getConnection(): ConnectionStatus;
  getState(robotId: string): RobotState | null;         // the newest `state` message
  isStale(robotId: string): boolean;                    // section 3
  getEvents(): readonly Event[];                        // oldest first; at most 5000 kept
  getSelfTestRunning(): boolean;
  subscribe(topic: 'connection' | 'events' | 'bootstrap' | `state:${string}` | `stale:${string}`,
            listener: () => void): () => void;
  onState(robotId: string, listener: (state: RobotState) => void): () => void;   // every message, not throttled
  onPlot(robotId: string, listener: (batch: PlotMessage) => void): () => void;
  setPlotsWanted(owner: string, wanted: boolean): void; // plots are subscribed while any owner wants them
  setSelfTestVisibility(report: { plotsVisible: boolean; viewerVisible: boolean }): void;
}
export function createLiveStore(api: ApiClient): LiveStore;

// src/live/hooks.ts
export function useLiveStore(): LiveStore;
export function useConnection(): ConnectionStatus;
export function useBootstrap(): Bootstrap | null;
export function useRobot<T>(robotId: string, select: (state: RobotState | null) => T, maxHz?: number): T;
export function useStale(robotId: string): boolean;
export function useEvents(): readonly Event[];
```

- `useRobot` re-renders its component only when the selected value changes (compared with
  `Object.is`, or element by element for arrays), and at most `maxHz` times a second (default 10).
  Nothing above a panel subscribes to `state:` topics: **the page is not re-rendered at the
  telemetry rate.** `LivePlot` and `ArmViewer3D` are fed through `onPlot` and `onState` and their
  imperative handles.
- The store is plain TypeScript with no React in it, and is created once.

## 3. Behaviour of the live data layer (T3.2)

**Boot.**

1. `GET /bootstrap`.

| Outcome | Then |
|---|---|
| 200, and `api_schema_sha256` equals `API_SCHEMA_SHA256` | open both sockets |
| 200, hashes differ | refusal `schema_mismatch` |
| `409 build_mismatch` | refusal `build_mismatch` |
| `401` | refusal `server_restarted` |
| no answer, or 5xx | refusal `server_unreachable`; ask `GET /health` every 2 s; when it answers, reload the page once |

2. Telemetry socket: `hello` with `robots: null`, `plots` as wanted, and the `instance_id` and
   `last_event_seq` the store holds (null at first). Control socket: `hello`, then five pings 50 ms
   apart, then one every `ping_interval_ms`, or every `selftest_ping_interval_ms` while a self-test
   runs, when it also sends `selftest_report` once a second.

**Sockets.**

- Close codes are handled as `api.md` 6.1: 4401 gives `server_restarted`; 4409 gives
  `build_mismatch`; 4410 draws a new client id and reconnects; 1001 gives `server_stopped` and
  retries; anything else retries. Retry delays are 0.5, 1, 2, 2, ... s. While either socket is
  closed after having been open, `phase` is `reconnecting`.
- A refusal of kind `build_mismatch`, `schema_mismatch` or `server_restarted` is final: the
  sockets are closed and nothing reconnects. (`server_restarted` offers Reload; the page also
  reloads itself once if `GET /health` then shows a different `instance_id`.)
- Events: `events_reset` true empties the list; events are appended in order; an event whose `seq`
  is not the last plus one closes the telemetry socket and reconnects with `last_event_seq` (a
  defect that must not show as a silent gap).
- Plot batches are passed to `onPlot` listeners as they arrive; the store keeps none.

**Stale data** (`PLAN.md` item 22). `isStale(robot)` is true when any holds:

| | Condition |
|---|---|
| S1 | the telemetry socket is not open |
| S2 | no `state` for that robot for `telemetry.stale_after_ms` (300 ms), checked by a 100 ms timer |
| S3 | the newest state has `feedback == null` or `feedback.fresh == false` |

When stale, every value that comes from `feedback` is drawn in the stale style and keeps its last
number; the 3D view keeps its pose under a "stale" badge; plots receive nothing and so show a gap.
Robot state, messages, links and alarms come from the server itself and are stale only under S1
or S2. Nothing in the UI extrapolates or repeats a sample.

## 4. What the page shows

`data-testid` values are binding: the browser tests find elements by them and by nothing else.
"R" stands for the robot id, "N" for a joint number from 1.

### 4.1 Shell, top bar, boot (T3.3)

| Element | `data-testid` | Content and attributes |
|---|---|---|
| application root | `app` | `data-phase` = `ConnectionStatus.phase` |
| boot screen | `boot` | shown until `live`; "Connecting to the dashboard server." |
| refusal page | `refusal` | replaces the whole application; `data-kind` = the refusal kind; the texts of `api.md` 9; for `server_unreachable`: "The dashboard server is not running. Start it; this page will reconnect by itself."; a Reload button `refusal-reload` except for `server_unreachable` |
| connection banner | `banner-connection` | a `Banner` (warning) while `phase` is `reconnecting`: "Connection to the dashboard server lost. Reconnecting." |
| robot selector | `robot-select` | present only with more than one robot |
| server link | `topbar-server` | `StatusPill`; `data-state` = `open` or `closed` |
| robot state | `topbar-state` | `StatusPill` with icon and word; `data-state` = the state name; status colour: good for `enabled_idle`, `streaming`, `drag`; warning for `disabled`, `powered_off`, `powering_on`, `enabled_unclaimed`, `paused`, `stop_latched`, `external_control`; critical for `error`, `wrong_robot`; serious for `disconnected`, `not_in_tcp_mode` |
| state message | `topbar-message` | `RobotState.message` |
| robot mode | `topbar-mode` | "{robot_mode} {robot_mode_name}"; `data-stale` |
| speed ratio | `topbar-speed-ratio` | the controller's `speed_ratio_percent`; `data-stale` |
| control holder | `topbar-control` | "Monitoring only" while `lock.available` is false |
| simulated badge | `topbar-sim` | a `Badge` "Simulated robot", only for a simulated robot |
| theme toggle | `theme-toggle` | T3.0 |
| Stop region | `stop-region` | In this milestone it holds **no button** (decision): the text "Monitoring only. This dashboard is not controlling the robot. To stop the robot use the physical E-stop." `StopButton` appears with Phase 2 |

A full-width critical `Banner` `banner-robot` shows `message` while the state is `disconnected`,
`not_in_tcp_mode`, `wrong_robot` or `external_control`.

### 4.2 Status (T3.4), `data-testid="panel-status"`

| Element | `data-testid` | Content |
|---|---|---|
| joint angle | `joint-N-angle` | `NumericReadout`, deg, 2 decimals; `data-stale`; `data-value` = the unformatted number |
| joint travel | `joint-N-travel` | `Meter` from `limit_lower_deg` to `limit_upper_deg` with marks `margin_deg` inside; when `limits_configured` is false the range is the ceiling and the row carries a `Badge` "limits not set" |
| joint speed, current, temperature | `joint-N-speed`, `joint-N-current`, `joint-N-temperature` | deg/s 2 decimals; 2 decimals, no unit; deg C 1 decimal |
| tool pose | `tcp-x`, `tcp-y`, `tcp-z`, `tcp-rx`, `tcp-ry`, `tcp-rz` | mm and deg, 2 decimals; `data-value`; `data-stale` |
| frames | `frames` | "user {u}, tool {t}" |
| flags | `flag-enabled`, `flag-error`, `flag-drag`, `flag-running`, `flag-queue-running` | `StatusPill`; `data-on` = `true` or `false` |
| digital inputs, outputs | `di-grid`, `do-grid` | `BitGrid`, view only; `data-mask` = the hex string |
| alarm list | `alarm-list` | `DataTable`: source, joint, id, description, cause, solution; a joint-limit alarm names its joint and side; `data-count`; empty text "No alarms." |
| one alarm | `alarm-{source}-{id}` | a row |
| refresh alarms | `alarm-refresh` | `POST .../alarms/refresh` |
| links | `link-dashboard`, `link-feedback` | state and message; `data-state` |
| feedback health | `health` | packet rate, lag, backlog events, resync events, reconnects |

### 4.3 Plots and 3D view (T3.5)

| Element | `data-testid` | Content |
|---|---|---|
| plots panel | `panel-plots` | four `LivePlot`s, 60 s window, one series per joint: `plot-angle` (deg), `plot-speed` (deg/s), `plot-current`, `plot-temperature` (deg C). Each carries `data-samples` = the number of samples appended since mount and `data-gaps` = the number of gaps drawn |
| 3D panel | `panel-viewer` | `ArmViewer3D` for `ui_model`; joints from every `state` with fresh feedback |
| viewer stale badge | `viewer-stale` | present while stale |
| model check | `viewer-model-check` | the distance in mm between `getFlangePositionMm()` and the reported tool position; `data-error-mm`; `data-status` = `ok` (at most 1.0 mm), `warning` (above), or `not_comparable` when `user_index` or `tool_index` is not 0 |

- The plots panel calls `setPlotsWanted` while it is mounted and the document is visible, and
  appends each batch through the plot's imperative handle. `gap_before`, a break in
  `first_packet_seq`, and a return from stale each draw a gap (`data-gaps` rises).
- The x axis is server time (`t_ms`).
- The model check is `PLAN.md` item 31: the 3D model against the controller's own kinematics.
- Both panels report their visibility to `setSelfTestVisibility`.

### 4.4 Record, Log, Diagnostics, Self-test (T3.6)

| Element | `data-testid` | Content |
|---|---|---|
| record panel | `panel-record` | |
| label | `record-label` | optional text, validated as `api.md` |
| start, stop | `record-start`, `record-stop` | `Button`s; exactly one is enabled |
| status | `record-status` | `data-status` = `idle` or `recording`; while recording: `record-rows`, `record-duration`, `record-dropped` (critical style when above 0), `record-path` |
| list | `record-list` | `DataTable`: name, started, duration, rows, dropped, size, status; each row `record-item` with `data-name`; a delete button per finished row behind a `ConfirmDialog` |
| log panel | `panel-log` | `LogList` of events; each entry `log-entry` with `data-seq`, `data-kind`, `data-level`; a `SegmentedControl` `log-filter` (all, warnings and errors) and a `Toggle` `log-exchanges` to hide `exchange` events |
| save diagnostics | `diagnostics-note`, `diagnostics-save`, `diagnostics-path` | a note field; the button calls `POST /diagnostics`; the absolute path of the file is then shown with "Upload this file by hand." |
| self-test | `selftest-run`, `selftest-progress`, `selftest-result` | Run starts a 60 s test; the result shows the verdict (`data-verdict`), every check with value, limit and pass or fail, and every unmet condition; while it runs: "Keep this tab in front with the plots and the 3D view visible." |

Paths are shown as text that can be selected; the UI offers no download.

### 4.5 Simulator (T3.7), `data-testid="panel-simulator"`, only for a simulated robot

`Button`s and `Toggle`s that call `POST /sim/{id}/control`, each with the listed operation:
`sim-demo-motion` (`demo_motion`), `sim-leave-tcp-mode` (`set_fault tcp_mode error_reply` and back
to `none`), `sim-drop-dashboard` and `sim-drop-feedback` (`drop_connections`), `sim-unplug`
(`set_listening` false then true for both ports, with `drop_connections`), `sim-alarm`
(`set_alarms` with controller 17 and servo joint 3 id 10, and clear), `sim-pause-feedback`
(`set_fault feedback_pause_s 0.15`). The panel says: "These controls act on the simulated robot
only."

## 5. Acceptance criteria

T3.1:

1. `npm run gen:api -- --check` passes on a clean checkout and fails after any edit to
   `openapi.json` or to a generated file. `npm run build` fails when the check fails.
2. `build-info.json` has `apiSchemaSha256` equal to `API_SCHEMA_SHA256`; the built `index.html`
   contains `__CR3_SESSION_TOKEN__` exactly once.
3. `ApiClient` sends the three headers on every request, never repeats a `send`, and maps every
   error body to `ApiError`.
4. No type or constant describing an API model, message or error code is written by hand anywhere
   in `src/` (a lint rule or test forbids importing from `generated/` outside `src/api/` and
   declaring the model names elsewhere).

T3.2:

5. Boot, sockets, events and stale rules of section 3, each proven with fake timers and a fake
   socket: every row of the boot table; every close code; the reconnect delays; resume with
   `last_event_seq`; reset; the three stale conditions and recovery from each.
6. The ping schedule, including the switch during a self-test and `selftest_report`.
7. `useRobot` re-renders only on a changed selection and no faster than `maxHz`; with a 30 Hz
   state stream, a component selecting one unchanging field renders once.
8. No command is ever sent a second time: a test fails any `send` whose promise rejected and was
   followed by the same request.

Panels and shell (T3.3 to T3.7):

9. Every element of section 4 exists with its `data-testid` and attributes, uses the named T3.0
   component, and shows the stated content for a fake store.
10. For a `Bootstrap` with two robots, four joints and no `ui_model`, the page renders the
    selector, four joint rows and four series per plot, and no 3D panel: nothing is hard-coded.
11. No capability that is not `implemented` produces any control. No element of the page reacts
    to a key press other than text entry in the three text fields and the browser's own focus
    movement.
12. `npm run typecheck`, `lint`, `format:check`, `test` and `build` pass; the T3.0 tests still
    pass.

## 6. T3.8 Browser tests (tester)

`tests/e2e/` is its own small Node project (its `package.json` and lockfile pin `@playwright/test`
to the version `frontend/` uses) so that the tests are written and owned apart from the UI. Its
Playwright configuration starts the real server before the tests,

```
$CR3_PYTHON -m backend.api --sim --port 8137 --config tests/e2e/config.yaml
            --data-dir <temporary folder> --ui-dir frontend/dist
```

(`CR3_PYTHON` defaults to `python`), waits for `GET /api/v1/health`, and runs Chromium at
1280x720. The fake robot is steered through `POST /api/v1/sim/{id}/control`, called from the page
context with the page's own token. Every test asserts on `data-testid` elements and their
attributes, on files the server wrote, or on recorded network traffic, never on sleeps alone.

| Id | Scenario | Expected |
|---|---|---|
| E01 | open the page | `app` reaches `data-phase="live"` within 5 s; `topbar-state` is `disabled`; `topbar-sim` present; no console error; no request to any host but `localhost:8137` |
| E02 | values | each `joint-N-angle` and `tcp-*` `data-value` equals the fake robot's `snapshot` within 0.01 |
| E03 | demo motion on | within 3 s the joint values change; each plot's `data-samples` rises by 125 +/- 15 per second over 4 s with `data-gaps` 0; the 3D canvas changes between two screenshots; `viewer-model-check` has `data-status="ok"` |
| E04 | `feedback_pause_s` 0.15 | no element stays stale afterwards; `health` shows one more backlog event |
| E05 | drop the feedback connection and stop listening | within 1 s the readouts have `data-stale="true"`, `viewer-stale` is present, `topbar-state` is `disconnected` with the status-packets message; after listening again everything recovers within 5 s and the plots show one more gap |
| E06 | leave TCP mode, both forms in turn | `topbar-state` `not_in_tcp_mode`, `banner-robot` with the DobotStudio Pro instruction; recovery within 5 s of returning |
| E07 | alarms | `set_alarms` (controller 17, servo joint 3 id 10) shows `alarm-controller-17` and `alarm-servo-10` with description and joint 3, `topbar-state` `error`; clearing empties the list |
| E08 | record 6 s with a label | `record-status` `recording`, rows rising about 125 a second; after stop the CSV at `record-path` exists with the 56-column header and 750 +/- 40 rows, `dropped` 0; the list shows it; delete removes the files |
| E09 | save diagnostics with a note | the zip at `diagnostics-path` exists and its `manifest.json` holds the note |
| E10 | self-test (the test asks for 10 s through the API while the page is open) | `selftest-result` appears with a verdict of `pass` or `incomplete`, never `fail`; the ping interval measured on the control socket was about 100 ms during the run |
| E11 | kill and restart the server process | `banner-connection` appears; after the restart the page shows `refusal` `server_restarted` or has reloaded itself, and ends `live`; no `POST`, `PUT` or `DELETE` was re-sent |
| E12 | intercept `GET /bootstrap` and answer `409 build_mismatch` | `refusal` with `data-kind="build_mismatch"`; both sockets closed and none reopened within 5 s |
| E13 | break and restore the telemetry socket from the test (route abort) | `log-entry` sequence numbers stay contiguous with no duplicate |
| E14 | a second tab | both tabs live with equal values; closing one does not disturb the other |
| E15 | keys | pressing every letter, digit, Space, Enter, Escape and the arrow keys with focus on the body sends no request and changes no `data-*` state |
| E16 | Stop region | present at 1280x720 and 1920x1080, nothing overlaps it, it contains no button, and the page text nowhere describes Stop as a safety function |
| E17 | two-robot configuration (`tests/e2e/config-two.yaml`) | `robot-select` present; switching shows the other robot's values; each robot records independently |
| E18 | rendering budget: demo motion, plots, 3D view and a recording for 20 s under 4x CPU throttling | the largest gap between `ping` frames on the control socket is at most 250 ms; no `plot` batch arrived with `gap_before` |
| E19 | cross-origin | a page served from another port that requests `/api/v1/bootstrap` and opens `/ws/telemetry` gets nothing: 403 on both |

## 7. Definition of done

In `frontend/`: `npm ci`, `npm run typecheck`, `npm run lint`, `npm run format:check`, `npm test`,
`npm run build`. In `tests/e2e/`: `npm ci`, `npx playwright test`. At the root: the commands of
`M2-phase1-server.md` section 11.

Milestone 3, and with it Phase 1, is done when:

1. Every criterion of section 5 is met and E01 to E19 pass here and in CI on Windows and Linux.
2. `scripts/setup` followed by `scripts/start --sim` on a clean clone opens a working dashboard.
3. The orchestrator has walked through the Phase 1 robot test of `PLAN.md` section 6 against the
   fake robot in a real browser, using the Simulator panel for the TCP-mode and cable steps, and a
   60 s self-test in that browser ended `pass`.
4. The Phase 1 section of `docs/robot-day.md` and the three guides exist (T2.12).
5. The reviewer's findings are resolved.
