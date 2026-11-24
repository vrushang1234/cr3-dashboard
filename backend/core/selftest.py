"""The timing self-test (core.md 13).

It answers one question: with the browser drawing plots and the 3D view and a recording running,
can this machine hold a 30 ms loop and fresh feedback? ``start`` launches one tick-probe thread
per robot; the web layer measures its own probes and hands them to ``finish`` when the time is up.
"""

from __future__ import annotations

import contextlib
import gc
import json
import logging
import math
import threading
import time
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import TYPE_CHECKING, Any, Final

from backend.control.ticker import PeriodicTicker
from backend.core.errors import CoreError, StorageError
from backend.core.platform_support import process_priority
from backend.core.recording import RecordingError
from backend.core.state_machine import RobotState
from backend.core.storage import write_atomic
from backend.core.tracker import is_fresh
from backend.robot.wire import format_number

if TYPE_CHECKING:
    from backend.core.registry import DeviceRegistry
    from backend.core.snapshot import PlotSample

__all__ = [
    "CHECK_LIMITS",
    "TICK_PERIOD_S",
    "SelfTest",
    "SelfTestCheck",
    "SelfTestCondition",
    "SelfTestError",
    "SelfTestProgress",
    "SelfTestResult",
    "WebProbeResults",
    "verdict_for",
]

TICK_PERIOD_S: Final[float] = 0.030
GATE_DURATION_S: Final[float] = 60.0
MIN_DURATION_S: Final[float] = 10.0
MAX_DURATION_S: Final[float] = 600.0
RESULT_FORMAT_VERSION: Final[int] = 1
_LATE_NS: Final[int] = 5_000_000  # a tick that woke more than 5 ms after due is late
_NS_PER_MS: Final[int] = 1_000_000
_NS_PER_S: Final[int] = 1_000_000_000
_JOIN_TIMEOUT_S: Final[float] = 3.0
_PLOT_PAGE: Final[int] = 500  # plot samples read at once
_log: Final = logging.getLogger(__name__)
_UTC_FORMAT: Final[str] = "%Y-%m-%dT%H:%M:%SZ"
_STAMP_FORMAT: Final[str] = "%Y%m%dT%H%M%SZ"
_BAD_STATES: Final = frozenset({RobotState.DISCONNECTED, RobotState.NOT_IN_TCP_MODE})

# (name, limit, unit) of core.md 13.3, in table order. A value passes when it is <= the limit.
CHECK_LIMITS: Final[tuple[tuple[str, float, str], ...]] = (
    ("tick_late_fraction", 0.001, "fraction"),
    ("tick_interval_max_ms", 45.0, "ms"),
    ("ticks_skipped", 0.0, "count"),
    ("ticks_not_fresh", 0.0, "count"),
    ("publish_gap_max_ms", 50.0, "ms"),
    ("feedback_lag_p99_ms", 20.0, "ms"),
    ("backlog_events", 0.0, "count"),
    ("event_loop_delay_max_ms", 50.0, "ms"),
    ("ping_interval_max_ms", 250.0, "ms"),
    ("ping_age_max_ms", 150.0, "ms"),
    ("recording_dropped_rows", 0.0, "count"),
    ("gc_pause_max_ms", 10.0, "ms"),
)


class SelfTestError(CoreError):
    """The self-test cannot do what was asked. ``code`` is an API error code."""

    code: str

    def __init__(self, code: str, message: str) -> None:
        self.code = code
        super().__init__(message)


@dataclass(frozen=True, slots=True)
class WebProbeResults:
    """What the web layer measured during a run (core.md 13.2), handed to ``finish``.

    A measurement the web layer could not make is ``None`` (the check is then "not measured" and
    the run cannot pass). The three booleans say whether the condition held for the whole run.
    """

    event_loop_delay_max_ms: float | None
    ping_interval_max_ms: float | None
    ping_age_max_ms: float | None
    telemetry_subscribed_throughout: bool  # a client subscribed to plots the whole time
    control_pinging_throughout: bool  # a control connection sent pings the whole time
    page_visible_throughout: bool  # that page reported its plots and 3D view visible


