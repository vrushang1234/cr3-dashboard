"""One robot never touches the other (`docs/architecture/testing.md` 7.3; M7 section 9.3, T7.7b).

Two robots on one server, `cr3` and `cr3b` (testing.md 7.1): `cr3` goes through a fault, a Stop
sequence, a lost link, a locked phase or a shutdown problem while `cr3b` is busy in one of four
scenes: enabled and idle; jogging; in drag mode of ours; its gripper holding an object. **A fault
latch belongs to its robot** (BOARD.md ruling 149(b), decision D4): one robot's fault does not
stop the other; only the operator's Stop stops every robot.

"Untouched" is measured, never assumed, and judged by `cr3b`'s own fake robot (its `received()`
and `snapshot()`) and by the server's event bus, against a baseline window of the same scene
taken just before the event on the same rig (the run in which the event did not happen):

- every command `cr3b` receives in the window is one it also received in the baseline (its polls
  and its own stream), each poll keeps its cadence (no gap above its period plus slack, no burst),
  and every `ServoJ` it receives continues its own jog (its own joints, its own direction);
- jogging: no gap above 45 ms between `ServoJ` arrivals in the window (the only timing bound of
  the scenes, so only the jogging scene is `serial`);
- its state, its Stop latch (the latch flag and the number of latches, which the core counts and
  the bus shows as one `stop` `latched` event each) and its session epoch do not change;
- no event at all is published under its id in the window;
- a probe command submitted to it in the baseline and in the window gets the same answer, and
  after the window its own controls work (a jog, the release of its jog, the end of its drag
  mode, a gripper move).

Black box (M7 section 2): a real `ServerRuntime` (no web server, as `tests/shutdownutil.py` does
it) on two fake robots, its units driven through their public `submit`/`snapshot`; rows 8 and 9
go through the web layer. Batches (testing.md 2.4, method 1): the jogging scene asserts a bound
below 50 ms and runs on its own; the other three scenes of one event run at the same time, each
on its own fake robots and server.

Written from the specification only: testing.md 2, 7; M7 sections 1, 2, 9; `motion.md` 12;
`core.md` 4, 6, 7; `session.md` 5, 8, 9, 10.1; `gripper.md` 4, 11; `fake-robot.md`; BOARD.md
rulings 126(b), 149(b).

Private rig helpers, to be replaced by `tests/tworobotutil.py` at the merge: `_robot_entries`,
`_build_server`, `_Pair`, `_pair`, `_Pairs`, `_enter_scene`, `_Window`, `_judge_untouched`.
"""

from __future__ import annotations

import itertools
import socket
import threading
import time
import uuid
from collections.abc import Callable, Iterator, Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
import uvicorn

from backend.api.app import create_app
from backend.api.middleware import WS_MAX_FRAME_BYTES
from backend.api.runtime import RuntimeOptions, ServerRuntime
from backend.core.calibration import write_calibration
from backend.core.capabilities import Capability
from backend.core.events import Event
from backend.core.snapshot import LinkState, StopPhase
from backend.core.state_machine import CommandKind, RobotState
from backend.session.phase_lock import PhaseRecord, write_phase_lock
from backend.sim import FakeRobot, FakeRobotConfig, TcpModeFault
from backend.sim.records import ReceivedCommand
from tests.conftest import FakeRobotFactory
from tests.coreutil import config_document, make_config, robot_entry
from tests.dragutil import Attendance, DragRig
from tests.motionrig import LIMITS_DEG, QUERIES, parse_servoj
from tests.serverutil import ServerRig, stop_server
from tests.shutdownutil import (
    DRAG_STOP_BUDGET_S,
    STEP_TOL_S,
    commands,
    connect_gripper,
    first,
    hold_object,
    names,
    shut_down,
)
from tests.simproc import SimProcess
from tests.wsmotion import Tab

CR3 = "cr3"
CR3B = "cr3b"
SCENES = ("idle", "jog", "drag", "grip")
OTHER_SCENES = ("idle", "drag", "grip")
SCENE_STATE = {
    "idle": RobotState.ENABLED_IDLE,
    "jog": RobotState.STREAMING,
    "drag": RobotState.DRAG,
    "grip": RobotState.ENABLED_IDLE,
}

# testing.md 7.1. The joint speed cap is one value for the server (`limits` in core.md 2.1), so
# the two caps of 7.1 cannot both be configured; both robots run at the configured 18 deg/s.
CR3_PAYLOAD_KG = 1.3
CR3B_PAYLOAD_KG = 0.5
GRIPPER = {"driver": "dh_ag145"}
# cr3b starts elsewhere than cr3 on four joints, so a target of cr3's would be visible on cr3b.
CR3B_START_DEG = (86.075073, 2.879166, 58.326088, 26.651398, -96.545937, 68.707039)
FAST = 20.0  # the fake robots' time scale: enable, power on and Home run 20 times faster

# testing.md 7.3 and the configuration of these rigs.
SERVOJ_GAP_S = 0.045  # no gap above 45 ms between cr3b's ServoJ arrivals
ALARM_REFRESH_S = 0.5  # robots[].alarm_refresh_s: cr3b's GetErrorID() poll
POLL_PERIOD_S = {"geterrorid": ALARM_REFRESH_S, "getholdregs": 0.5}  # gripper.md 2 POLL_IDLE_S
POLL_SLACK_S = 0.2  # a poll waits behind at most one other exchange, plus scheduling
BASELINE_S = 1.2
BUSY_POLL_S = 0.01


def _sleep_until(deadline_s: float) -> None:
    while (left := deadline_s - time.perf_counter()) > 0:
        time.sleep(min(left, 0.05))


def _wait(predicate: Callable[[], bool], timeout_s: float, what: str) -> None:
    deadline = time.perf_counter() + timeout_s
    while not predicate():
        if time.perf_counter() > deadline:
            raise AssertionError(f"timed out after {timeout_s} s waiting for {what}")
        time.sleep(BUSY_POLL_S)


# -- the two-robot server (private; tests/tworobotutil.py at the merge) ---------------------------


def _ports(fake: FakeRobot | tuple[int, int, int]) -> dict[str, int]:
    if isinstance(fake, FakeRobot):
        return {
            "dashboard_port": fake.dashboard_port,
            "motion_port": fake.motion_port,
            "feedback_port": fake.feedback_port,
        }
    dashboard, motion, feedback = fake
    return {"dashboard_port": dashboard, "motion_port": motion, "feedback_port": feedback}


def _robot_entries(
    cr3: FakeRobot | tuple[int, int, int],
    cr3b: FakeRobot,
    *,
    cr3_extra: Mapping[str, Any] | None = None,
    cr3b_extra: Mapping[str, Any] | None = None,
) -> list[dict[str, Any]]:
    """testing.md 7.1: cr3 with the reserved Stop connection and 1.3 kg, cr3b without it and
    with 0.5 kg; both with a gripper and joint limits."""
    limits = [list(pair) for pair in LIMITS_DEG]
    common: dict[str, Any] = {"alarm_refresh_s": ALARM_REFRESH_S, "end_effector": GRIPPER}
    cr3_entry = robot_entry(
        CR3,
        "127.0.0.1",
        address=_ports(cr3),
        **common,
        joint_limits_deg=limits,
        reserve_stop_connection=True,
        payload={"mass_kg": CR3_PAYLOAD_KG, "center_mm": [0.0, 0.0, 60.0]},
    )
    cr3b_entry = robot_entry(
        CR3B,
        "127.0.0.1",
        address=_ports(cr3b),
        **common,
        joint_limits_deg=limits,
        reserve_stop_connection=False,
        payload={"mass_kg": CR3B_PAYLOAD_KG, "center_mm": [0.0, 0.0, 60.0]},
    )
    cr3_entry.update(cr3_extra or {})
    cr3b_entry.update(cr3b_extra or {})
    return [cr3_entry, cr3b_entry]


