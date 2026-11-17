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
from backend.core.platform_support import KeepAwake
from backend.core.registry import DeviceRegistry, is_loopback
from backend.core.selftest import SelfTest
from backend.core.sim_process import SimProcess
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
_REGISTRY_STOP_S: Final = 2.0
_SIM_STOP_S: Final = 2.5
_AWAKE_PERIOD_S: Final = 0.5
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
            self.stopping = True
        self._requested.set()

    def wait_shutdown(self, timeout_s: float) -> bool:
        """Wait until the sequence has finished; True if it has."""
        return self._done.wait(timeout_s)

    # ------------------------------------------------------------------ threads

    def _awake_main(self) -> None:
        """Hold the PC awake while a recording or a self-test runs (``session.md`` 10.3)."""
        while not self._aux_stop.wait(_AWAKE_PERIOD_S):
            try:
                self.keep_awake.set(self._awake_wanted())
            except Exception:  # noqa: BLE001 - a failing probe must not end the supervisor
                _log.exception("keep-awake supervisor failed")

    def _awake_wanted(self) -> bool:
        if self.selftest.status().running:
            return True
        for robot_id in self.registry.robot_ids:
            snapshot = self.registry.snapshot(robot_id)
            if snapshot.recording is not None or snapshot.control.session_enabled:
                return True
        return False

    def _shutdown_main(self) -> None:
        self._requested.wait()
        begin = time.perf_counter()
        deadline = begin + SHUTDOWN_BUDGET_S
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
        # 2 to 5 (halt, leave drag mode, disable, release Modbus) belong to later phases; in this
        # build nothing was ever commanded, so there is nothing to undo.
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