@dataclass(frozen=True, slots=True)
class SelfTestProgress:
    """A run in progress, or none."""

    running: bool
    test_id: str | None
    elapsed_s: float | None
    duration_s: float | None


@dataclass(frozen=True, slots=True)
class SelfTestCheck:
    """One check of core.md 13.3 (the API's ``SelfTestCheck``)."""

    name: str
    value: float | None  # None: not measured
    limit: float
    unit: str
    passed: bool | None
    robot_id: str | None  # the robot that gave the worst value, for per-robot checks


@dataclass(frozen=True, slots=True)
class SelfTestCondition:
    """One condition of a run that counts for the Phase 1 gate."""

    name: str
    met: bool
    detail: str


@dataclass(frozen=True, slots=True)
class SelfTestResult:
    """The outcome of a run (the API's ``SelfTestResult``)."""

    test_id: str
    started_utc: str
    duration_s: float
    verdict: str  # "pass", "fail" or "incomplete"
    checks: tuple[SelfTestCheck, ...]
    conditions: tuple[SelfTestCondition, ...]
    path: str  # the stored result file
    process_priority: str = "unknown"  # the server's priority class when the run ended

    def to_json(self) -> dict[str, Any]:
        """The stored form: the API's fields plus ``format_version``."""
        return {
            "format_version": RESULT_FORMAT_VERSION,
            "test_id": self.test_id,
            "started_utc": self.started_utc,
            "duration_s": self.duration_s,
            "verdict": self.verdict,
            "checks": [
                {
                    "name": c.name,
                    "value": c.value,
                    "limit": c.limit,
                    "unit": c.unit,
                    "passed": c.passed,
                    "robot_id": c.robot_id,
                }
                for c in self.checks
            ],
            "conditions": [
                {"name": c.name, "met": c.met, "detail": c.detail} for c in self.conditions
            ],
            "path": self.path,
            "process_priority": self.process_priority,
        }


def verdict_for(
    checks: tuple[SelfTestCheck, ...], conditions: tuple[SelfTestCondition, ...]
) -> str:
    """``fail`` if any check is outside its limit; else ``incomplete`` if any check was not
    measured or any condition is unmet; else ``pass`` (core.md 13.3)."""
    if any(check.passed is False for check in checks):
        return "fail"
    if any(check.passed is None for check in checks) or any(not c.met for c in conditions):
        return "incomplete"
    return "pass"


def _worst(
    name: str, limit: float, per_robot: dict[str, dict[str, float | None]]
) -> tuple[float | None, str | None]:
    """The worst value of a per-robot check and its robot; ``None`` if a robot was not measured
    and no robot exceeded the limit."""
    measured = [(v, rid) for rid, values in per_robot.items() if (v := values[name]) is not None]
    worst = max(measured, default=None, key=lambda pair: pair[0])
    if worst is not None and worst[0] > limit:
        return worst
    unmeasured = [rid for rid, values in per_robot.items() if values[name] is None]
    if unmeasured:
        return None, unmeasured[0]
    return worst if worst is not None else (None, None)


def _percentile(values: list[float], fraction: float) -> float:
    ordered = sorted(values)
    index = max(0, math.ceil(fraction * len(ordered)) - 1)
    return ordered[index]