def _build_server(
    tmp_path: Path,
    entries: list[dict[str, Any]],
    fakes: Sequence[FakeRobot],
    *,
    simulated: frozenset[str] = frozenset({CR3, CR3B}),
    document_extra: Mapping[str, Any] | None = None,
    server_update: Mapping[str, Any] | None = None,
    before_start: Callable[[Path], None] | None = None,
    serve: bool = False,
) -> ServerRig:
    """A `ServerRuntime` on the robots of `entries`; with `serve`, a real uvicorn server on it
    (as `tests/serverutil.build_server` does it), else no web server."""
    config_dir = tmp_path / "cfg"
    config = make_config(config_dir, config_document(robots=entries, **dict(document_extra or {})))
    if server_update:  # the schema's minimum idle time is 60 s; the idle row shortens it
        config = config.model_copy(
            update={"server": config.server.model_copy(update=dict(server_update))}
        )
    data_dir = tmp_path / "data"
    data_dir.mkdir(parents=True, exist_ok=True)
    if before_start is not None:
        before_start(data_dir)
    listener = socket.socket()
    listener.bind(("127.0.0.1", 0))
    listener.listen(64)
    port = int(listener.getsockname()[1])
    runtime = ServerRuntime(
        RuntimeOptions(
            config=config,
            config_path=config_dir / "config.yaml",
            data_dir=data_dir,
            port=port,
            simulated=simulated,
            sim_processes={},
            ui_dir=None,
        )
    )
    runtime.start()
    ids = [str(entry["id"]) for entry in entries]
    rig = ServerRig(runtime, create_app(runtime), port, list(fakes), data_dir, robot_ids=ids)
    if not serve:
        listener.close()
        return rig
    server = uvicorn.Server(
        uvicorn.Config(
            rig.app,
            log_level="warning",
            lifespan="off",
            ws_ping_interval=None,
            ws_max_size=WS_MAX_FRAME_BYTES,
        )
    )
    thread = threading.Thread(
        target=server.run, kwargs={"sockets": [listener]}, name="test-uvicorn", daemon=True
    )
    thread.start()
    _wait(lambda: server.started, 10.0, "uvicorn started")
    rig.uvicorn_server = server
    rig.thread = thread
    return rig


def _unit_rig(server: ServerRig, robot_id: str, fake: Any) -> DragRig:
    unit = server.runtime.registry.unit(robot_id)
    base = SimpleNamespace(core=unit, fake=fake, events=server.runtime.registry.events)
    rig = DragRig(base, robot_id)  # type: ignore[arg-type]
    rig.attendance = Attendance()
    return rig


@dataclass
class _Pair:
    """One server with cr3 and cr3b, each driven through its unit (`DragRig`)."""

    server: ServerRig
    cr3: DragRig
    cr3b: DragRig
    scene: str = "idle"
    jog_id: str | None = None
    attended: bool = True
    tabs: list[Tab] = field(default_factory=list)
    procs: list[SimProcess] = field(default_factory=list)  # the test's fake robot processes
    _toucher_stop: threading.Event = field(default_factory=threading.Event)
    _toucher: threading.Thread | None = None

    def start_attendance(self) -> None:
        """Touch the attendance clock every 0.5 s, as the web layer does while a tab is open."""

        def run() -> None:
            next_s = time.perf_counter()
            while not self._toucher_stop.is_set():
                if self.attended:
                    self.server.runtime.registry.touch_attendance()
                next_s += 0.5
                _sleep_until_or(self._toucher_stop, next_s)

        self._toucher = threading.Thread(target=run, name="test-attendance", daemon=True)
        self._toucher.start()

    def events(self, robot_id: str, after_ns: int = 0, before_ns: int | None = None) -> list[Event]:
        events, _ = self.server.runtime.registry.events.since(0, limit=5000)
        return [
            e
            for e in events
            if e.robot_id == robot_id
            and e.t_ns >= after_ns
            and (before_ns is None or e.t_ns <= before_ns)
        ]

    def latched_events(self, robot_id: str, after_ns: int = 0) -> list[Event]:
        return [
            e
            for e in self.events(robot_id, after_ns)
            if e.kind == "stop" and e.data.get("what") == "latched"
        ]

    def close(self) -> None:
        self._toucher_stop.set()
        if self._toucher is not None:
            self._toucher.join(2.0)
        for rig in (self.cr3, self.cr3b):
            rig.stop_heartbeats()
        for tab in self.tabs:
            tab.close()
        stop_server(self.server)


def _sleep_until_or(stop: threading.Event, deadline_s: float) -> None:
    while not stop.is_set() and (left := deadline_s - time.perf_counter()) > 0:
        time.sleep(min(left, 0.05))


def _fake(factory: FakeRobotFactory, start_deg: Sequence[float] | None = None) -> FakeRobot:
    config = FakeRobotConfig(time_scale=FAST)
    if start_deg is not None:
        config = FakeRobotConfig(time_scale=FAST, initial_joints_deg=tuple(start_deg))  # type: ignore[arg-type]
    return factory(config)


def _pair(
    tmp_path: Path,
    factory: FakeRobotFactory,
    *,
    cr3_fake: Any = None,
    cr3_ports: tuple[int, int, int] | None = None,
    cr3_extra: Mapping[str, Any] | None = None,
    simulated: frozenset[str] = frozenset({CR3, CR3B}),
    document_extra: Mapping[str, Any] | None = None,
    server_update: Mapping[str, Any] | None = None,
    before_start: Callable[[Path], None] | None = None,
    serve: bool = False,
) -> _Pair:
    """Two fake robots (cr3b's started elsewhere, CR3B_START_DEG) and a server on them."""
    if cr3_fake is None and cr3_ports is None:
        cr3_fake = _fake(factory)
    cr3b_fake = _fake(factory, CR3B_START_DEG)
    entries = _robot_entries(
        cr3_ports if cr3_fake is None else cr3_fake, cr3b_fake, cr3_extra=cr3_extra
    )
    server = _build_server(
        tmp_path,
        entries,
        [],  # the fakes belong to the factory, which stops them
        simulated=simulated,
        document_extra=document_extra,
        server_update=server_update,
        before_start=before_start,
        serve=serve,
    )
    pair = _Pair(server, _unit_rig(server, CR3, cr3_fake), _unit_rig(server, CR3B, cr3b_fake))
    pair.start_attendance()
    for rig in (pair.cr3, pair.cr3b):
        _wait(
            lambda r=rig: (
                r.snap().dashboard.state is LinkState.UP
                and r.snap().state is not RobotState.DISCONNECTED
            ),
            10.0,
            f"{rig.robot_id} links up",
        )
    return pair


