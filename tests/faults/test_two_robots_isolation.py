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

import socket
import threading
import time
from collections.abc import Callable, Iterator, Mapping, Sequence
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from backend.api.app import create_app
from backend.api.runtime import RuntimeOptions, ServerRuntime
from backend.core.events import Event
from backend.core.snapshot import LinkState, StopPhase
from backend.core.state_machine import CommandKind, RobotState
from backend.sim import FakeRobot, FakeRobotConfig, TcpModeFault
from backend.sim.records import ReceivedCommand
from tests.conftest import FakeRobotFactory
from tests.coreutil import config_document, make_config, robot_entry
from tests.dragutil import Attendance, DragRig
from tests.motionrig import LIMITS_DEG, parse_servoj
from tests.serverutil import ServerRig, stop_server
from tests.shutdownutil import connect_gripper, hold_object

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
    return [entry for entry in (cr3_entry, cr3b_entry)]


def _build_server(
    tmp_path: Path,
    entries: list[dict[str, Any]],
    fakes: Sequence[FakeRobot],
    *,
    simulated: frozenset[str] = frozenset({CR3, CR3B}),
    document_extra: Mapping[str, Any] | None = None,
    server_update: Mapping[str, Any] | None = None,
    before_start: Callable[[Path], None] | None = None,
) -> ServerRig:
    """A `ServerRuntime` (no web server) on the robots of `entries`, both links up."""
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
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        port = int(probe.getsockname()[1])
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
    wait_cr3: bool = True,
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
    )
    pair = _Pair(server, _unit_rig(server, CR3, cr3_fake), _unit_rig(server, CR3B, cr3b_fake))
    pair.start_attendance()
    for rig in (pair.cr3, pair.cr3b) if wait_cr3 else (pair.cr3b,):
        _wait(
            lambda r=rig: r.snap().dashboard.state is LinkState.UP
            and r.snap().state is not RobotState.DISCONNECTED,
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
        self._lock = threading.Lock()
        self._n = 0

    def make(self, **kwargs: Any) -> _Pair:
        with self._lock:
            self._n += 1
            folder = self.tmp_path / f"pair{self._n}"
        pair = _pair(folder, self.factory, **kwargs)
        with self._lock:
            self.made.append(pair)
        return pair

    def close(self) -> None:
        for pair in self.made:
            pair.close()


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
    return [(b - a) / 1e9 for a, b in zip(marks, marks[1:], strict=False)]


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
            + str([(r.text, round((r.time_ns - start_ns) / 1e9, 3)) for r in seen if (r.port, r.name) in set(extra)][:8])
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
        found.append(f"cr3b's session epoch changed: {window.epoch} -> {snap.control.session_epoch}")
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


# -- one event on cr3, judged on cr3b in each scene -----------------------------------------------


@dataclass(frozen=True)
class _Event:
    """An event on cr3 (one case of a row of testing.md 7.3)."""

    name: str
    prepare: Callable[[_Pair], None]  # cr3 before the event
    make: Callable[[_Pair], None]  # the event itself
    done: Callable[[_Pair, int], bool]  # cr3 has gone through it (given the event's start)
    check: Callable[[_Pair, int], None]  # proof, on cr3, that the event happened
    min_window_s: float = 1.0
    timeout_s: float = 8.0
    pair_kwargs: Mapping[str, Any] = field(default_factory=dict)


def _run_scene(pairs: _Pairs, event: _Event, scene: str) -> list[str]:
    """Build a pair, put cr3b in `scene` and cr3 in place, take the baseline, make the event,
    judge cr3b. Returns the findings (empty: untouched)."""
    pair = pairs.make(**event.pair_kwargs)
    _enter_scene(pair, scene)
    event.prepare(pair)
    window = _baseline(pair)
    start_ns = time.perf_counter_ns()
    event.make(pair)
    min_end_s = time.perf_counter() + event.min_window_s / 2
    _sleep_until(min_end_s)
    window.probe_in_window = _probe(pair)
    _sleep_until(time.perf_counter() + event.min_window_s / 2)
    _wait(lambda: event.done(pair, start_ns), event.timeout_s, f"cr3 through {event.name}")
    window.end_ns = time.perf_counter_ns()
    event.check(pair, start_ns)
    found = [f"[{scene}] {text}" for text in _judge_untouched(pair, window)]
    if not found:
        _controls_work(pair)
    return found


def _run_event(pairs: _Pairs, event: _Event, scenes: Sequence[str]) -> None:
    """The scenes of one event: one at a time when only one, else at the same time."""
    if len(scenes) == 1:
        found = _run_scene(pairs, event, scenes[0])
    else:
        with ThreadPoolExecutor(len(scenes), thread_name_prefix="test-scene") as pool:
            futures = [pool.submit(_run_scene, pairs, event, scene) for scene in scenes]
            found = [text for future in futures for text in future.result()]
    assert not found, f"{event.name}: cr3b was touched:\n" + "\n".join(found)


# -- what happens to cr3 ---------------------------------------------------------------------------


def _cr3_jogging(pair: _Pair) -> None:
    pair.cr3.enable()
    _, result = pair.cr3.jog(1, 1)
    assert result.accepted, result
    pair.cr3.wait_fake_moving(1)


def _cr3_enabled(pair: _Pair) -> None:
    pair.cr3.enable()


def _cr3_stop_at_rest(pair: _Pair, start_ns: int) -> bool:
    stop = pair.cr3.snap().control.stop
    ended = [
        e
        for e in pair.events(CR3, start_ns)
        if e.kind == "stop" and e.data.get("what") == "at_rest"
    ]
    return stop.latched and stop.phase is StopPhase.AT_REST and bool(ended)


def _cr3_latched(pair: _Pair, start_ns: int) -> None:
    latched = pair.latched_events(CR3, start_ns)
    assert latched, "the event did not latch cr3"


def _cr3_links_up(pair: _Pair) -> bool:
    snap = pair.cr3.snap()
    return snap.dashboard.state is LinkState.UP and snap.feedback_link.state is LinkState.UP


def _drop(port: str) -> Callable[[_Pair], None]:
    return lambda pair: pair.cr3.fake.drop_connections(port)


def _set_fault(attribute: str, value: object) -> Callable[[_Pair], None]:
    return lambda pair: setattr(pair.cr3.fake.faults, attribute, value)


ALARM = _Event(
    "alarm",
    _cr3_jogging,
    lambda pair: pair.cr3.fake.set_alarms(controller=[22]),
    lambda pair, t: _cr3_stop_at_rest(pair, t) and pair.cr3.snap().state is RobotState.ERROR,
    _cr3_latched,
)
ESTOP = _Event(
    "estop",
    _cr3_jogging,
    lambda pair: pair.cr3.fake.press_estop(),
    lambda pair, t: _cr3_stop_at_rest(pair, t)
    and pair.cr3.snap().state in (RobotState.POWERED_OFF, RobotState.ERROR),
    _cr3_latched,
)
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
    lambda pair, t: _cr3_stop_at_rest(pair, t),
    _cr3_latched,
)