class _Probe:
    """The tick probe of one robot: one thread ticking every 30 ms."""

    def __init__(self, unit: Any, robot_id: str) -> None:
        self.unit = unit
        self.robot_id = robot_id
        self.stop = threading.Event()
        self.thread = threading.Thread(
            target=self._run, name=f"cr3-selftest-{robot_id}", daemon=True
        )
        self.ticks = 0
        self.late = 0
        self.skipped = 0
        self.not_fresh = 0
        self.interval_max_ns = 0
        self.bad_state_ticks = 0
        self.no_recording_ticks = 0
        self.lags: list[float] = []
        self.gap_max_ns = 0
        self.last_rx_ns: int | None = None
        self.failure: str | None = None
        self._last_lag_seq = -1
        self._plot_seq = 0

    def start_plot_cursor(self) -> None:
        """Put the cursor at the newest plot sample, so the run judges only its own publications.

        ``plot_samples`` gives the oldest samples after a cursor first, so it is read until it
        has no more. Read once from 0, the cursor stood up to ten seconds (the plot ring) in the
        past, and the publications before the run were counted in its ``publish_gap_max_ms``:
        a diagnostics export just before a self-test read as a gap of the self-test's (T7.12c).
        """
        seq = 0
        while True:
            samples = self.unit.plot_samples(seq, limit=_PLOT_PAGE)
            if not samples:
                break
            seq = samples[-1].packet_seq
            if len(samples) < _PLOT_PAGE:
                break
        self._plot_seq = seq

    def catch_up(self, end_ns: int) -> None:
        """Take in the publications up to ``end_ns`` that the last tick did not read, so that
        the time from the last publication to the end of the run is not lengthened by up to one
        tick period of the probe's own (T7.12c)."""
        while True:
            samples = self.unit.plot_samples(self._plot_seq, limit=_PLOT_PAGE)
            if not samples:
                return
            for sample in samples:
                if sample.t_rx_ns > end_ns:
                    return
                self._note_sample(sample)
            if len(samples) < _PLOT_PAGE:
                return

    def _note_sample(self, sample: PlotSample) -> None:
        if sample.t_rx_ns != self.last_rx_ns:
            if self.last_rx_ns is not None:
                self.gap_max_ns = max(self.gap_max_ns, sample.t_rx_ns - self.last_rx_ns)
            self.last_rx_ns = sample.t_rx_ns
        self._plot_seq = sample.packet_seq

    def _run(self) -> None:
        ticker = PeriodicTicker(TICK_PERIOD_S)
        ticker.start()
        previous_woke_ns: int | None = None
        try:
            while not self.stop.is_set():
                tick = ticker.wait_next()
                if self.stop.is_set():
                    break
                self.ticks += 1
                self.skipped += tick.skipped
                if tick.woke_ns - tick.due_ns > _LATE_NS:
                    self.late += 1
                if previous_woke_ns is not None:
                    self.interval_max_ns = max(
                        self.interval_max_ns, tick.woke_ns - previous_woke_ns
                    )
                previous_woke_ns = tick.woke_ns
                self._observe(tick.woke_ns)
        except Exception as exc:  # noqa: BLE001 - reported as an unmet condition, not raised
            self.failure = f"{type(exc).__name__}: {exc}"

    def _observe(self, now_ns: int) -> None:
        snapshot = self.unit.snapshot()
        view = snapshot.feedback
        if not is_fresh(view, now_ns):
            self.not_fresh += 1
        if view is not None:
            for value in view.packet.q_actual_deg:
                format_number(value)
            if view.packet_seq != self._last_lag_seq:
                self._last_lag_seq = view.packet_seq
                self.lags.append(view.lag_ms)
        if snapshot.state in _BAD_STATES:
            self.bad_state_ticks += 1
        if snapshot.recording is None:
            self.no_recording_ticks += 1
        samples: tuple[PlotSample, ...] = self.unit.plot_samples(self._plot_seq, limit=_PLOT_PAGE)
        for sample in samples:
            self._note_sample(sample)


class _Run:
    def __init__(self, test_id: str, duration_s: float, started: datetime) -> None:
        self.test_id = test_id
        self.duration_s = duration_s
        self.started = started
        self.started_ns = time.perf_counter_ns()
        self.probes: list[_Probe] = []
        self.started_recordings: dict[str, str] = {}  # robot id -> name of the run's own recording
        self.recording_errors: dict[str, str] = {}
        self.unfinished_recordings: set[str] = set()
        self.recording_dropped_at_start: dict[str, int] = {}
        self.backlog_at_start: dict[str, int] = {}
        self.gc_start_ns: int | None = None
        self.gc_pause_max_ns = 0

    def gc_callback(self, phase: str, _info: dict[str, int]) -> None:
        now_ns = time.perf_counter_ns()
        if phase == "start":
            self.gc_start_ns = now_ns
        elif self.gc_start_ns is not None:
            self.gc_pause_max_ns = max(self.gc_pause_max_ns, now_ns - self.gc_start_ns)
            self.gc_start_ns = None