class _Pairs:
    """Every pair a test built; all closed at the end, whatever happened."""

    def __init__(self, tmp_path: Path, factory: FakeRobotFactory) -> None:
        self.tmp_path = tmp_path
        self.factory = factory
        self.made: list[_Pair] = []
        self.procs: list[SimProcess] = []
        self._lock = threading.Lock()
        self._n = 0

    def make(self, **kwargs: Any) -> _Pair:
        with self._lock:
            self._n += 1
            folder = self.tmp_path / f"pair{self._n}"
        pair = _pair(folder, self.factory, **kwargs)
        pair.procs = self.procs
        with self._lock:
            self.made.append(pair)
        return pair

    def close(self) -> None:
        try:
            for pair in self.made:
                pair.close()
        finally:
            for proc in self.procs:
                proc.kill()


@pytest.fixture
def pairs(tmp_path: Path, fake_robot_factory: FakeRobotFactory) -> Iterator[_Pairs]:
    made = _Pairs(tmp_path, fake_robot_factory)
    yield made
    made.close()


# -- cr3b's scenes ---------------------------------------------------------------------------------


def _verify_convention(pair: _Pair) -> None:
    """Show cr3b's orientation verifier three tool orientations (motion.md 15) before the
    scene, so that its `verified` notice, its own event, does not fall in a window."""
    rig = pair.cr3b
    for offset_deg in (12.0, 24.0, 36.0):
        rig.fake.set_joints([*CR3B_START_DEG[:5], CR3B_START_DEG[5] + offset_deg])
        time.sleep(0.25)  # the verifier looks five times a second (motion.md 15)
    _wait(
        lambda: any(
            e.kind == "notice" and e.data.get("code") == "orientation_convention"
            for e in pair.events(CR3B)
        ),
        3.0,
        "cr3b's angle convention verified",
    )
    rig.fake.set_joints(list(CR3B_START_DEG))


def _enter_scene(pair: _Pair, scene: str) -> None:
    """Put cr3b in `scene` (testing.md 7.3) and wait until it is really there."""
    rig = pair.cr3b
    pair.scene = scene
    if scene == "jog":
        _verify_convention(pair)
    if scene == "grip":
        connect_gripper(rig)
        hold_object(rig)
    rig.enable()
    if scene == "jog":
        motion_id, result = rig.jog(1, 1)
        assert result.accepted, result
        pair.jog_id = motion_id
        rig.wait_fake_moving(1)
    elif scene == "drag":
        rig.start_drag()
        assert rig.fake.snapshot().dragging
    _wait(lambda: rig.snap().state is SCENE_STATE[scene], 5.0, f"cr3b in {scene}")


def _probe(pair: _Pair) -> tuple[bool, str | None]:
    """A command to cr3b whose answer must not depend on cr3 (the same in baseline and window)."""
    result = pair.cr3b.submit(CommandKind.SET_SPEED, client_id="tab-b", fraction=0.25)
    return result.accepted, result.code


def _controls_work(pair: _Pair) -> None:
    """After the window: cr3b's own controls still work, scene by scene."""
    rig = pair.cr3b
    if pair.scene == "jog":
        assert pair.jog_id is not None
        rig.release(pair.jog_id)
        rig.stop_heartbeats()
        end = rig.wait_motion_end(pair.jog_id)
        assert end.data["end_reason"] == "released", end.data
        assert rig.record(pair.jog_id)["fault"] is None
        rig.wait_core_at_rest()
    elif pair.scene == "drag":
        rig.end_drag()
        _wait(lambda: not rig.fake.snapshot().dragging, 3.0, "cr3b out of drag mode")
    elif pair.scene == "grip":
        result = rig.submit(CommandKind.GRIPPER_MOVE, opening_permille=1000, force_percent=None)
        assert result.accepted, result
        _wait(lambda: rig.fake.snapshot().gripper_reference == 1000, 3.0, "cr3b's gripper opens")
    else:
        before = rig.joints()[1]
        rig.short_jog(2, 1)
        assert rig.joints()[1] - before > 0.1, "cr3b's jog did not move J2"


# -- the judge -------------------------------------------------------------------------------------


@dataclass
class _Window:
    """What cr3b looked like over the baseline and at the start of the window."""

    base_start_ns: int
    base_end_ns: int
    state: RobotState
    epoch: int
    latches: int
    probe: tuple[bool, str | None]
    end_ns: int = 0
    probe_in_window: tuple[bool, str | None] | None = None


def _arrivals(fake: FakeRobot, start_ns: int, end_ns: int) -> list[ReceivedCommand]:
    return [r for r in fake.received() if start_ns <= r.time_ns <= end_ns]


def _gaps_s(times_ns: Sequence[int], end_ns: int | None = None) -> list[float]:
    marks = list(times_ns) + ([end_ns] if end_ns is not None else [])
    return [(b - a) / 1e9 for a, b in itertools.pairwise(marks)]


def _baseline(pair: _Pair) -> _Window:
    """cr3b in its scene for BASELINE_S with nothing happening to cr3."""
    rig = pair.cr3b
    start_ns = time.perf_counter_ns()
    probe = _probe(pair)
    _sleep_until(time.perf_counter() + BASELINE_S)
    snap = rig.snap()
    return _Window(
        start_ns,
        time.perf_counter_ns(),
        snap.state,
        snap.control.session_epoch,
        len(pair.latched_events(CR3B)),
        probe,
    )


