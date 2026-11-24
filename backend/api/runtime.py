"""The server's runtime: registry, token, UI build, descriptors and the shutdown sequence.

``ServerRuntime`` is built once per server process. It holds everything the web layer needs that
is not about HTTP itself, and it owns the shutdown thread of ``session.md`` 10.1, which exists
from ``start()`` and does not depend on the event loop.
"""

import gc
import json
import logging
import secrets
import threading
import time
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from types import MappingProxyType
from typing import Any, Final, Literal

from backend.api import models
from backend.api.routes_views import StateBuilder, robot_descriptor
from backend.api.schema import schema_sha256
from backend.core.capabilities import Capability, with_points_file_unavailable
from backend.core.config import Config, config_to_json
from backend.core.diagnostics import DiagnosticsContext
from backend.core.drivers import Command
from backend.core.platform_support import KeepAwake
from backend.core.procstat import ProcessSampler
from backend.core.registry import DeviceRegistry, is_loopback
from backend.core.selftest import SelfTest
from backend.core.sim_process import SimProcess
from backend.core.state_machine import CommandKind
from backend.session.origin import new_token
from backend.session.phase_lock import grant_for, load_phase_lock, passed_level
from backend.tools.ui_build import (
    UiBuild,
    UiBuildError,
    read_current_build,
    validate_build,
)

__all__ = ["RuntimeOptions", "ServerRuntime", "UiState"]

_log = logging.getLogger("cr3.api.runtime")

UiState = Literal["ok", "missing", "mismatch"]

SHUTDOWN_BUDGET_S: Final = 4.0
EXIT_WAIT_S: Final = 4.5  # the longest the process waits for the sequence (session.md 10.2)
HALT_BUDGET_S: Final = 1.5  # step 2 of session.md 10.1
DRAG_STOP_BUDGET_S: Final = 0.5  # step 3 of session.md 10.1 (gripper.md 2)
DISABLE_BUDGET_S: Final = 1.5  # step 4 of session.md 10.1
# Step 4 of a robot whose drag mode did not end in step 3 lasts until this long after the
# shutdown was requested (session.md 10.1; M6 section 9.4), so that the Stop sequence's own
# DisableRobot() (3.0 s after the request with the provisional times) is carried out.
DRAG_FAILED_DISABLE_UNTIL_S: Final = 3.5
RELEASE_BUDGET_S: Final = 0.3  # step 5 of session.md 10.1
_DISABLE_POLL_S: Final = 0.02
_STEP_JOIN_SLACK_S: Final = 0.02  # a step's worker returns at its own deadline, a little after
_RETRY_DISABLE_CODES: Final = frozenset({"busy", "stop_in_progress"})
# Ruling 101 (N7): after a halt that overran, also while the state refuses the disable.
_RETRY_AFTER_HALT_FAILED_CODES: Final = _RETRY_DISABLE_CODES | {"state_refused"}
THREADS_BUDGET_S: Final = 0.5  # step 6 of session.md 10.1
_AWAKE_PERIOD_S: Final = 0.2
_INTERRUPT_REASONS: Final = frozenset({"ctrl_c", "ctrl_break"})


@dataclass(frozen=True)
class RuntimeOptions:
    """What the process that builds the runtime decided (``tools.md`` 4.2)."""

    config: Config
    config_path: Path
    data_dir: Path
    port: int
    simulated: frozenset[str]  # robot ids whose fake robot the caller started
    sim_processes: Mapping[str, SimProcess]  # empty unless --sim
    ui_dir: Path | None  # None: the build named by data/ui/current.json