class SelfTest:
    """Runs the timing self-test against the robots of a registry (core.md 13)."""

    def __init__(self, registry: DeviceRegistry, *, data_dir: Path) -> None:
        self._registry = registry
        self._dir = Path(data_dir) / "selftest"
        self._lock = threading.Lock()
        self._run: _Run | None = None
        # Set at the shutdown's first act without taking `_lock` (ruling 191(b)); read by `start`.
        self._refusing_starts = threading.Event()
        self._latest: SelfTestResult | None = self._load_latest()

    # ------------------------------------------------------------------ public

    def refuse_starts(self) -> None:
        """Make ``start`` refuse with ``shutting_down`` (BOARD.md rulings 187(b), 191(b), 193(b)).
        The flag is set without waiting for any lock. ``start`` reads it under its lock in the
        same block that publishes the run, with nothing between, so a run is either published
        before the shutdown's step 6 and ended there, or never started. It does not mean that
        none is published after this call returns. A run that was published goes on: the
        recordings it has started are stopped by step 6, and those it has yet to start are refused
        by each robot's recorder, which was told first."""
        self._refusing_starts.set()

    def start(self, duration_s: float = GATE_DURATION_S) -> str:
        """Begin a run and return its id; ``selftest_running`` if one is already running,
        ``shutting_down`` once the shutdown has begun."""
        if not MIN_DURATION_S <= duration_s <= MAX_DURATION_S:
            raise SelfTestError(
                "invalid_request",
                f"The self-test lasts {MIN_DURATION_S:.0f} to {MAX_DURATION_S:.0f} seconds.",
            )
        with self._lock:
            if self._refusing_starts.is_set():
                raise SelfTestError("shutting_down", "The dashboard server is stopping.")
            if self._run is not None:
                raise SelfTestError("selftest_running", "A self-test is already running.")
            started = datetime.now(UTC)
            test_id = f"selftest-{started.strftime(_STAMP_FORMAT)}"
            run = _Run(test_id, float(duration_s), started)
            self._run = run
        try:
            for robot_id in self._registry.robot_ids:
                unit = self._registry.unit(robot_id)
                snapshot = unit.snapshot()
                self._start_recording(run, robot_id, unit)
                run.backlog_at_start[robot_id] = snapshot.health.backlog_events
                probe = _Probe(unit, robot_id)
                probe.start_plot_cursor()
                run.probes.append(probe)
            gc.callbacks.append(run.gc_callback)
            run.started_ns = time.perf_counter_ns()
            for probe in run.probes:
                probe.thread.start()
        except BaseException:
            self._abort(run)
            raise
        self._publish("started", test_id, None)
        return test_id

    def status(self) -> SelfTestProgress:
        """The progress of the current run."""
        run = self._run
        if run is None:
            return SelfTestProgress(False, None, None, None)
        elapsed_s = (time.perf_counter_ns() - run.started_ns) / _NS_PER_S
        return SelfTestProgress(True, run.test_id, elapsed_s, run.duration_s)

    def latest(self) -> SelfTestResult | None:
        """The result of the last finished run (also loaded from disk at start-up)."""
        return self._latest

    def finish(self, web: WebProbeResults) -> SelfTestResult:
        """Stop the run, evaluate it with the web layer's measurements and store the result."""
        with self._lock:
            run = self._run
            if run is None:
                raise SelfTestError("not_found", "No self-test is running.")
        end_ns = time.perf_counter_ns()
        elapsed_s = (end_ns - run.started_ns) / _NS_PER_S
        for probe in run.probes:
            probe.stop.set()
        for probe in run.probes:
            probe.thread.join(_JOIN_TIMEOUT_S)
        for probe in run.probes:
            if not probe.thread.is_alive():  # a probe still ticking owns its figures
                probe.catch_up(end_ns)
        with contextlib.suppress(ValueError):
            gc.callbacks.remove(run.gc_callback)

        dropped = self._finish_recordings(run)
        checks = self._checks(run, web, end_ns, dropped)
        conditions = self._conditions(run, web, elapsed_s)
        verdict = verdict_for(checks, conditions)
        # A failed run keeps its recording, a good one deletes it.
        if verdict != "fail":
            self._delete_recordings(run)

        path = self._dir / f"{run.test_id}.json"
        result = SelfTestResult(
            test_id=run.test_id,
            started_utc=run.started.strftime(_UTC_FORMAT),
            duration_s=elapsed_s,
            verdict=verdict,
            checks=checks,
            conditions=conditions,
            path=str(path.resolve()),
            process_priority=process_priority(),
        )
        write_atomic(path, (json.dumps(result.to_json(), indent=1) + "\n").encode("ascii"))
        with self._lock:
            self._latest = result
            self._run = None
        self._publish("finished", run.test_id, verdict)
        return result

    # ------------------------------------------------------------------ recording

    def _start_recording(self, run: _Run, robot_id: str, unit: Any) -> None:
        recorder = unit.recorder()
        active = recorder.active()
        if active is not None:
            run.recording_dropped_at_start[robot_id] = active.dropped_rows
            return
        try:
            info = recorder.start(label="selftest")
        except RecordingError as exc:
            run.recording_errors[robot_id] = f"{exc.code}: {exc}"
            return
        run.started_recordings[robot_id] = info.name
        run.recording_dropped_at_start[robot_id] = 0

    def _finish_recordings(self, run: _Run) -> dict[str, int]:
        """Dropped rows per robot over the run. The run's own recordings are stopped."""
        dropped: dict[str, int] = {}
        for robot_id in self._registry.robot_ids:
            recorder = self._registry.unit(robot_id).recorder()
            before = run.recording_dropped_at_start.get(robot_id)
            if robot_id in run.started_recordings:
                try:
                    info = recorder.stop(reason="operator")
                except RecordingError as exc:
                    if recorder.active() is not None:
                        # The writer has not finished: its file may still be open, so the
                        # recording is kept (never deleted while it is being written).
                        run.unfinished_recordings.add(robot_id)
                        _log.warning(
                            "The self-test recording %s of %s did not stop (%s); it is kept.",
                            run.started_recordings[robot_id],
                            robot_id,
                            exc,
                        )
                    continue
                if before is not None:
                    dropped[robot_id] = info.dropped_rows - before
            else:
                active = recorder.active()
                if active is not None and before is not None:
                    dropped[robot_id] = active.dropped_rows - before
        return dropped

    def _delete_recordings(self, run: _Run) -> None:
        for robot_id, name in run.started_recordings.items():
            if robot_id in run.unfinished_recordings:
                continue  # already logged by _finish_recordings
            try:
                self._registry.unit(robot_id).recorder().delete(name)
            except (RecordingError, StorageError) as exc:
                # The recording stays on disk and in the list; say so, never hide it.
                path = getattr(exc, "path", None) or name
                _log.warning(
                    "The self-test recording %s of %s could not be deleted: %s", path, robot_id, exc
                )

    # ------------------------------------------------------------------ evaluation

    def _checks(
        self, run: _Run, web: WebProbeResults, end_ns: int, dropped: dict[str, int]
    ) -> tuple[SelfTestCheck, ...]:
        per_robot: dict[str, dict[str, float | None]] = {}
        for probe in run.probes:
            gap_ns = probe.gap_max_ns
            if probe.last_rx_ns is not None:
                gap_ns = max(gap_ns, end_ns - probe.last_rx_ns)
            else:
                gap_ns = end_ns - run.started_ns  # no packet at all
            snapshot = probe.unit.snapshot()
            backlog = snapshot.health.backlog_events - run.backlog_at_start.get(probe.robot_id, 0)
            per_robot[probe.robot_id] = {
                "tick_late_fraction": probe.late / probe.ticks if probe.ticks else None,
                "tick_interval_max_ms": (
                    probe.interval_max_ns / _NS_PER_MS if probe.ticks > 1 else None
                ),
                "ticks_skipped": float(probe.skipped) if probe.ticks else None,
                "ticks_not_fresh": float(probe.not_fresh) if probe.ticks else None,
                "publish_gap_max_ms": gap_ns / _NS_PER_MS,
                "feedback_lag_p99_ms": _percentile(probe.lags, 0.99) if probe.lags else None,
                "backlog_events": float(backlog),
                "recording_dropped_rows": (
                    float(dropped[probe.robot_id]) if probe.robot_id in dropped else None
                ),
            }
        server_wide: dict[str, float | None] = {
            "event_loop_delay_max_ms": web.event_loop_delay_max_ms,
            "ping_interval_max_ms": web.ping_interval_max_ms,
            "ping_age_max_ms": web.ping_age_max_ms,
            "gc_pause_max_ms": run.gc_pause_max_ns / _NS_PER_MS,
        }
        checks: list[SelfTestCheck] = []
        for name, limit, unit in CHECK_LIMITS:
            value: float | None
            robot_id: str | None = None
            if name in server_wide:
                value = server_wide[name]
            else:
                value, robot_id = _worst(name, limit, per_robot)
            passed = None if value is None else value <= limit
            checks.append(SelfTestCheck(name, value, limit, unit, passed, robot_id))
        return tuple(checks)

    def _conditions(
        self, run: _Run, web: WebProbeResults, elapsed_s: float
    ) -> tuple[SelfTestCondition, ...]:
        long_enough = run.duration_s >= GATE_DURATION_S and elapsed_s >= run.duration_s - 1.0
        bad = [p.robot_id for p in run.probes if p.bad_state_ticks]
        failed = [p.robot_id for p in run.probes if p.failure is not None]
        no_recording = [
            p.robot_id
            for p in run.probes
            if p.no_recording_ticks or p.robot_id in run.recording_errors
        ]
        return (
            SelfTestCondition(
                "duration",
                long_enough,
                f"ran {elapsed_s:.1f} s; the gate needs at least {GATE_DURATION_S:.0f} s",
            ),
            SelfTestCondition(
                "robots_connected",
                not bad and not failed,
                (
                    "every robot stayed connected and in TCP mode"
                    if not bad and not failed
                    else "not connected throughout: " + ", ".join(bad + failed)
                ),
            ),
            SelfTestCondition(
                "telemetry_client",
                web.telemetry_subscribed_throughout,
                "a telemetry client was subscribed to plots throughout"
                if web.telemetry_subscribed_throughout
                else "no telemetry client was subscribed to plots throughout the run",
            ),
            SelfTestCondition(
                "control_pings",
                web.control_pinging_throughout,
                "a control connection sent pings throughout"
                if web.control_pinging_throughout
                else "no control connection sent pings throughout the run",
            ),
            SelfTestCondition(
                "page_visible",
                web.page_visible_throughout,
                "the page showed its plots and 3D view throughout"
                if web.page_visible_throughout
                else "the page did not show its plots and 3D view throughout the run",
            ),
            SelfTestCondition(
                "recording_active",
                not no_recording,
                (
                    "a recording was active throughout"
                    if not no_recording
                    else "no recording was active throughout for: " + ", ".join(no_recording)
                ),
            ),
        )

    # ------------------------------------------------------------------ helpers

    def _abort(self, run: _Run) -> None:
        for probe in run.probes:
            probe.stop.set()
        for probe in run.probes:
            if probe.thread.is_alive():
                probe.thread.join(_JOIN_TIMEOUT_S)
        with contextlib.suppress(ValueError):
            gc.callbacks.remove(run.gc_callback)
        self._finish_recordings(run)
        self._delete_recordings(run)
        with self._lock:
            self._run = None

    def _publish(self, what: str, test_id: str, verdict: str | None) -> None:
        self._registry.events.publish(
            kind="selftest",
            message="Self-test started." if what == "started" else "Self-test finished.",
            data={"what": what, "test_id": test_id, "verdict": verdict},
        )

    def _load_latest(self) -> SelfTestResult | None:
        files = sorted(self._dir.glob("selftest-*.json")) if self._dir.is_dir() else []
        for path in reversed(files):
            try:
                document = json.loads(path.read_text(encoding="utf-8"))
                return SelfTestResult(
                    test_id=document["test_id"],
                    started_utc=document["started_utc"],
                    duration_s=float(document["duration_s"]),
                    verdict=document["verdict"],
                    checks=tuple(SelfTestCheck(**item) for item in document["checks"]),
                    conditions=tuple(SelfTestCondition(**item) for item in document["conditions"]),
                    path=document["path"],
                    process_priority=str(document.get("process_priority", "unknown")),
                )
            except OSError, ValueError, KeyError, TypeError:
                continue
        return None