def _judge_untouched(pair: _Pair, window: _Window) -> list[str]:
    """Every way cr3b could have been touched in the window, as a list of findings."""
    rig = pair.cr3b
    found: list[str] = []
    start_ns, end_ns = window.base_end_ns, window.end_ns
    base = _arrivals(rig.fake, window.base_start_ns, window.base_end_ns)
    seen = _arrivals(rig.fake, start_ns, end_ns)
    allowed = {(r.port, r.name) for r in base}
    extra = sorted({(r.port, r.name) for r in seen} - allowed)
    if extra:
        found.append(
            f"cr3b received commands it did not receive without the event: {extra}: "
            + str(
                [
                    (r.text, round((r.time_ns - start_ns) / 1e9, 3))
                    for r in seen
                    if (r.port, r.name) in set(extra)
                ][:8]
            )
        )
    # each poll keeps its cadence: no gap above its period plus slack, no burst
    for name, period_s in POLL_PERIOD_S.items():
        base_times = [r.time_ns for r in base if r.name == name]
        if len(base_times) < 2:
            continue
        times = [r.time_ns for r in rig.fake.received() if r.name == name and r.time_ns <= end_ns]
        times = [t for t in times if t >= start_ns - int(period_s * 2e9)]
        gaps = _gaps_s(times, end_ns)
        if gaps and max(gaps) > period_s + POLL_SLACK_S:
            found.append(
                f"cr3b's {name} poll stopped for {max(gaps):.3f} s in the window "
                f"(period {period_s} s; gaps {[round(g, 3) for g in gaps]})"
            )
        inner = _gaps_s([t for t in times if t >= start_ns])
        if inner and min(_gaps_s(base_times)) >= period_s * 0.8 and min(inner) < period_s * 0.4:
            found.append(f"cr3b's {name} came in a burst: gaps {[round(g, 3) for g in inner]}")
    # the motion port: only cr3b's own jog
    servojs = [r for r in seen if r.port == "motion" and r.name == "servoj"]
    if pair.scene == "jog":
        gaps = _gaps_s([r.time_ns for r in servojs])
        if len(servojs) < 2:
            found.append(f"cr3b's jog stream stopped: {len(servojs)} ServoJ in the window")
        elif max(gaps) > SERVOJ_GAP_S:
            worst = max(range(len(gaps)), key=gaps.__getitem__)
            found.append(
                f"cr3b's ServoJ stream had a gap of {gaps[worst] * 1000:.1f} ms "
                f"({(servojs[worst].time_ns - start_ns) / 1e6:.0f} ms into the window; "
                f"bound {SERVOJ_GAP_S * 1000:.0f} ms); {sum(g > 0.035 for g in gaps)} of "
                f"{len(gaps)} above 35 ms"
            )
        last = None
        for record in servojs:
            joints = parse_servoj(record.text)
            others = [abs(a - b) for a, b in zip(joints[1:], CR3B_START_DEG[1:], strict=True)]
            if max(others) > 0.01 or (last is not None and joints[0] < last - 1e-6):
                found.append(f"a ServoJ on cr3b that is not its own jog: {record.text}")
                break
            last = joints[0]
        end = rig.motion_event(pair.jog_id or "", "ended")
        if end is not None and end.t_ns <= end_ns:
            found.append(f"cr3b's jog ended in the window: {dict(end.data)}")
    elif servojs:
        found.append(f"cr3b received {len(servojs)} ServoJ in scene {pair.scene}")
    # state, latch, epoch, events
    snap = rig.snap()
    if snap.state is not window.state:
        found.append(f"cr3b's state changed: {window.state.value} -> {snap.state.value}")
    if snap.control.session_epoch != window.epoch:
        epoch = snap.control.session_epoch
        found.append(f"cr3b's session epoch changed: {window.epoch} -> {epoch}")
    if snap.control.stop.latched or len(pair.latched_events(CR3B)) != window.latches:
        found.append(f"cr3b was latched: {snap.control.stop}")
    events = pair.events(CR3B, start_ns, end_ns)
    if events:
        found.append(
            "events under cr3b's id in the window: "
            + str([(e.kind, e.message, round((e.t_ns - start_ns) / 1e9, 3)) for e in events][:8])
        )
    if window.probe_in_window is not None and window.probe_in_window != window.probe:
        found.append(f"cr3b's probe answered {window.probe_in_window}, before {window.probe}")
    return found


# -- one event on cr3, judged on cr3b in one scene ------------------------------------------------


@dataclass(frozen=True)
class _Event:
    """An event on cr3 (one case of a row of testing.md 7.3)."""

    name: str
    prepare: Callable[[_Pair], None]  # cr3 before the event (before cr3b's scene)
    make: Callable[[_Pair], None]  # the event itself
    done: Callable[[_Pair, int], bool]  # cr3 has gone through it (given the event's start)
    check: Callable[[_Pair, int], None]  # proof, on cr3, that the event happened
    min_window_s: float = 1.0
    timeout_s: float = 8.0
    pair_kwargs: Mapping[str, Any] = field(default_factory=dict)
    build: Callable[[_Pairs, Mapping[str, Any]], _Pair] | None = None


def _run_scene(pairs: _Pairs, event: _Event, scene: str) -> _Pair:
    """Build a pair, put cr3 in place and cr3b in `scene`, take the baseline, make the event,
    judge cr3b, and check that its own controls still work afterwards."""
    if event.build is None:
        pair = pairs.make(**event.pair_kwargs)
    else:
        pair = event.build(pairs, event.pair_kwargs)
    event.prepare(pair)
    _enter_scene(pair, scene)
    window = _baseline(pair)
    start_ns = time.perf_counter_ns()
    event.make(pair)
    _sleep_until(time.perf_counter() + event.min_window_s / 2)
    window.probe_in_window = _probe(pair)
    _sleep_until(time.perf_counter() + event.min_window_s / 2)
    timed_out: list[str] = []
    try:
        _wait(lambda: event.done(pair, start_ns), event.timeout_s, f"cr3 through {event.name}")
    except AssertionError as exc:  # cr3b is judged all the same, and both are reported
        timed_out.append(str(exc))
    window.end_ns = time.perf_counter_ns()
    found = _judge_untouched(pair, window)
    assert not found, f"{event.name}: cr3b ({scene}) was touched:\n" + "\n".join(found)
    assert not timed_out, timed_out[0]
    event.check(pair, start_ns)
    # The operator is back (row 7 ends attendance; an idle arm would rightly be disabled).
    pair.attended = True
    pair.server.runtime.registry.touch_attendance()
    _controls_work(pair)
    return pair


# The jogging scene asserts a bound below 50 ms (cr3b's ServoJ arrivals), so it is serial and runs
# alone (testing.md 2.2 and 2.4 method 1); the other three scenes assert no bound in seconds and
# run each on its own rig in the parallel pass.
JOG = pytest.param("jog", marks=pytest.mark.serial, id="jog")  # a: cr3b ServoJ gaps <= 45 ms
SCENE_PARAMS = [JOG, "idle", "drag", "grip"]


def _ids(event: _Event) -> str:
    return event.name


# -- what happens to cr3 ---------------------------------------------------------------------------


def _cr3_jogging(pair: _Pair) -> None:
    pair.cr3.enable()
    _, result = pair.cr3.jog(1, 1)
    assert result.accepted, result
    pair.cr3.wait_fake_moving(1)


def _cr3_enabled(pair: _Pair) -> None:
    pair.cr3.enable()


def _cr3_enabled_without_motion(pair: _Pair) -> None:
    """Enabled where motion is unavailable: no motion link is needed (or brought up)."""
    pair.cr3.wait_core_at_rest()
    pair.cr3.operation(CommandKind.ENABLE, confirmation_ok=True)
    pair.cr3.wait_state(RobotState.ENABLED_IDLE)


def _nothing(_pair: _Pair) -> None:
    return None


def _cr3_stop_events(pair: _Pair, start_ns: int, what: str) -> list[Event]:
    return [
        e for e in pair.events(CR3, start_ns) if e.kind == "stop" and e.data.get("what") == what
    ]


def _cr3_stop_at_rest(pair: _Pair, start_ns: int) -> bool:
    stop = pair.cr3.snap().control.stop
    return (
        stop.latched
        and stop.phase is StopPhase.AT_REST
        and bool(_cr3_stop_events(pair, start_ns, "at_rest"))
    )


def _cr3_latched(pair: _Pair, start_ns: int) -> None:
    assert pair.latched_events(CR3, start_ns), "the event did not latch cr3"


def _cr3_links_up(pair: _Pair) -> bool:
    snap = pair.cr3.snap()
    return snap.dashboard.state is LinkState.UP and snap.feedback_link.state is LinkState.UP


def _cr3_received(pair: _Pair, name: str, start_ns: int) -> list[ReceivedCommand]:
    return [r for r in pair.cr3.fake.received() if r.name == name and r.time_ns >= start_ns]


