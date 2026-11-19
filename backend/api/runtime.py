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
from backend.core.capabilities import Capability
from backend.core.config import Config, config_to_json
from backend.core.diagnostics import DiagnosticsContext
from backend.core.drivers import Command
from backend.core.platform_support import KeepAwake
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
DISABLE_BUDGET_S: Final = 1.5  # step 4 of session.md 10.1
_DISABLE_POLL_S: Final = 0.02
_RETRY_DISABLE_CODES: Final = frozenset({"busy", "stop_in_progress"})
# Ruling 101 (N7): after a halt that overran, also while the state refuses the disable.
_RETRY_AFTER_HALT_FAILED_CODES: Final = _RETRY_DISABLE_CODES | {"state_refused"}
_REGISTRY_STOP_S: Final = 2.0
_SIM_STOP_S: Final = 2.5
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
        # 1. Refuse new commands (`stopping` is already set); say so; ask the web server to stop.
        self.registry.events.publish(
            kind="server", message="The dashboard server is stopping.", data={"what": "stopping"}
        )
        for listener in self._stop_listeners:
            try:
                listener()
            except Exception:  # noqa: BLE001 - one listener must not block the others
                _log.exception("a shutdown listener failed")
        # 2. Halt any motion (M5); 3. leave drag mode this server started (M6; this build
        # never starts it, so that step returns at once).
        halt_failed = self._halt_all()
        self._leave_drag_all()
        # 4. Disable every arm whose state allows auto_disable.
        self._disable_all(
            min(time.perf_counter() + DISABLE_BUDGET_S, deadline), halt_failed=halt_failed
        )
        # 5. Release the Modbus master (M6). This build never creates one.
        self._release_modbus_all()
        # 6. Stop recordings and the robot threads, the fake robots, then flush and release.
        self._aux_stop.set()
        sims = [
            threading.Thread(target=sim.stop, name=f"cr3-simstop-{robot_id}", daemon=True)
            for robot_id, sim in self.options.sim_processes.items()
        ]
        for thread in sims:
            thread.start()
        self.registry.stop(
            timeout_s=min(_REGISTRY_STOP_S, max(deadline - time.perf_counter(), 0.2))
        )
        for thread in sims:
            thread.join(max(min(deadline - time.perf_counter(), _SIM_STOP_S), 0.0))
        self.keep_awake.close()
        for hook in self._hooks:
            try:
                hook()
            except Exception:  # noqa: BLE001 - every hook must get its turn
                _log.exception("a shutdown hook failed")

    # ------------------------------------------------------------------ shutdown steps 2 to 5

    def _halt_all(self) -> frozenset[str]:
        """Step 2 (M5): ``halt`` for every robot (a planned stop of any motion, no latch), then
        wait up to ``HALT_BUDGET_S`` for every motion to be over. A step that overruns is
        logged, and every robot whose motion has not ended gets Stop latched as a fault with
        cause ``halt_failed`` (rulings 101 N7 and 105: the stream is aborted and ``ResetRobot()``
        sent at once, ruling 74); the sequence goes on. Returns those robots' ids."""
        deadline = time.perf_counter() + HALT_BUDGET_S
        for robot_id in self.registry.robot_ids:
            try:
                self.registry.unit(robot_id).submit(
                    Command(
                        robot_id=robot_id,
                        kind=CommandKind.HALT,
                        params=MappingProxyType({}),
                        origin="shutdown",
                        client_id=None,
                    )
                )
            except Exception:  # noqa: BLE001 - one robot must not keep the others from the halt
                _log.exception(
                    "robot %s: halt on exit failed", robot_id, extra={"robot_id": robot_id}
                )
        while True:
            moving = [
                robot_id
                for robot_id in self.registry.robot_ids
                if self.registry.snapshot(robot_id).control.motion is not None
            ]
            if not moving:
                return frozenset()
            if time.perf_counter() >= deadline:
                _log.warning("shutdown step 2 overran its budget: %s", ", ".join(moving))
                for robot_id in moving:
                    self._latch_halt_failed(robot_id)
                return frozenset(moving)
            time.sleep(_DISABLE_POLL_S)

    def _latch_halt_failed(self, robot_id: str) -> None:
        """Stop for ``robot_id``, latched as a fault with cause ``halt_failed`` (ruling 101 N7).

        Never raises: one robot must not keep the others from the sequence.
        """
        try:
            self.registry.unit(robot_id).submit(
                Command(
                    robot_id=robot_id,
                    kind=CommandKind.STOP,
                    params=MappingProxyType({"reason": "shutdown", "cause": "halt_failed"}),
                    origin="server",  # ruling 114(b): only the server's own stop has a cause
                    client_id=None,
                )
            )
        except Exception:  # noqa: BLE001 - logged; the sequence goes on
            _log.exception(
                "robot %s: Stop after the halt on exit failed",
                robot_id,
                extra={"robot_id": robot_id},
            )

    def _leave_drag_all(self) -> None:
        """Step 3 (M6): ``StopDrag()`` if this server started drag mode. None before M6."""

    def _release_modbus_all(self) -> None:
        """Step 5 (M6): ``ModbusClose``. No Modbus master exists before M6."""

    def _disable_all(
        self, step_deadline: float, *, halt_failed: frozenset[str] = frozenset()
    ) -> None:
        """Step 4: per robot, in parallel, ``auto_disable`` with origin ``shutdown``.

        Every command goes through the core's admission (``core.md`` 7.3), so an arm in drag
        mode, streaming, paused, in error, under external control, or a robot without ``power``
        is sent nothing. ``halt_failed``: the robots whose halt overran step 2 (ruling 101 N7);
        for them a refusal of the state is tried again too. Abandoned at ``step_deadline``.
        """
        workers = [
            threading.Thread(
                target=self._disable_one,
                args=(robot_id, step_deadline, robot_id in halt_failed),
                name=f"cr3-exit-disable-{robot_id}",
                daemon=True,
            )
            for robot_id in self.registry.robot_ids
        ]
        for thread in workers:
            thread.start()
        for thread in workers:
            thread.join(max(step_deadline - time.perf_counter(), 0.0))
        late = [thread.name for thread in workers if thread.is_alive()]
        if late:
            _log.warning("shutdown step 4 overran its budget: %s", ", ".join(late))

    def _disable_one(self, robot_id: str, step_deadline: float, halt_failed: bool = False) -> None:
        """Submit ``auto_disable`` and wait for ``enable_status == 0``, until ``step_deadline``.

        A refusal of ``busy`` (another operation pending) or ``stop_in_progress`` (the Stop
        sequence not yet at rest) is tried again every 20 ms, as the idle timer does, so the arm
        is disabled as soon as its state allows. ``halt_failed`` (the robot's halt overran step 2
        and Stop was latched as a fault, ruling 101 N7): a refusal of the state
        (``state_refused``, for example while the aborted stream is still ending) is tried again
        as well. Any other refusal ends the step for this robot.
        """
        extra = {"robot_id": robot_id}
        retry_codes = _RETRY_AFTER_HALT_FAILED_CODES if halt_failed else _RETRY_DISABLE_CODES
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
            if submitted_ns is None:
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