class ServerRuntime:
    """Everything one server process holds apart from the HTTP machinery."""

    def __init__(self, options: RuntimeOptions) -> None:
        """Read the phase lock, build the registry, draw the token and the instance id."""
        self.options = options
        self.server_start_ns = time.perf_counter_ns()
        self.started_utc = datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")
        self.token: str = new_token()
        self.instance_id: str = secrets.token_hex(16)
        config = options.config
        self.config = config
        self.stopping = False
        self._reason: str | None = None
        self._requested_at_s: float | None = None  # perf_counter() of the first request
        self._lock = threading.RLock()  # a signal handler may interrupt a holder
        self._requested = threading.Event()
        self._done = threading.Event()
        self._aux_stop = threading.Event()
        self._threads: list[threading.Thread] = []
        self._stop_listeners: list[Callable[[], None]] = []
        self._hooks: list[Callable[[], None]] = []
        self._announced = False

        phase_lock = load_phase_lock(options.data_dir)
        self.simulated_ids: frozenset[str] = frozenset(
            robot.id
            for robot in config.robots
            if robot.id in options.simulated and is_loopback(robot.address.host)
        )
        passed = {robot.id: passed_level(phase_lock, robot) for robot in config.robots}
        self._passed: Mapping[str, int | None] = MappingProxyType(passed)
        grants: dict[str, frozenset[Capability]] = {
            robot.id: grant_for(passed[robot.id], simulated=False) for robot in config.robots
        }
        self.registry = DeviceRegistry(
            config,
            grants=grants,
            simulated=options.simulated,
            data_dir=options.data_dir,
            instance_id=self.instance_id,
        )
        if not phase_lock.readable:
            self.registry.events.publish(
                kind="notice",
                level="error",
                message=(
                    "The phase-lock file could not be read, so every robot is locked. "
                    "Run the phase command to see why."
                ),
                data={"code": "phase_lock_unreadable"},
            )

        self.ui_state: UiState = "missing"
        self.ui_build: UiBuild | None = None
        self.ui_build_info: dict[str, Any] | None = None
        self.index_html: str | None = None
        self.ui_files: frozenset[str] = frozenset()
        self._read_ui()
        # The id the UI must send; empty when no build is served.
        self.ui_build_id: str = (
            self.ui_build.build_id if self.ui_build is not None and self.ui_state == "ok" else ""
        )
        self.schema_sha256: str = schema_sha256()

        self.state_builder = StateBuilder(config, start_ns=self.server_start_ns)
        descriptors: dict[str, models.RobotDescriptor] = {}
        for robot in config.robots:
            descriptors[robot.id] = robot_descriptor(
                robot,
                config,
                self.registry.unit(robot.id).capability_statuses(),
                simulated=robot.id in self.simulated_ids,
                passed=passed[robot.id],
            )
        self.descriptors: Mapping[str, models.RobotDescriptor] = MappingProxyType(descriptors)
        self.config_json: dict[str, Any] = config_to_json(config)
        self.config_path_text = str(options.config_path.resolve())
        # True once a saved change is waiting for the next start (`ConfigView.restart_pending`).
        self.restart_pending = False
        self.selftest = SelfTest(self.registry, data_dir=options.data_dir)
        self.keep_awake = KeepAwake()
        self.procstat = ProcessSampler(start_ns=self.server_start_ns)

    def mark_points_file_unavailable(self, robot_ids: frozenset[str], message: str) -> None:
        """The descriptors of ``robot_ids`` show ``points`` and ``goto`` unavailable with reason
        ``points_file_unavailable`` and ``message`` (BOARD.md ruling 129(e)). Called once, while
        the application is built, before anything is served."""
        descriptors = dict(self.descriptors)
        for robot in self.config.robots:
            if robot.id not in robot_ids:
                continue
            descriptors[robot.id] = robot_descriptor(
                robot,
                self.config,
                with_points_file_unavailable(
                    self.registry.unit(robot.id).capability_statuses(), message
                ),
                simulated=robot.id in self.simulated_ids,
                passed=self._passed[robot.id],
            )
        self.descriptors = MappingProxyType(descriptors)

    # ------------------------------------------------------------------ properties

    @property
    def sim(self) -> bool:
        """True when at least one robot is simulated."""
        return bool(self.simulated_ids)

    @property
    def sim_route(self) -> bool:
        """True when the simulator route is registered (the server started the fake robots)."""
        return bool(self.options.sim_processes)

    @property
    def exit_code(self) -> int:
        """0, or 130 when the shutdown was asked for by Ctrl+C (``session.md`` 10.2)."""
        return 130 if self._reason in _INTERRUPT_REASONS else 0

    @property
    def exit_reason(self) -> str | None:
        """Why the shutdown was requested, or None."""
        return self._reason

    # ------------------------------------------------------------------ UI build

    def _read_ui(self) -> None:
        options = self.options
        build: UiBuild | None = None
        if options.ui_dir is not None:
            try:
                build = validate_build(options.ui_dir)
            except UiBuildError as exc:
                _log.warning("The user interface build cannot be served: %s", exc.problem)
        else:
            build = read_current_build(options.data_dir)
            if build is None:
                _log.warning("There is no valid user interface build to serve.")
        if build is None:
            return
        self.ui_build = build
        if build.api_schema_sha256 != schema_sha256():
            self.ui_state = "mismatch"
            _log.warning("The user interface was built for a different API schema.")
            return
        try:
            self.index_html = (build.folder / "index.html").read_text(encoding="utf-8")
            info = json.loads((build.folder / "build-info.json").read_text(encoding="utf-8"))
        except (OSError, ValueError) as exc:
            _log.warning("The user interface build cannot be read: %s", exc)
            self.index_html = None
            return
        self.ui_build_info = info if isinstance(info, dict) else None
        self.ui_files = frozenset(
            path.relative_to(build.folder).as_posix()
            for path in build.folder.rglob("*")
            if path.is_file()
        )
        self.ui_state = "ok"

    # ------------------------------------------------------------------ diagnostics

    def diagnostics_context(self) -> DiagnosticsContext:
        """What the diagnostics export needs from the web layer (``core.md`` 12)."""

        def state_json(snapshot: Any) -> Mapping[str, Any]:
            state = self.state_builder.state(snapshot, time.perf_counter_ns())
            return state.model_dump(mode="json")

        return DiagnosticsContext(
            config=self.config_json,
            ui_build=self.ui_build_info,
            instance_id=self.instance_id,
            sim=self.sim,
            descriptors={
                robot_id: descriptor.model_dump(mode="json")
                for robot_id, descriptor in self.descriptors.items()
            },
            server_start_ns=self.server_start_ns,
            robot_state_json=state_json,
            process_json=self.procstat.document,
        )

    # ------------------------------------------------------------------ life cycle

    def add_stop_listener(self, listener: Callable[[], None]) -> None:
        """Call ``listener()`` from the shutdown thread at step 1 (``session.md`` 10.1)."""
        self._stop_listeners.append(listener)

    def add_shutdown_hook(self, hook: Callable[[], None]) -> None:
        """Call ``hook()`` at the end of step 6, after the robots and fake robots are stopped."""
        self._hooks.append(hook)

    def start(self) -> None:
        """Start the robot units, the shutdown thread and the keep-awake supervisor."""
        self.registry.start()
        for name, target in (
            ("cr3-shutdown", self._shutdown_main),
            ("cr3-awake", self._awake_main),
            # Ends on `_aux_stop`, which step 6 sets first; a daemon thread nobody joins.
            ("cr3-procstat", lambda: self.procstat.run(self._aux_stop)),
        ):
            thread = threading.Thread(target=target, name=name, daemon=True)
            thread.start()
            self._threads.append(thread)

    def announce_started(self) -> None:
        """Once the server listens: ``gc.freeze()`` and the ``server`` event ``started``."""
        if self._announced:
            return
        self._announced = True
        gc.freeze()
        self.registry.events.publish(
            kind="server",
            message="The dashboard server started.",
            data={"what": "started"},
        )

    def request_shutdown(self, reason: str) -> None:
        """Ask for the shutdown sequence. Idempotent: a second request is ignored."""
        with self._lock:
            if self._reason is not None:
                return
            self._reason = reason
            self._requested_at_s = time.perf_counter()
            self.stopping = True
        self._requested.set()

    def wait_shutdown(self, timeout_s: float) -> bool:
        """Wait until the sequence has finished; True if it has."""
        return self._done.wait(timeout_s)

    def exit_wait_s(self) -> float:
        """Seconds left until ``EXIT_WAIT_S`` after the first shutdown request.

        The full ``EXIT_WAIT_S`` before any request. The process waits no longer than this for
        the sequence, however long the web server took to stop.
        """
        requested_at_s = self._requested_at_s
        if requested_at_s is None:
            return EXIT_WAIT_S
        return max(requested_at_s + EXIT_WAIT_S - time.perf_counter(), 0.0)

    # ------------------------------------------------------------------ threads

    def _awake_main(self) -> None:
        """Hold the PC awake while it is wanted (``session.md`` 10.3).

        Paced with ``time.sleep`` to absolute ``perf_counter`` deadlines, not with a timed wait,
        which rounds to about 15 ms on Windows.
        """
        next_s = time.perf_counter()
        while not self._aux_stop.is_set():
            try:
                self.keep_awake.set(self._awake_wanted())
            except Exception:  # noqa: BLE001 - a failing probe must not end the supervisor
                _log.exception("keep-awake supervisor failed")
            next_s += _AWAKE_PERIOD_S
            now_s = time.perf_counter()
            if next_s <= now_s:
                next_s = now_s + _AWAKE_PERIOD_S
            time.sleep(next_s - now_s)

    def _awake_wanted(self) -> bool:
        """A robot is enabled by this session, a recording is active, or a self-test runs."""
        if self.registry.any_session_enabled():
            return True
        if self.selftest.status().running:
            return True
        return any(
            self.registry.snapshot(robot_id).recording is not None
            for robot_id in self.registry.robot_ids
        )

    def _shutdown_main(self) -> None:
        self._requested.wait()
        begin = time.perf_counter()
        requested_at_s = self._requested_at_s
        deadline = (begin if requested_at_s is None else requested_at_s) + SHUTDOWN_BUDGET_S
        _log.info("shutdown requested (%s)", self._reason, extra={"reason": self._reason})
        try:
            self._shutdown_sequence(deadline)
        except Exception:  # noqa: BLE001 - the sequence must finish whatever fails
            _log.exception("shutdown sequence failed")
        finally:
            _log.info("shutdown finished in %.2f s", time.perf_counter() - begin)
            self._done.set()

    def _shutdown_sequence(self, deadline: float) -> None:
        # 1. Refuse new commands. First, before step 2, in every unit (ruling 129(a)): from the
        # return of this call no command but `stop` and the sequence's own (origins `shutdown`
        # and `server`) is admitted, whatever passed the web layer's check of `stopping`.
        self.registry.refuse_commands_for_shutdown()
        # Nor does a self-test start from now on (each unit's recorder was told just above; a
        # diagnostics export looks at `stopping`): ruling 187(b).
        try:
            self.selftest.refuse_starts()
        except Exception:  # noqa: BLE001 - the sequence goes on whatever fails
            _log.exception("the self-test could not be told to refuse starts")
        # Then say so; every WebSocket gets `bye` and 1001, then the web server is asked to stop
        # (the listener `__main__` registers; ruling 187(f)).
        self.registry.events.publish(
            kind="server", message="The dashboard server is stopping.", data={"what": "stopping"}
        )
        for listener in self._stop_listeners:
            try:
                listener()
            except Exception:  # noqa: BLE001 - one listener must not block the others
                _log.exception("a shutdown listener failed")
        # 2. Halt any motion (M5) and 3. leave drag mode this server started (M6), together: a
        # robot is streaming or in drag mode, never both (M6 section 9.4).
        halt_failed, leaving, drag_failed = self._halt_and_leave_drag(deadline)
        # 4. Disable every arm whose state allows auto_disable. It begins by looking again at who
        # is in drag mode of ours (ruling 129(a)): such a robot first gets step 3 and its
        # treatment. A robot whose drag mode did not end gets until DRAG_FAILED_DISABLE_UNTIL_S
        # after the request; the others are not delayed by it, and neither is their step 5
        # (ruling 129(k)).
        requested_s = deadline - SHUTDOWN_BUDGET_S
        step_deadline = min(time.perf_counter() + DISABLE_BUDGET_S, deadline)
        drag_deadline = min(max(requested_s + DRAG_FAILED_DISABLE_UNTIL_S, step_deadline), deadline)
        late_drag: dict[str, tuple[int, bool]] = {}
        self._disable_all(
            step_deadline,
            halt_failed=halt_failed,
            drag_failed=drag_failed,
            drag_failed_deadline=drag_deadline,
            left_in_step_3=frozenset(leaving),
            late_drag=late_drag,
            release_deadline=deadline,
        )
        all_leaving = {**leaving, **{rid: sent_ns for rid, (sent_ns, _) in late_drag.items()}}
        all_failed = drag_failed | {rid for rid, (_, failed) in late_drag.items() if failed}
        # 5. (Inside _disable_all above.) Release the Modbus master of every robot, in parallel
        # (M6), each once its own step 4 is over. No register write.
        reported = self._report_drag_left_on(all_failed, all_leaving)
        # An arm left enabled or in drag mode at exit is logged at ERROR (ruling 129(a)).
        self._report_left_on(reported)
        # 6. Stop recordings and the robot threads, the fake robots, then flush and release.
        self._stop_threads(deadline)
        self.keep_awake.close()
        for hook in self._hooks:
            try:
                hook()
            except Exception:  # noqa: BLE001 - every hook must get its turn
                _log.exception("a shutdown hook failed")

    def _stop_threads(self, deadline: float) -> None:
        """Step 6, its threads part: stop the recordings and the robot threads, closing their
        sockets, and the simulator children, all within one deadline, ``THREADS_BUDGET_S``
        from now and never later than the sequence's ``deadline`` (ruling 117(f)).

        Nothing is sent to a robot here. A robot thread still waiting for a reply at its unit's
        share of the deadline (the reply of a command an earlier step gave up on) is abandoned,
        and its unit logs it; anything else still running at the deadline is abandoned and
        logged here (``session.md`` 10.1). Every thread involved is a daemon thread, so none
        keeps the process alive.
        """
        step_deadline = min(time.perf_counter() + THREADS_BUDGET_S, deadline)
        self._aux_stop.set()
        sims = [
            threading.Thread(target=sim.stop, name=f"cr3-simstop-{robot_id}", daemon=True)
            for robot_id, sim in self.options.sim_processes.items()
        ]
        for thread in sims:
            thread.start()
        late = [
            f"robot {robot_id}"
            for robot_id in self.registry.stop(
                timeout_s=max(step_deadline - time.perf_counter(), 0.0)
            )
        ]
        for thread in sims:
            thread.join(max(step_deadline - time.perf_counter(), 0.0))
        late.extend(thread.name for thread in sims if thread.is_alive())
        if late:
            _log.warning("shutdown step 6 overran its budget; abandoned: %s", ", ".join(late))

    # ------------------------------------------------------------------ shutdown steps 2 to 5

    def _halt_and_leave_drag(
        self, deadline: float
    ) -> tuple[frozenset[str], Mapping[str, int], frozenset[str]]:
        """Steps 2 (M5) and 3 (M6), started together (M6 decision 18).

        Step 2: ``halt`` for every robot (a planned stop of any motion, no latch), then a wait
        of up to ``HALT_BUDGET_S`` for every motion to be over. Every robot whose motion has not
        ended by then gets Stop latched as a fault with cause ``halt_failed`` (rulings 101 N7
        and 105: the stream is aborted and ``ResetRobot()`` sent at once, ruling 74).

        Step 3: ``drag_stop`` with origin ``shutdown`` for every robot whose snapshot shows
        ``drag_ours`` (``StopDrag()``), then a wait of up to ``DRAG_STOP_BUDGET_S`` for feedback
        received after it that shows ``drag_status == 0`` with drag mode no longer ours. A
        refused ``drag_stop`` is not tried again: the wait decides. Every robot whose drag mode
        has not ended then gets ``stop`` with cause ``drag_stop_failed``, origin ``server``
        (``gripper.md`` 11.4).

        Each wait also ends at ``deadline``; a step that overruns is logged and the sequence
        goes on. Returns the ids whose halt failed, the robots step 3 was carried out for (id
        to ``perf_counter_ns()`` just before their ``drag_stop``) and the ids whose drag mode
        did not end.
        """
        begin_s = time.perf_counter()
        halt_deadline = min(begin_s + HALT_BUDGET_S, deadline)
        drag_deadline = min(begin_s + DRAG_STOP_BUDGET_S, deadline)
        for robot_id in self.registry.robot_ids:
            self._submit_quietly(robot_id, CommandKind.HALT, {}, "shutdown", "halt on exit")
        leaving = self._leave_drag_all()
        halt_failed: frozenset[str] | None = None
        drag_failed: frozenset[str] | None = frozenset() if not leaving else None
        next_s = begin_s
        while True:
            now_s = time.perf_counter()
            if halt_failed is None:
                moving = [
                    robot_id for robot_id in self.registry.robot_ids if self._moving(robot_id)
                ]
                if not moving:
                    halt_failed = frozenset()
                elif now_s >= halt_deadline:
                    _log.warning("shutdown step 2 overran its budget: %s", ", ".join(moving))
                    for robot_id in moving:
                        self._latch_server_stop(robot_id, "halt_failed")
                    halt_failed = frozenset(moving)
            if drag_failed is None:
                still = [
                    robot_id
                    for robot_id, sent_ns in leaving.items()
                    if not self._drag_ended(robot_id, sent_ns)
                ]
                if not still:
                    drag_failed = frozenset()
                elif now_s >= drag_deadline:
                    _log.warning(
                        "shutdown step 3 overran its budget; drag mode still on: %s",
                        ", ".join(still),
                    )
                    for robot_id in still:
                        self._latch_server_stop(robot_id, "drag_stop_failed")
                    drag_failed = frozenset(still)
            if halt_failed is not None and drag_failed is not None:
                return halt_failed, leaving, drag_failed
            next_s += _DISABLE_POLL_S
            now_s = time.perf_counter()
            if next_s > now_s:
                time.sleep(next_s - now_s)

    def _submit_quietly(
        self,
        robot_id: str,
        kind: CommandKind,
        params: Mapping[str, Any],
        origin: Literal["shutdown", "server"],
        what: str,
    ) -> bool:
        """Submit one command the shutdown built; True if accepted. Never raises: one robot
        must not keep the others from the sequence."""
        extra = {"robot_id": robot_id}
        try:
            result = self.registry.unit(robot_id).submit(
                Command(
                    robot_id=robot_id,
                    kind=kind,
                    params=MappingProxyType(dict(params)),
                    origin=origin,
                    client_id=None,
                )
            )
        except Exception:  # noqa: BLE001 - logged; the sequence goes on
            _log.exception("robot %s: %s failed", robot_id, what, extra=extra)
            return False
        if not result.accepted:
            _log.info("robot %s: %s refused (%s)", robot_id, what, result.code, extra=extra)
        return result.accepted

    def _moving(self, robot_id: str) -> bool:
        """The robot's snapshot shows a motion. False if it cannot be read (logged)."""
        try:
            return self.registry.snapshot(robot_id).control.motion is not None
        except Exception:  # noqa: BLE001 - one robot must not keep the others from the step
            _log.exception("robot %s: snapshot on exit failed", robot_id)
            return False

    def _drag_ended(self, robot_id: str, sent_ns: int, *, ours_too: bool = True) -> bool:
        """Feedback received at or after ``sent_ns`` shows ``drag_status == 0`` and, with
        ``ours_too``, drag mode is no longer ours (as when the ``drag_stop`` succeeded:
        ``drag_ours`` is already true while a ``drag_start`` is pending, before ``StartDrag()``
        took effect). False if it cannot be read (logged)."""
        try:
            snapshot = self.registry.snapshot(robot_id)
        except Exception:  # noqa: BLE001 - one robot must not keep the others from the step
            _log.exception("robot %s: snapshot on exit failed", robot_id)
            return False
        if ours_too and snapshot.control.drag_ours:
            return False
        view = snapshot.feedback
        return view is not None and view.t_rx_ns >= sent_ns and view.packet.drag_status == 0

    def _latch_server_stop(self, robot_id: str, cause: str) -> None:
        """Stop for ``robot_id`` with ``cause``, built by the server (origin ``server``, ruling
        114(b)): ``halt_failed`` latches a fault (ruling 101 N7), ``drag_stop_failed`` latches at
        the planned-stop rung (``gripper.md`` 11.4). Never raises."""
        self._submit_quietly(
            robot_id,
            CommandKind.STOP,
            {"reason": "shutdown", "cause": cause},
            "server",  # ruling 114(b): only the server's own stop has a cause
            f"Stop ({cause}) on exit",
        )

    def _leave_drag_all(self) -> dict[str, int]:
        """Submit step 3's ``drag_stop`` (origin ``shutdown``, reason ``shutdown``) for every
        robot whose snapshot shows ``drag_ours``: drag mode this server started. Nothing for
        any other robot, in drag mode or not. Returns those robots, each with
        ``perf_counter_ns()`` taken just before its command."""
        leaving: dict[str, int] = {}
        for robot_id in self.registry.robot_ids:
            try:
                ours = self.registry.snapshot(robot_id).control.drag_ours
            except Exception:  # noqa: BLE001 - one robot must not keep the others from the step
                _log.exception("robot %s: snapshot on exit failed", robot_id)
                continue
            if not ours:
                continue
            leaving[robot_id] = time.perf_counter_ns()
            if self._submit_quietly(
                robot_id,
                CommandKind.DRAG_STOP,
                {"reason": "shutdown"},
                "shutdown",
                "leaving drag mode on exit",
            ):
                _log.info("robot %s: leaving drag mode on exit", robot_id)
        return leaving

    def _report_drag_left_on(
        self, drag_failed: frozenset[str], leaving: Mapping[str, int]
    ) -> frozenset[str]:
        """After step 4: a robot whose drag mode did not end in step 3 and still shows no
        ``drag_status == 0`` may be left in drag mode; the log says so at ``ERROR``
        (``session.md`` 10.1). Returns those robots."""
        reported: set[str] = set()
        for robot_id in sorted(drag_failed):
            if self._drag_ended(robot_id, leaving[robot_id], ours_too=False):
                _log.info("robot %s: drag mode ended on exit", robot_id)
            else:
                reported.add(robot_id)
                _log.error(
                    "robot %s: drag mode was not seen to end before the exit; the arm may be "
                    "left in drag mode",
                    robot_id,
                    extra={"robot_id": robot_id},
                )
        return frozenset(reported)

    def _report_left_on(self, drag_reported: frozenset[str]) -> None:
        """Before step 6 (ruling 129(a)): every robot whose newest feedback shows the arm
        enabled, or in drag mode, is logged at ``ERROR``, whoever enabled it and whatever kept
        the sequence from ending it. Drag mode already reported for ``drag_reported`` is not
        reported twice. A robot that has never sent feedback is not reported: nothing is known
        of it."""
        for robot_id in self.registry.robot_ids:
            try:
                view = self.registry.snapshot(robot_id).feedback
            except Exception:  # noqa: BLE001 - one robot must not keep the others from the check
                _log.exception("robot %s: snapshot on exit failed", robot_id)
                continue
            if view is None:
                continue
            left: list[str] = []
            if view.packet.enable_status != 0:
                left.append("enabled")
            if view.packet.drag_status != 0 and robot_id not in drag_reported:
                left.append("in drag mode")
            if left:
                _log.error(
                    "robot %s: the arm is left %s at exit (newest feedback)",
                    robot_id,
                    " and ".join(left),
                    extra={"robot_id": robot_id},
                )

    def _release_modbus_all(self, deadline: float, robot_ids: tuple[str, ...]) -> None:
        """Step 5 (M6): per robot of ``robot_ids``, in parallel, ``release_end_effector``: one
        ``ModbusClose`` of the master held, nothing when none is held (Connect gripper never
        pressed in this run, or no end effector). No register is written. Each has
        ``RELEASE_BUDGET_S``, and less when the sequence's ``deadline`` is nearer; abandoned and
        logged when it overruns."""
        if not robot_ids:
            return
        remaining_s = deadline - time.perf_counter()
        if remaining_s <= 0.0:
            _log.warning(
                "shutdown step 5 skipped: the shutdown budget is used up (%s)", ", ".join(robot_ids)
            )
            return
        timeout_s = min(RELEASE_BUDGET_S, remaining_s)
        step_deadline = min(time.perf_counter() + timeout_s + _STEP_JOIN_SLACK_S, deadline)
        workers = [
            threading.Thread(
                target=self._release_one,
                args=(robot_id, timeout_s),
                name=f"cr3-exit-release-{robot_id}",
                daemon=True,
            )
            for robot_id in robot_ids
        ]
        for thread in workers:
            thread.start()
        for thread in workers:
            thread.join(max(step_deadline - time.perf_counter(), 0.0))
        late = [thread.name for thread in workers if thread.is_alive()]
        if late:
            _log.warning("shutdown step 5 overran its budget: %s", ", ".join(late))

    def _release_one(self, robot_id: str, timeout_s: float) -> None:
        extra = {"robot_id": robot_id}
        try:
            released = self.registry.unit(robot_id).release_end_effector(timeout_s)
        except Exception:  # noqa: BLE001 - one robot must not keep the others from the step
            _log.exception("robot %s: releasing the Modbus master on exit failed", robot_id)
            return
        if not released:
            _log.warning(
                "robot %s: the gripper's Modbus master was not released on exit; it stays "
                "allocated in the controller",
                robot_id,
                extra=extra,
            )

    def _disable_all(
        self,
        step_deadline: float,
        *,
        halt_failed: frozenset[str] = frozenset(),
        drag_failed: frozenset[str] = frozenset(),
        drag_failed_deadline: float | None = None,
        left_in_step_3: frozenset[str] = frozenset(),
        late_drag: dict[str, tuple[int, bool]] | None = None,
        release_deadline: float | None = None,
    ) -> None:
        """Step 4: per robot, in parallel, ``auto_disable`` with origin ``shutdown``.

        Every command goes through the core's admission (``core.md`` 7.3), so an arm in drag
        mode, streaming, paused, in error, under external control, or a robot without ``power``
        is sent nothing. ``halt_failed``: the robots whose halt overran step 2 (ruling 101 N7);
        ``drag_failed``: the robots whose drag mode did not end in step 3 (M6 decision 18). For
        both a refusal of the state is tried again too. Abandoned at ``step_deadline``, and a
        robot of ``drag_failed`` at ``drag_failed_deadline`` instead.

        The step begins by looking again (ruling 129(a)): a robot not in ``left_in_step_3``
        whose snapshot shows ``drag_ours`` now first gets step 3 and its treatment in its own
        worker (``_leave_drag_late``) and is then treated as a robot of ``drag_failed`` when its
        drag mode did not end; ``late_drag`` receives, per such robot, ``perf_counter_ns()``
        just before its ``drag_stop`` and whether its drag mode did not end.

        With ``release_deadline``, step 5 (``_release_modbus_all``) follows here, per robot once
        its own step 4 is over: the robots on the usual deadline (and any other already done)
        when those are joined, a robot still in its lengthened step 4 when that ends (ruling
        129(k)).
        """
        late_deadline = step_deadline if drag_failed_deadline is None else drag_failed_deadline
        results: dict[str, tuple[int, bool]] = {} if late_drag is None else late_drag
        results_lock = threading.Lock()
        workers: list[tuple[str, threading.Thread, float]] = []
        for robot_id in self.registry.robot_ids:
            again = robot_id not in left_in_step_3 and self._drag_ours_now(robot_id)
            lengthened = robot_id in drag_failed or again
            until = late_deadline if lengthened else step_deadline
            retry_state = robot_id in halt_failed or robot_id in drag_failed
            late = (late_deadline, results, results_lock) if again else None
            thread = threading.Thread(
                target=self._disable_one,
                args=(robot_id, until if robot_id in drag_failed else step_deadline, retry_state),
                kwargs={"late_drag": late},
                name=f"cr3-exit-disable-{robot_id}",
                daemon=True,
            )
            workers.append((robot_id, thread, until))
        for _robot_id, thread, _until in workers:
            thread.start()
        for _robot_id, thread, until in workers:
            if until <= step_deadline:
                thread.join(max(until - time.perf_counter(), 0.0))
        first = tuple(
            robot_id
            for robot_id, thread, until in workers
            if until <= step_deadline or not thread.is_alive()
        )
        if release_deadline is not None:
            self._release_modbus_all(release_deadline, first)
        for _robot_id, thread, until in workers:
            thread.join(max(until - time.perf_counter(), 0.0))
        late_names = [thread.name for _robot_id, thread, _until in workers if thread.is_alive()]
        if late_names:
            _log.warning("shutdown step 4 overran its budget: %s", ", ".join(late_names))
        if release_deadline is not None:
            rest = tuple(robot_id for robot_id, _t, _u in workers if robot_id not in first)
            self._release_modbus_all(release_deadline, rest)

    def _drag_ours_now(self, robot_id: str) -> bool:
        """The robot's snapshot shows ``drag_ours``. False if it cannot be read (logged)."""
        try:
            return self.registry.snapshot(robot_id).control.drag_ours
        except Exception:  # noqa: BLE001 - one robot must not keep the others from the step
            _log.exception("robot %s: snapshot on exit failed", robot_id)
            return False

    def _leave_drag_late(
        self,
        robot_id: str,
        late_deadline: float,
        results: dict[str, tuple[int, bool]],
        results_lock: threading.Lock,
    ) -> bool:
        """Step 3 for a robot found in drag mode of ours when step 4 began (ruling 129(a)):
        ``drag_stop`` with origin ``shutdown``, a wait of up to ``DRAG_STOP_BUDGET_S`` for its
        end, and, when it did not end, ``stop`` with cause ``drag_stop_failed``, origin
        ``server``. Returns True when it did not end."""
        sent_ns = time.perf_counter_ns()
        _log.warning(
            "robot %s: drag mode of ours found when step 4 began; leaving it now",
            robot_id,
            extra={"robot_id": robot_id},
        )
        self._submit_quietly(
            robot_id,
            CommandKind.DRAG_STOP,
            {"reason": "shutdown"},
            "shutdown",
            "leaving drag mode on exit",
        )
        wait_until = min(time.perf_counter() + DRAG_STOP_BUDGET_S, late_deadline)
        next_s = time.perf_counter()
        failed = True
        while True:
            if self._drag_ended(robot_id, sent_ns):
                failed = False
                break
            next_s += _DISABLE_POLL_S
            if next_s >= wait_until:
                break
            now_s = time.perf_counter()
            if next_s > now_s:
                time.sleep(next_s - now_s)
        if failed:
            _log.warning(
                "shutdown step 3 (late) overran its budget; drag mode still on: %s", robot_id
            )
            self._latch_server_stop(robot_id, "drag_stop_failed")
        with results_lock:
            results[robot_id] = (sent_ns, failed)
        return failed

    def _disable_one(
        self,
        robot_id: str,
        step_deadline: float,
        retry_state: bool = False,
        *,
        late_drag: tuple[float, dict[str, tuple[int, bool]], threading.Lock] | None = None,
    ) -> None:
        """Submit ``auto_disable`` and wait for ``enable_status == 0``, until ``step_deadline``.

        A refusal of ``busy`` (another operation pending) or ``stop_in_progress`` (the Stop
        sequence not yet at rest) is tried again every 20 ms, as the idle timer does, so the arm
        is disabled as soon as its state allows. ``retry_state`` (the robot's halt overran step 2
        and Stop was latched as a fault, ruling 101 N7, or its drag mode did not end in step 3
        and Stop was latched with ``drag_stop_failed``, M6 decision 18): a refusal of the state
        (``state_refused``, for example while the aborted stream is still ending) is tried again
        as well. Any other refusal ends the step for this robot.

        ``late_drag`` (the lengthened deadline, the results and their lock): the robot was found
        in drag mode of ours when step 4 began; ``_leave_drag_late`` runs first, and a drag mode
        that did not end makes this robot one of ``drag_failed``: ``retry_state`` and the
        lengthened deadline (ruling 129(a)).
        """
        extra = {"robot_id": robot_id}
        if late_drag is not None:
            late_deadline, results, results_lock = late_drag
            try:
                if self._leave_drag_late(robot_id, late_deadline, results, results_lock):
                    retry_state = True
                    step_deadline = late_deadline
            except Exception:  # noqa: BLE001 - logged; the disable is still tried
                _log.exception("robot %s: leaving drag mode on exit failed", robot_id, extra=extra)
        retry_codes = _RETRY_AFTER_HALT_FAILED_CODES if retry_state else _RETRY_DISABLE_CODES
        try:
            unit = self.registry.unit(robot_id)
            command = Command(
                robot_id=robot_id,
                kind=CommandKind.AUTO_DISABLE,
                params=MappingProxyType({}),
                origin="shutdown",
                client_id=None,
            )
            submitted_ns: int | None = None
            refused: str | None = None
            next_s = time.perf_counter()
            while True:
                if submitted_ns is None:
                    result = unit.submit(command)
                    if result.accepted:
                        submitted_ns = time.perf_counter_ns()
                        _log.info("robot %s: disabling on exit", robot_id, extra=extra)
                    elif result.code in retry_codes:
                        refused = result.code
                    else:
                        _log.info(
                            "robot %s: not disabled on exit (state %s, %s)",
                            robot_id,
                            result.state.value,
                            result.code,
                            extra=extra,
                        )
                        return
                if submitted_ns is not None:
                    view = unit.snapshot().feedback
                    if (
                        view is not None
                        and view.t_rx_ns >= submitted_ns
                        and view.packet.enable_status == 0
                    ):
                        _log.info("robot %s: disabled on exit", robot_id, extra=extra)
                        return
                next_s += _DISABLE_POLL_S
                if next_s >= step_deadline:
                    break
                now_s = time.perf_counter()
                if next_s > now_s:
                    time.sleep(next_s - now_s)
            view = unit.snapshot().feedback
            if submitted_ns is None and view is not None and view.packet.enable_status == 0:
                # For example disabled by the Stop sequence of a drag mode that did not end.
                _log.info(
                    "robot %s: the arm reads disabled on exit; auto_disable was refused (%s)",
                    robot_id,
                    refused,
                    extra=extra,
                )
            elif submitted_ns is None:
                _log.warning(
                    "robot %s: not disabled on exit; still refused (%s) at the end of the step",
                    robot_id,
                    refused,
                    extra=extra,
                )
            else:
                _log.warning(
                    "robot %s: DisableRobot queued on exit, but enable_status 0 was not seen",
                    robot_id,
                    extra=extra,
                )
        except Exception:  # noqa: BLE001 - one robot must not keep the others from the sequence
            _log.exception("robot %s: disable on exit failed", robot_id, extra=extra)