def _drop(port: str) -> Callable[[_Pair], None]:
    return lambda pair: pair.cr3.fake.drop_connections(port)


def _set_fault(attribute: str, value: object) -> Callable[[_Pair], None]:
    return lambda pair: setattr(pair.cr3.fake.faults, attribute, value)


def _latched_at_rest(state: RobotState | None = None) -> Callable[[_Pair, int], bool]:
    def done(pair: _Pair, start_ns: int) -> bool:
        return _cr3_stop_at_rest(pair, start_ns) and (
            state is None or pair.cr3.snap().state is state
        )

    return done


def _no_check(_pair: _Pair, _start_ns: int) -> None:
    return None


def _always(_pair: _Pair, _start_ns: int) -> bool:
    return True


# Row 1
ALARM = _Event(
    "alarm",
    _cr3_jogging,
    lambda pair: pair.cr3.fake.set_alarms(controller=[22]),
    _latched_at_rest(RobotState.ERROR),
    _cr3_latched,
)
ESTOP = _Event(
    "estop",
    _cr3_jogging,
    lambda pair: pair.cr3.fake.press_estop(),
    lambda pair, t: (
        _cr3_stop_at_rest(pair, t)
        and pair.cr3.snap().state in (RobotState.POWERED_OFF, RobotState.ERROR)
    ),
    _cr3_latched,
)
# Row 2
FEEDBACK_LOST = _Event(
    "feedback_link_lost",
    _cr3_jogging,
    _drop("feedback"),
    lambda pair, t: _cr3_stop_at_rest(pair, t) and _cr3_links_up(pair),
    _cr3_latched,
)
DASHBOARD_LOST = _Event(
    "dashboard_link_lost",
    _cr3_jogging,
    _drop("dashboard"),
    lambda pair, t: _cr3_stop_at_rest(pair, t) and _cr3_links_up(pair),
    _cr3_latched,
)
MOTION_LOST = _Event(
    "motion_link_lost_during_a_jog",
    _cr3_jogging,
    _drop("motion"),
    _latched_at_rest(),
    _cr3_latched,
)


def _not_tcp(pair: _Pair) -> None:
    pair.cr3.fake.faults.tcp_mode = TcpModeFault.CLOSE_ON_CONNECT
    pair.cr3.fake.drop_connections("dashboard")


NOT_TCP = _Event(
    "not_in_tcp_mode",
    _cr3_jogging,
    _not_tcp,
    lambda pair, _t: pair.cr3.snap().state is RobotState.NOT_IN_TCP_MODE,
    _cr3_latched,
    min_window_s=1.5,
)
WRONG_TYPE = _Event(
    "wrong_robot_type",
    _cr3_jogging,
    _set_fault("feedback_field_overrides", {"robot_type": 5}),
    _latched_at_rest(RobotState.WRONG_ROBOT),
    _cr3_latched,
)


# Row 3
def _tracking_latch(pair: _Pair, start_ns: int) -> None:
    latched = pair.latched_events(CR3, start_ns)
    assert [e.data["cause"] for e in latched] == ["tracking_error"], [dict(e.data) for e in latched]
    assert latched[0].data["phase"] == "reset_robot", "a fault latch starts at the reset rung"
    assert len(_cr3_received(pair, "resetrobot", start_ns)) == 1, "ResetRobot() not on cr3, once"


TRACKING = _Event(
    "tracking_error",
    _cr3_jogging,
    _set_fault("follower_tau_factor", 8.0),  # the arm held back (tests/faultcases.py LAGGING)
    _latched_at_rest(),
    _tracking_latch,
)


# Row 4
def _cr3_in_drag_ignoring_stop_drag(pair: _Pair) -> None:
    pair.cr3.enable()
    pair.cr3.start_drag()
    pair.cr3.fake.faults.stop_drag_ignored = True


def _stop_cr3_only(pair: _Pair) -> None:
    result = pair.cr3.stop()  # `stop` to cr3's unit alone; the operator's Stop is every robot's
    assert result.accepted, result


def _escalated_to_disable(pair: _Pair, start_ns: int) -> None:
    phases = [e.data.get("phase") for e in _cr3_stop_events(pair, start_ns, "escalated")]
    assert "disable_robot" in phases, phases
    assert _cr3_received(pair, "disablerobot", start_ns), "DisableRobot() never reached cr3"


STOP_ESCALATES = _Event(
    "stop_sequence_to_its_disable_rung",
    _cr3_in_drag_ignoring_stop_drag,
    _stop_cr3_only,
    lambda pair, t: _cr3_stop_at_rest(pair, t) and bool(_cr3_received(pair, "disablerobot", t)),
    _escalated_to_disable,
)


# Row 5
def _cr3_moved_from_outside(pair: _Pair) -> None:
    pair.cr3.fake.set_joint_speeds([3.0, 0.0, 0.0, 0.0, 0.0, 0.0])


def _external_seen(pair: _Pair, _start_ns: int) -> bool:
    control = pair.cr3.snap().control
    seen = control.external_latched and (
        not control.stop.latched or control.stop.phase is StopPhase.AT_REST
    )
    if seen:
        pair.cr3.fake.set_joint_speeds([0.0] * 6)
    return seen


EXTERNAL_DISABLE = _Event(
    "disabled_from_outside",
    _cr3_jogging,
    lambda pair: pair.cr3.fake.set_power(powered=True, enabled=False),
    _latched_at_rest(RobotState.EXTERNAL_CONTROL),  # core.md 6.2: disabled elsewhere
    _cr3_latched,
)
EXTERNAL_MOVE = _Event(
    "moved_from_outside",
    _cr3_enabled,
    _cr3_moved_from_outside,
    _external_seen,
    _no_check,
)


# Row 6
def _cr3_gripper_connected(pair: _Pair) -> None:
    connect_gripper(pair.cr3)
    pair.cr3.enable()


def _cr3_dashboard_dropped_and_back(pair: _Pair, start_ns: int) -> bool:
    down = [
        e
        for e in pair.events(CR3, start_ns)
        if e.kind == "link" and e.data.get("port") == "dashboard" and e.data.get("state") == "down"
    ]
    return bool(down) and pair.cr3.snap().dashboard.state is LinkState.UP


def _gripper_cost_the_link(pair: _Pair, start_ns: int) -> None:
    assert _cr3_received(pair, "getholdregs", start_ns), "cr3's gripper was never polled"
    assert not pair.cr3.snap().control.session_enabled, "cr3's session was not reset"


GRIPPER_SILENT = _Event(
    "gripper_silent",
    _cr3_gripper_connected,
    _set_fault("gripper_silent", "timeout"),
    _cr3_dashboard_dropped_and_back,
    _gripper_cost_the_link,
)


# Row 7
def _unattended(pair: _Pair) -> None:
    pair.attended = False


def _idle_disabled(pair: _Pair, start_ns: int) -> bool:
    """Disabled, and the notice published (session.md 9: once that disable has succeeded, so
    a little after the state reads DISABLED)."""
    notices = [e for e in pair.events(CR3, start_ns) if e.kind == "notice"]
    return pair.cr3.snap().state is RobotState.DISABLED and bool(notices)