def _not_tcp(pair: _Pair) -> None:
    pair.cr3.fake.faults.tcp_mode = TcpModeFault.CLOSE_ON_CONNECT
    pair.cr3.fake.drop_connections("dashboard")


NOT_TCP = _Event(
    "not_in_tcp_mode",
    _cr3_jogging,
    _not_tcp,
    lambda pair, t: pair.cr3.snap().state is RobotState.NOT_IN_TCP_MODE,
    _cr3_latched,
    min_window_s=1.5,
)
WRONG_TYPE = _Event(
    "wrong_robot_type",
    _cr3_jogging,
    _set_fault("feedback_field_overrides", {"robot_type": 5}),
    lambda pair, t: pair.cr3.snap().state is RobotState.WRONG_ROBOT
    and _cr3_stop_at_rest(pair, t),
    _cr3_latched,
)
ROW_1 = (ALARM, ESTOP)
ROW_2 = (FEEDBACK_LOST, DASHBOARD_LOST, MOTION_LOST, NOT_TCP, WRONG_TYPE)


@pytest.mark.serial  # a: cr3b's ServoJ arrivals no more than 45 ms apart
@pytest.mark.parametrize("event", [*ROW_1, *ROW_2], ids=lambda e: e.name)
def test_rows_1_2_cr3b_jogging(pairs: _Pairs, event: _Event) -> None:
    """Rows 1 and 2, cr3b jogging."""
    _run_event(pairs, event, ["jog"])


@pytest.mark.serial  # c: six fake robots and six cores in real time at once (three scenes)
@pytest.mark.parametrize("event", [*ROW_1, *ROW_2], ids=lambda e: e.name)
def test_rows_1_2_cr3b_idle_drag_grip(pairs: _Pairs, event: _Event) -> None:
    """Rows 1 and 2, cr3b idle, in drag mode and holding an object."""
    _run_event(pairs, event, OTHER_SCENES)