def _idle_notice(pair: _Pair, start_ns: int) -> None:
    notices = [e.message for e in pair.events(CR3, start_ns) if e.kind == "notice"]
    assert any("No browser has been connected" in text for text in notices), notices
    assert _cr3_received(pair, "disablerobot", start_ns)


IDLE_TIMER = _Event(
    "idle_timer",
    _cr3_enabled,
    _unattended,
    _idle_disabled,
    _idle_notice,
    pair_kwargs={"server_update": {"idle_disable_s": 1.5}},
)


# Row 8
def _locks_held_by_two_clients(pair: _Pair) -> None:
    tab1 = Tab(pair.server, str(uuid.uuid4()))
    pair.tabs.append(tab1)
    _wait(lambda: tab1.holds(CR3) and tab1.holds(CR3B), 3.0, "client 1 gets both locks")
    tab1.lock_message("lock_release", CR3B)
    _wait(lambda: not tab1.holds(CR3B), 3.0, "client 1 releases cr3b")
    tab2 = Tab(pair.server, str(uuid.uuid4()))
    pair.tabs.append(tab2)
    tab2.lock_message("lock_request", CR3B)
    _wait(lambda: tab2.holds(CR3B), 3.0, "client 2 holds cr3b")
    _cr3_jogging(pair)


def _take_over_cr3(pair: _Pair) -> None:
    tab3 = Tab(pair.server, str(uuid.uuid4()))
    pair.tabs.append(tab3)
    tab3.lock_message("take_over", CR3)


def _taken_over(pair: _Pair, _start_ns: int) -> bool:
    return len(pair.tabs) == 3 and pair.tabs[2].holds(CR3)


def _lock_passed(pair: _Pair, _start_ns: int) -> None:
    tab1, tab2, tab3 = pair.tabs
    assert not tab1.holds(CR3)
    assert tab3.holds(CR3)
    assert tab2.holds(CR3B), "client 2 lost cr3b's lock"
    assert not tab3.holds(CR3B)


TAKE_OVER = _Event(
    "take_over_by_a_third_client",
    _locks_held_by_two_clients,
    _take_over_cr3,
    _taken_over,
    _lock_passed,
    pair_kwargs={"serve": True},
)


# Row 9: cr3 a robot that is not simulated, with phase 0 or phase 1 passed (see the test).
LOCKED_BY_PHASE: Mapping[int, tuple[tuple[CommandKind, dict[str, Any]], ...]] = {
    2: (
        (CommandKind.POWER_ON, {}),
        (CommandKind.ENABLE, {"confirmation_ok": True}),
        (CommandKind.DISABLE, {}),
        (CommandKind.CLEAR_ERROR, {}),
        (CommandKind.CLEAR_STOP, {}),
        (CommandKind.SET_SPEED, {"fraction": 0.25}),
        (CommandKind.ACKNOWLEDGE_EXTERNAL, {}),
    ),
    3: (
        (CommandKind.JOG_START, {"motion_id": "m-1", "joint": 1, "direction": 1}),
        (
            CommandKind.PLAN_STEP,
            {"plan_id": "p", "frame": "base", "axis": "x", "direction": 1, "step": 1.0},
        ),
        (CommandKind.RUN_PLAN, {"motion_id": "m-2", "plan_id": "p"}),
    ),
    4: (
        (CommandKind.SAVE_POINT, {}),
        (CommandKind.DRAG_START, {"confirmation_ok": True}),
        (CommandKind.DRAG_STOP, {}),
        (CommandKind.GRIPPER_CONNECT, {}),
        (CommandKind.GRIPPER_HOME, {"confirmation_ok": True}),
        (CommandKind.GRIPPER_MOVE, {"opening_permille": 500, "force_percent": None}),
        (CommandKind.GRIPPER_SET_FORCE, {"force_percent": 50}),
    ),
}


def _locked_commands(passed: int) -> list[tuple[CommandKind, dict[str, Any]]]:
    """session.md 8.2: a capability of phase P is unlocked when `passed >= P - 1`."""
    return [c for phase, cs in LOCKED_BY_PHASE.items() if passed < phase - 1 for c in cs]


def _phase_lock(passed: int) -> Callable[[Path], None]:
    def write(data_dir: Path) -> None:
        write_phase_lock(data_dir, [PhaseRecord(CR3, "127.0.0.1", passed, ())])

    return write


def _phase_locked_event(passed: int) -> _Event:
    answers: dict[str, list[tuple[str, bool, str | None]]] = {}

    def make(pair: _Pair) -> None:
        answers["cr3"] = []
        for kind, params in _locked_commands(passed):
            result = pair.cr3.submit(kind, **params)
            answers["cr3"].append((kind.value, result.accepted, result.code))

    def check(pair: _Pair, start_ns: int) -> None:
        wrong = [a for a in answers["cr3"] if a[1:] != (False, "phase_locked")]
        assert not wrong, f"cr3 at passed={passed}: not refused phase_locked: {wrong}"
        sent = [r.text for r in pair.cr3.fake.received() if r.time_ns >= start_ns]
        assert all(t.split("(")[0].lower() in QUERIES for t in sent), sent

    return _Event(
        f"phase_{passed}_passed",
        _nothing,
        make,
        _always,
        check,
        pair_kwargs={"simulated": frozenset({CR3B}), "before_start": _phase_lock(passed)},
    )


# Row 10
def _jog_refused(code: str) -> tuple[Callable[[_Pair], None], Callable[[_Pair, int], None]]:
    answers: dict[str, Any] = {}

    def make(pair: _Pair) -> None:
        answers["jog"] = pair.cr3.jog(1, 1, heartbeats=False)[1]

    def check(pair: _Pair, _start_ns: int) -> None:
        result = answers["jog"]
        assert (result.accepted, result.code) == (False, code), result
        status = {s.capability: s for s in pair.cr3.core.capability_statuses()}[Capability.JOG]
        assert (status.available, status.reason) == (False, code), status
        assert not [r for r in pair.cr3.fake.received() if r.port == "motion"], "ServoJ on cr3"

    return make, check


_NO_LIMITS = _jog_refused("limits_not_configured")
NO_LIMITS = _Event(
    "no_joint_limits",
    _cr3_enabled_without_motion,
    _NO_LIMITS[0],
    _always,
    _NO_LIMITS[1],
    pair_kwargs={"cr3_extra": {"joint_limits_deg": None}},
)


def _inconsistent_calibration(data_dir: Path) -> None:
    """motion.md 16: a usable calibration of cr3 that is inconsistent at the configured cap of
    36 deg/s (the document of tests/integration/test_calibration_core.py, for cr3's setup)."""
    _phase_lock(3)(data_dir)
    write_calibration(
        data_dir,
        {
            "format_version": 1,
            "robot_id": CR3,
            "host": "127.0.0.1",
            "created_utc": "2026-11-18T10:00:00Z",
            "source_zip": "dashboard-test.zip",
            "coverage": {"complete": True, "missing": []},
            "measured": {
                "tau_s": 0.12,
                "settle_s": 0.55,
                "d_cap_deg": 4.0,
                "v_cap_deg_s": 36.0,
                "payload": {"mass_kg": CR3_PAYLOAD_KG, "center_mm": [0.0, 0.0, 60.0]},
                "tool_reach_mm": 200.0,  # the gripper's default reach (core.md 2.1)
            },
            "values": {
                "TRACK_LAG_S": 0.40,
                "GUARD_LAG_S": 0.45,
                "SETTLE_TIMEOUT_S": 1.1,
                "STOP_PLANNED_TIMEOUT_S": 1.6,
                "HEARTBEAT_TIMEOUT_MS": 230.0,
            },
            "applied_utc": "2026-11-18T11:00:00Z",
        },
    )


_CALIBRATION = _jog_refused("calibration_inconsistent")
CALIBRATION_REFUSED = _Event(
    "calibration_refused",
    _cr3_enabled_without_motion,
    _CALIBRATION[0],
    _always,
    _CALIBRATION[1],
    pair_kwargs={
        "simulated": frozenset({CR3B}),
        "before_start": _inconsistent_calibration,
        "document_extra": {"limits": {"joint_speed_cap_deg_s": 36.0}},
    },
)


# Row 11
def _free_ports(n: int) -> tuple[int, ...]:
    probes = [socket.socket() for _ in range(n)]
    try:
        for probe in probes:
            probe.bind(("127.0.0.1", 0))
        return tuple(int(p.getsockname()[1]) for p in probes)
    finally:
        for probe in probes:
            probe.close()


def _sim_args(ports: Sequence[int]) -> list[str]:
    dashboard, motion, feedback = ports
    return [
        "--dashboard-port",
        str(dashboard),
        "--motion-port",
        str(motion),
        "--feedback-port",
        str(feedback),
        "--time-scale",
        str(FAST),
    ]


def _pair_on_a_process(pairs: _Pairs, kwargs: Mapping[str, Any]) -> _Pair:
    ports = _free_ports(3)
    proc = SimProcess(*_sim_args(ports))
    pairs.procs.append(proc)
    pair = pairs.make(cr3_ports=ports, **kwargs)
    pair.cr3.fake = proc  # type: ignore[assignment]  # reached only through its ports here
    return pair


def _cr3_jogging_in_its_process(pair: _Pair) -> None:
    pair.cr3.enable()
    _, result = pair.cr3.jog(1, 1)
    assert result.accepted, result
    pair.cr3.wait_state(RobotState.STREAMING)


def _kill_and_restart(pair: _Pair) -> None:
    proc = pair.procs[-1]
    ports = (proc.dashboard_port, int(proc.hello["motion_port"]), proc.feedback_port)
    proc.proc.kill()
    proc.proc.wait(5.0)
    pair.cr3.wait_state(RobotState.DISCONNECTED, 5.0)
    pair.procs.append(SimProcess(*_sim_args(ports)))


KILLED = _Event(
    "fake_robot_process_killed",
    _cr3_jogging_in_its_process,
    _kill_and_restart,
    lambda pair, _t: pair.cr3.snap().state is not RobotState.DISCONNECTED and _cr3_links_up(pair),
    _no_check,
    timeout_s=10.0,
    build=_pair_on_a_process,
)


# -- the tests -------------------------------------------------------------------------------------


@pytest.mark.parametrize("scene", SCENE_PARAMS)
@pytest.mark.parametrize("event", [ALARM, ESTOP], ids=_ids)
def test_row_1_an_alarm_or_the_estop_on_cr3_leaves_cr3b_untouched(
    pairs: _Pairs, event: _Event, scene: str
) -> None:
    """Row 1: cr3 jogging gets an alarm, or its E-stop pressed (the arm powered off); its fault
    latch runs; cr3b is untouched."""
    _run_scene(pairs, event, scene)


@pytest.mark.parametrize("scene", SCENE_PARAMS)
@pytest.mark.parametrize(
    "event", [FEEDBACK_LOST, DASHBOARD_LOST, MOTION_LOST, NOT_TCP, WRONG_TYPE], ids=_ids
)
def test_row_2_a_lost_link_or_a_refused_connection_of_cr3_leaves_cr3b_untouched(
    pairs: _Pairs, event: _Event, scene: str
) -> None:
    """Row 2: during a jog of cr3, its feedback, dashboard or motion link is lost, or the
    controller is no longer in TCP mode, or it reports the wrong robot type; cr3b is untouched."""
    _run_scene(pairs, event, scene)


@pytest.mark.parametrize("scene", SCENE_PARAMS)
def test_row_3_a_fault_latch_belongs_to_its_robot(pairs: _Pairs, scene: str) -> None:
    """Row 3 (BOARD.md ruling 149(b)): cr3's arm is held back during a jog; cr3 latches the fault
    `tracking_error` at the reset rung and `ResetRobot()` reaches cr3, once; cr3b's latch, its
    number of latches and its sequence stay as they were, and `ResetRobot()` never reaches it.

    Proven by breaking the product: a fault of one core's motion loop handed to every core
    (`_LoopHost.fault` calling `_on_loop_fault` of each live `RobotCore`) made all four scenes
    fail: cr3b latched `tracking_error`, received `ResetRobot()` (and `StopDrag()` in drag mode),
    its jog ended with the fault and its state went to `stop_latched`. One `StopSequencer` shared
    by every core also made it fail (cr3's own sequence never came to rest)."""
    _run_scene(pairs, TRACKING, scene)


@pytest.mark.parametrize("scene", SCENE_PARAMS)
def test_row_4_a_stop_sequence_of_cr3_that_escalates_to_its_disable_rung(
    pairs: _Pairs, scene: str
) -> None:
    """Row 4: cr3 in drag mode of ours, its controller ignoring `StopDrag()`; a `stop` for cr3
    alone goes from the planned stop through `ResetRobot()` to `DisableRobot()` (motion.md 12);
    cr3b is untouched: none of the sequence's commands reaches it.

    Proven by breaking the product: the `STOP` jobs queued to the last-built core's queue (cr3b's)
    in `_queue_stop_job_locked` made all four scenes fail: cr3's sequence never had its commands
    written (no `DisableRobot()` reached cr3 within 8 s). cr3b's own claim rules dropped the
    misplaced jobs, so nothing of them reached cr3b's record."""
    _run_scene(pairs, STOP_ESCALATES, scene)


@pytest.mark.parametrize("scene", SCENE_PARAMS)
@pytest.mark.parametrize("event", [EXTERNAL_DISABLE, EXTERNAL_MOVE], ids=_ids)
def test_row_5_external_control_of_cr3_leaves_cr3b_untouched(
    pairs: _Pairs, event: _Event, scene: str
) -> None:
    """Row 5: cr3 disabled from outside during a jog, or moved from outside while enabled and
    idle (core.md 6.2); cr3b is untouched."""
    _run_scene(pairs, event, scene)


@pytest.mark.parametrize("scene", SCENE_PARAMS)
def test_row_6_a_silent_gripper_that_costs_cr3_its_dashboard_link(
    pairs: _Pairs, scene: str
) -> None:
    """Row 6 (gripper.md 4): cr3's gripper stops answering; its poll times out, which drops
    cr3's dashboard link and resets its session; cr3b's own polls go on at their cadence and it
    is untouched.

    Proven by breaking the product: one lock shared by every core held across a dashboard
    exchange (`_exchange`) made all four scenes fail: while cr3's unanswered gripper read waited
    for its timeout, cr3b's `GetErrorID()` poll stopped for 1.11 to 1.19 s (bound 0.7 s) and came
    in a burst after it, and with a gripper cr3b's register poll stopped for 1.09 s."""
    _run_scene(pairs, GRIPPER_SILENT, scene)


@pytest.mark.parametrize("scene", [JOG, "drag"])
def test_row_7_the_idle_timer_disables_cr3_and_leaves_cr3b_untouched(
    pairs: _Pairs, scene: str
) -> None:
    """Row 7, the two scenes that can be built: the attendance clock is one for the server
    (session.md 4 and 9), so cr3 cannot be unattended while cr3b is attended; with nobody
    attending, the idle timer disables cr3 (enabled and idle) and leaves cr3b alone while it
    jogs or is in drag mode of ours (states the timer never disables from). cr3b idle or holding
    an object would rightly be disabled too, so those two scenes are not tests of isolation."""
    _run_scene(pairs, IDLE_TIMER, scene)


@pytest.mark.parametrize("scene", SCENE_PARAMS)
def test_row_8_a_take_over_of_cr3_by_a_third_client(pairs: _Pairs, scene: str) -> None:
    """Row 8 (session.md 5), through the web layer: client 1 holds cr3 (jogging), client 2
    holds cr3b; a third client takes cr3 over (halt first, then the lock passes); client 2 keeps
    cr3b's lock and cr3b is untouched."""
    _run_scene(pairs, TAKE_OVER, scene)


@pytest.mark.parametrize("scene", SCENE_PARAMS)
@pytest.mark.parametrize("passed", [0, 1])
def test_row_9_a_phase_locked_cr3_beside_a_cr3b_with_every_phase(
    pairs: _Pairs, passed: int, scene: str
) -> None:
    """Row 9: cr3 is a robot that is not simulated (the fake robot passed as a real one) with
    `passed` in its phase-lock record; cr3b is simulated (every phase). Every command of a
    capability still locked at that level (session.md 8.2) is refused `phase_locked` on cr3 and
    nothing but the read-only queries reaches it; cr3b is untouched."""
    _run_scene(pairs, _phase_locked_event(passed), scene)


def test_row_9_no_command_of_cr3b_is_phase_locked_beside_a_phase_locked_cr3(
    pairs: _Pairs,
) -> None:
    """Row 9, the other half: with cr3 at "Phase 0 passed", no Phase 2 to 4 command of cr3b is
    refused `phase_locked`, and cr3 stays locked."""
    pair = pairs.make(simulated=frozenset({CR3B}), before_start=_phase_lock(0))
    answers = []
    for kind, params in _locked_commands(0):
        result = pair.cr3b.submit(kind, **params)
        answers.append((kind.value, result.accepted, result.code))
    assert not [a for a in answers if a[2] == "phase_locked"], answers
    statuses = {s.capability: s for s in pair.cr3.core.capability_statuses()}
    assert statuses[Capability.POWER].reason == "phase_locked"


@pytest.mark.parametrize("scene", SCENE_PARAMS)
@pytest.mark.parametrize("event", [NO_LIMITS, CALIBRATION_REFUSED], ids=_ids)
def test_row_10_cr3s_motion_unavailable_with_its_reason(
    pairs: _Pairs, event: _Event, scene: str
) -> None:
    """Row 10: cr3 has no joint limits configured, or (not simulated, Phase 3 passed) its
    calibration is inconsistent at the configured cap and refused (motion.md 16): cr3's jog is
    unavailable with that reason and refused with it, nothing reaches its motion port; cr3b,
    beside it, is untouched."""
    _run_scene(pairs, event, scene)


@pytest.mark.parametrize("scene", SCENES)
@pytest.mark.serial  # d: kills a fake robot process
def test_row_11_the_fake_robot_process_of_cr3_is_killed(pairs: _Pairs, scene: str) -> None:
    """Row 11: cr3's fake robot runs in its own process and is killed during a jog of cr3; cr3
    reads `disconnected`, and when the process returns on the same ports cr3 reconnects; cr3b is
    untouched throughout."""
    _run_scene(pairs, KILLED, scene)


# Row 12. session.md 10.1: step 4 begins when steps 2 and 3 have both ended, and step 3 waits up
# to DRAG_STOP_BUDGET_S for drag mode to end; a robot whose drag mode did not end is given until
# 3.5 s after the request, and the others are not delayed by it (ruling 129(k)). Ruling 126(b)
# measured "a second robot disabled at 0.50 s".
EXIT_EXPECTED = {
    "idle": ["disablerobot"],
    "jog": ["disablerobot"],
    "drag": ["stopdrag", "disablerobot"],
    "grip": ["disablerobot", "modbusclose"],
}


@pytest.mark.parametrize("scene", SCENES)
@pytest.mark.serial  # a: cr3b disabled within 0.6 s of the shutdown request
def test_row_12_a_stop_drag_of_cr3_never_answered_at_shutdown(pairs: _Pairs, scene: str) -> None:
    """Row 12: cr3 in drag mode of ours, its controller never answering `StopDrag()`; the server
    shuts down. cr3b, in each scene, gets exactly its own exit (its `StopDrag()` at once in drag
    mode, one `DisableRobot()`, one `ModbusClose` with a gripper, no register write), is disabled
    when step 3's 0.5 s has run out (within its tolerance of 0.1 s), and is never latched; cr3
    latches `drag_stop_failed`.

    Proven by breaking the product: step 4 of the shutdown disabling one robot after the other
    (`_disable_all` joining each worker before it starts the next) made all four scenes fail:
    cr3b's `DisableRobot()` arrived at 3.49 s, after cr3's lengthened step 4 (bound 0.6 s)."""
    pair = pairs.make()
    _cr3_in_drag_ignoring_stop_drag(pair)
    pair.cr3.fake.faults.stop_drag_ignored = False
    pair.cr3.fake.faults.silent_commands = frozenset({"stopdrag"})
    _enter_scene(pair, scene)
    fake = pair.cr3b.fake
    writes_before = fake.snapshot().gripper_writes_total
    exit_ = shut_down(pair.server)
    pair.cr3b.stop_heartbeats()
    sent = [r for r in commands(fake, exit_.t_request_ns) if r.name != "getholdregs"]
    timeline_b = [(r.name, round(exit_.at_s(r.time_ns), 3)) for r in sent]
    assert names(sent) == EXIT_EXPECTED[scene], timeline_b
    disable = first(fake, "disablerobot", exit_.t_request_ns)
    assert exit_.at_s(disable.time_ns) <= DRAG_STOP_BUDGET_S + STEP_TOL_S, timeline_b
    if scene == "drag":
        stop_drag = first(fake, "stopdrag", exit_.t_request_ns)
        assert exit_.at_s(stop_drag.time_ns) <= 0.1, timeline_b
    snap = fake.snapshot()
    assert (snap.enabled, snap.dragging) == (False, False), snap
    assert snap.gripper_writes_total == writes_before
    assert pair.latched_events(CR3B, exit_.t_request_ns) == []
    causes = [e.data["cause"] for e in pair.latched_events(CR3, exit_.t_request_ns)]
    assert causes[:1] == ["drag_stop_failed"], causes
