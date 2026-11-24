"""The Stop latch exists only where the dashboard has command (BOARD.md ruling 167; T7.16d).

Written from the specification only: `core.md` 3.1 (the latch belongs to `power`), 6.2, 7.1,
7.3 (`stop` is accepted on every robot and has an effect only with `power`), 7.4 (the server
never clears a latch by itself), 7.6 (the two wordings of the drag message); `motion.md` 12 (no
sequence without `power`; the rungs at 1.5, 2.5 and 4.0 s); `session.md` 5 (the take-over
refusal's two wordings) and 8.2 (what each level unlocks; Stop belongs to `power`); `api.md` 5.4
(the answer of `POST /stop` per robot) and 8; `gripper.md` 11.4; `protocol.md` 4.1 (the seven
read-only queries); rulings 167, 168 and 170.

Black box (M7 section 2): a real `ServerRuntime` on fake robots that are NOT simulated (the fake
robot on localhost passed to the runtime as a real robot, with the level written to the
phase-lock file before the start, as `backend/tools/phase.py` would have written it), served by
uvicorn for the control tabs; read through the API, the core's public snapshot, the event bus
and each fake robot's own record of what it received.

Scenes (ruling 167(e)): the arm at rest and disabled (`rest`), enabled from outside
(`enabled`), moved from outside by the fake robot's demo motion (`moved`), in drag mode from
outside (`drag`), and with a controller alarm (`alarm`).

Batches (`testing.md` 2.4, method 1): the scenes of one level whose cost is waiting run up to
four at a time, each on its own fake robot and server, in the first test that needs them; every
other test of the batch reads its own result. Only the tests that assert a bound in seconds are
`serial`.

The breaks that prove these tests are named in the tests' docstrings and catalogued as B200 (the
latch put back for a robot without `power`), B201 (the drag message's condition made always true)
and B202 (the answer's `latched` hard-coded true).
"""

from __future__ import annotations

import socket
import threading
import time
from collections.abc import Callable, Mapping, Sequence
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import pytest
import uvicorn

from backend.api.app import create_app
from backend.api.middleware import WS_MAX_FRAME_BYTES
from backend.api.runtime import RuntimeOptions, ServerRuntime
from backend.session.phase_lock import PhaseRecord, write_phase_lock
from backend.sim import FakeRobot
from tests.coreutil import config_document, make_config, robot_entry
from tests.integration.test_api_drag import LiveTab
from tests.motionutil import WIDE_LIMITS
from tests.serverutil import ServerRig, request, stop_server
from tests.support import wait_until
from tests.wsmotion import server_fake

CR3 = "cr3"
CR3B = "cr3b"
CLIENT = "tab-t716d"
OTHER_CLIENT = "tab-t716d-other"

# protocol.md 4.1: the whole allow-list of read-only queries. Anything else fails.
READ_ONLY = frozenset(
    {
        "robotmode",
        "getangle",
        "getpose",
        "geterrorid",
        "positivesolution",
        "inversesolution",
        "getterminal485",
    }
)
SCENES = ("rest", "enabled", "moved", "drag", "alarm")
LOCKED_LEVELS: tuple[int | None, ...] = (None, 0)
SAMPLE_S = 5.0  # ruling 167(e): "never latched in 5 s"
SAMPLE_PERIOD_S = 0.005

# motion.md 12, for an operator latch; M6 19.7's rung tolerance, as the Stop tests use it.
STOP_PLANNED_TIMEOUT_S = 1.5
OPERATOR_RESET_DUE_S = 1.5
OPERATOR_DISABLE_DUE_S = 2.5
OPERATOR_ESTOP_DUE_S = 4.0
RUNG_TOL_S = 0.1

# core.md 7.6
DRAG_STOP_WORDS = (
    "The arm is in drag mode that this dashboard session did not start. "
    "Press Stop to turn drag mode off."
)
DRAG_AT_ROBOT_WORDS = (
    "The arm is in drag mode that this dashboard session did not start. "
    "Turn drag mode off at the robot."
)
STATE_MESSAGES = {
    "disabled": "The arm is disabled; its brakes are on.",
    "enabled_unclaimed": (
        "The arm is enabled, but not by this dashboard session. Press Enable before moving it."
    ),
    "error": "The robot has 1 alarm(s). See the alarm list.",
    "stop_latched": "Stopped. Press Clear Stop to allow motion again.",
}
EXTERNAL_PREFIX = "Something other than this dashboard is controlling the robot (robot mode: "
EXTERNAL_SUFFIX = "). The dashboard is read-only."
LATCHED_EXTERNAL_DRAG = (
    "Something other than this dashboard changed the robot (drag started during session). "
    "The dashboard is read-only until you acknowledge this and enable again."
)
# session.md 5, the two wordings of the take-over refusal in drag mode
TAKE_OVER_STOP_WORDS = "drag mode is on: end it in the tab that has control, or press Stop"
TAKE_OVER_AT_ROBOT_WORDS = "drag mode is on: turn it off at the robot"

# The state each scene shows before any Stop, at a level that connects (core.md 7.2).
SCENE_STATE: Mapping[str, tuple[str, str | None]] = {
    "rest": ("disabled", None),
    "enabled": ("enabled_unclaimed", None),
    "moved": ("external_control", "moved_elsewhere"),
    "drag": ("external_control", "drag_started_elsewhere"),
    "alarm": ("error", None),
}
# The state right after a latch at "Phase 1 passed" (core.md 7.1: STOP_LATCHED only where the
# robot would otherwise be usable; D3 and D7 come before D9, D9 before D10 and D12).
LATCHED_STATE = {
    "rest": "disabled",
    "enabled": "stop_latched",
    "moved": "stop_latched",
    "drag": "stop_latched",
    "alarm": "error",
}


# -- the rig ---------------------------------------------------------------------------------------


@dataclass(frozen=True)
class Robot:
    """One configured robot: its id, its level in the phase-lock file (None: no record), and
    whether the runtime treats its fake as simulated (then it has no record, session.md 8.3)."""

    robot_id: str
    passed: int | None = None
    simulated: bool = False
    limits: bool = True  # joint limits configured


@dataclass
class Server:
    rig: ServerRig
    fakes: dict[str, FakeRobot]
    tabs: list[LiveTab] = field(default_factory=list)

    def snap(self, robot_id: str = CR3) -> Any:
        return self.rig.runtime.registry.snapshot(robot_id)

    def events(self, robot_id: str, kind: str | None = None, after_ns: int = 0) -> list[Any]:
        events, _ = self.rig.runtime.registry.events.since(0, limit=100000)
        return [
            e
            for e in events
            if e.robot_id == robot_id and (kind is None or e.kind == kind) and e.t_ns >= after_ns
        ]

    def tab(self, client_id: str) -> LiveTab:
        tab = LiveTab(self.rig, client_id)
        self.tabs.append(tab)
        return tab

    def close(self) -> None:
        for tab in self.tabs:
            tab.close()
        stop_server(self.rig)


def build(folder: Path, robots: Sequence[Robot]) -> Server:
    """Start one fake robot per entry and a served runtime on them. Links are NOT waited for:
    a robot with no phase passed is never connected (session.md 8.2)."""
    fakes: dict[str, FakeRobot] = {}
    entries = []
    for robot in robots:
        fake = FakeRobot(server_fake(WIDE_LIMITS))
        fake.start()
        fakes[robot.robot_id] = fake
        entries.append(
            robot_entry(
                robot.robot_id,
                "127.0.0.1",
                address={
                    "dashboard_port": fake.dashboard_port,
                    "motion_port": fake.motion_port,
                    "feedback_port": fake.feedback_port,
                },
                alarm_refresh_s=0.5,
                joint_limits_deg=[list(pair) for pair in WIDE_LIMITS] if robot.limits else None,
            )
        )
    config_dir = folder / "cfg"
    config = make_config(config_dir, config_document(robots=entries))
    data_dir = folder / "data"
    data_dir.mkdir(parents=True, exist_ok=True)
    records = [
        PhaseRecord(r.robot_id, "127.0.0.1", r.passed, ())
        for r in robots
        if not r.simulated and r.passed is not None
    ]
    if records:
        write_phase_lock(data_dir, records)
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
            simulated=frozenset(r.robot_id for r in robots if r.simulated),
            sim_processes={},
            ui_dir=None,
        )
    )
    runtime.start()
    ids = [r.robot_id for r in robots]
    rig = ServerRig(runtime, create_app(runtime), port, list(fakes.values()), data_dir, ids)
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
    rig.uvicorn_server = server
    rig.thread = thread
    try:
        wait_until(lambda: server.started, 10.0, "uvicorn started")
    except AssertionError:
        stop_server(rig)
        raise
    return Server(rig, fakes)


def wait_connected(server: Server, robot_id: str = CR3) -> None:
    wait_until(
        lambda: (
            server.snap(robot_id).dashboard.state.value == "up"
            and server.snap(robot_id).state.value != "disconnected"
        ),
        10.0,
        f"{robot_id} connected",
    )


def enter_scene(fake: FakeRobot, scene: str) -> None:
    """Change the arm from outside, as the pendant or another program would."""
    if scene in ("enabled", "moved", "drag"):
        fake.set_power(powered=True, enabled=True)
    if scene == "moved":
        fake.set_demo_motion(True)
    if scene == "drag":
        fake.set_dragging(True)
    if scene == "alarm":
        fake.set_alarms(controller=[22])


def wait_scene(server: Server, scene: str, passed: int | None, robot_id: str = CR3) -> None:
    """Wait until the state is the scene's, then for it to hold 0.5 s."""
    if passed is None:
        want: tuple[str, str | None] = ("disconnected", "phase_locked")
    else:
        want = SCENE_STATE[scene]

    def now() -> tuple[str, str | None]:
        snap = server.snap(robot_id)
        return snap.state.value, snap.reason

    wait_until(lambda: now() == want, 8.0, f"{robot_id} in scene {scene}: {want}")
    deadline = time.perf_counter() + 0.5
    while time.perf_counter() < deadline:
        assert now() == want, f"{robot_id} left scene {scene}: {now()}"
        time.sleep(0.02)


def capabilities(server: Server, robot_id: str) -> dict[str, dict[str, Any]]:
    body = request(server.rig, "GET", f"/robots/{robot_id}").json()
    return {c["name"]: c for c in body["capabilities"]}


def power_available(server: Server, robot_id: str) -> bool:
    return bool(capabilities(server, robot_id)["power"]["available"])


def post_stop(server: Server, client_id: str = CLIENT) -> Any:
    return request(server.rig, "POST", "/stop", client_id=client_id, json={"reason": "T7.16d"})


def clear_stop(server: Server, client_id: str = CLIENT, robot_id: str = CR3) -> Any:
    return request(server.rig, "POST", f"/robots/{robot_id}/clear-stop", client_id=client_id)


# -- sampling --------------------------------------------------------------------------------------


@dataclass(frozen=True)
class Sample:
    t_s: float
    latched: bool
    phase: str | None
    cause: str | None
    state: str
    reason: str | None
    message: str


def sample(server: Server, robot_id: str, t0_ns: int) -> Sample:
    snap = server.snap(robot_id)
    stop = snap.control.stop
    return Sample(
        round((time.perf_counter_ns() - t0_ns) / 1e9, 4),
        bool(stop.latched),
        None if stop.phase is None else stop.phase.value,
        stop.cause,
        snap.state.value,
        snap.reason,
        snap.message,
    )


def watch(
    server: Server,
    robot_ids: Sequence[str],
    t0_ns: int,
    seconds: float,
    until: Callable[[], bool] | None = None,
) -> dict[str, list[Sample]]:
    """Every robot's snapshot every 5 ms for `seconds` (or until `until()`)."""
    out: dict[str, list[Sample]] = {rid: [] for rid in robot_ids}
    deadline = time.perf_counter() + seconds
    next_s = time.perf_counter()
    while time.perf_counter() < deadline:
        for rid in robot_ids:
            out[rid].append(sample(server, rid, t0_ns))
        if until is not None and until():
            break
        next_s += SAMPLE_PERIOD_S
        while (left := next_s - time.perf_counter()) > 0:
            time.sleep(left)
    return out


def changes(samples: Sequence[Sample]) -> list[Sample]:
    """Only the samples that differ from the one before (for failure messages)."""
    out: list[Sample] = []
    for s in samples:
        if not out or (s.latched, s.phase, s.state, s.reason, s.message) != (
            out[-1].latched,
            out[-1].phase,
            out[-1].state,
            out[-1].reason,
            out[-1].message,
        ):
            out.append(s)
    return out


def check_invariant(samples: Sequence[Sample], has_power: bool, robot_id: str) -> None:
    """Ruling 167(a): a latched Stop implies `power` available."""
    if has_power:
        return
    latched = [s for s in samples if s.latched]
    assert not latched, f"{robot_id} without power shows a latch: {latched[:3]}"


def changing(fake: FakeRobot, after_ns: int = 0) -> list[tuple[str, str]]:
    """Everything the fake robot received that is not a read-only query of protocol.md 4.1."""
    return [
        (r.port, r.text)
        for r in fake.received()
        if r.time_ns >= after_ns and (r.port != "dashboard" or r.name not in READ_ONLY)
    ]


def arrivals(fake: FakeRobot, name: str, t0_ns: int) -> list[float]:
    return [(r.time_ns - t0_ns) / 1e9 for r in fake.received() if r.name == name]


# -- (a) the levels without power: a batch of ten scenes ------------------------------------------


@dataclass
class LockedResult:
    level: int | None
    scene: str
    before: Sample | None = None
    power: dict[str, Any] = field(default_factory=dict)
    stop_status: int = 0
    stop_body: Any = None
    samples: list[Sample] = field(default_factory=list)
    stop_events: list[Any] = field(default_factory=list)
    changing: list[tuple[str, str]] = field(default_factory=list)
    connections_total: dict[str, int] = field(default_factory=dict)
    clear_status: int = 0
    clear_body: Any = None
    latched_after_clear: bool = False
    route_stop: Any = None
    route_state: tuple[str, str] = ("", "")
    error: BaseException | None = None


def run_locked(folder: Path, level: int | None, scene: str) -> LockedResult:
    result = LockedResult(level, scene)
    server = build(folder, [Robot(CR3, level)])
    try:
        fake = server.fakes[CR3]
        if level is not None:
            wait_connected(server)
        enter_scene(fake, scene)
        wait_scene(server, scene, level)
        result.power = capabilities(server, CR3)["power"]
        t0_ns = time.perf_counter_ns()
        result.before = sample(server, CR3, t0_ns)
        response = post_stop(server)
        result.stop_status = response.status_code
        result.stop_body = response.json()
        result.samples = watch(server, [CR3], t0_ns, SAMPLE_S)[CR3]
        result.stop_events = server.events(CR3, "stop")
        result.changing = changing(fake)
        result.connections_total = dict(fake.snapshot().connections_total)
        response = clear_stop(server)
        result.clear_status = response.status_code
        result.clear_body = response.json()
        time.sleep(0.2)
        result.latched_after_clear = bool(server.snap().control.stop.latched)
        body = request(server.rig, "GET", f"/robots/{CR3}/state").json()
        result.route_stop = body["control"]["stop"]
        result.route_state = (body["state"], body["message"])
        result.changing = changing(fake)
        if scene == "moved":
            fake.set_demo_motion(False)
    except BaseException as error:  # noqa: BLE001 - reported by the test that reads it
        result.error = error
    finally:
        server.close()
    return result


def run_batch(jobs: Sequence[Callable[[], Any]]) -> list[Any]:
    """At most four scenes at a time (testing.md 2.4, method 1)."""
    with ThreadPoolExecutor(max_workers=4) as pool:
        return [f.result() for f in [pool.submit(job) for job in jobs]]


@pytest.fixture(scope="module")
def locked_results(
    tmp_path_factory: pytest.TempPathFactory,
) -> dict[tuple[int | None, str], LockedResult]:
    base = tmp_path_factory.mktemp("locked")
    keys = [(level, scene) for level in LOCKED_LEVELS for scene in SCENES]
    results = run_batch(
        [
            lambda level=level, scene=scene: run_locked(base / f"{level}-{scene}", level, scene)
            for level, scene in keys
        ]
    )
    return dict(zip(keys, results, strict=True))


@pytest.mark.parametrize("scene", SCENES)
@pytest.mark.parametrize("level", LOCKED_LEVELS, ids=["no_phase", "phase_0"])
def test_without_power_stop_is_answered_and_changes_nothing(
    locked_results: dict[tuple[int | None, str], LockedResult], level: int | None, scene: str
) -> None:
    """Ruling 167(a), `core.md` 3.1 and 7.3, `api.md` 5.4, `session.md` 8.2: at no phase passed
    and at "Phase 0 passed", in every scene, `POST /stop` answers 200 with the robot
    `latched: false`, `sent_to_robot: false` and the state it had; for 5 s the latch is never
    set, no Stop phase is ever entered (so the E-stop instruction's `estop_required` never
    comes), no `stop` event is published, the state, its reason and its message stay what they
    were (the moved arm stays `external_control` with its own message, not hidden under
    "Stopped"); the fake robot received only read-only queries (none at all with no phase
    passed: the server does not connect); Clear Stop answers `phase_locked` for `power`.

    Proven by breaking the product: the latch put back for a robot without `power` (the early
    return of the Stop without `power` removed in `RobotCore._stop_locked`) fails every case here
    (B200); `latched` of the answer hard-coded true fails every case here (B202)."""
    result = locked_results[(level, scene)]
    if result.error is not None:
        raise result.error
    assert result.before is not None
    # the scene as the specification names it
    if level is None:
        assert (result.before.state, result.before.reason) == ("disconnected", "phase_locked")
    else:
        assert (result.before.state, result.before.reason) == SCENE_STATE[scene]
        if scene == "moved":
            assert result.before.message.startswith(EXTERNAL_PREFIX), result.before
            assert result.before.message.endswith(EXTERNAL_SUFFIX), result.before
        elif scene == "drag":
            assert result.before.message == DRAG_AT_ROBOT_WORDS
        else:
            assert result.before.message == STATE_MESSAGES[result.before.state]
    assert (result.power["available"], result.power["reason"]) == (False, "phase_locked")
    # the answer (api.md 5.4, first row)
    assert result.stop_status == 200, result.stop_body
    assert result.stop_body == {
        "robots": [
            {
                "robot_id": CR3,
                "latched": False,
                "state": result.before.state,
                "sent_to_robot": False,
            }
        ]
    }
    # 5 s of nothing
    assert result.samples, "no sample"
    assert result.samples[-1].t_s >= SAMPLE_S - 0.1
    check_invariant(result.samples, has_power=False, robot_id=CR3)
    assert [s for s in result.samples if s.phase is not None] == [], changes(result.samples)
    moved = [
        s
        for s in result.samples
        if (s.state, s.reason, s.message)
        != (result.before.state, result.before.reason, result.before.message)
    ]
    assert moved == [], changes(result.samples)
    assert result.stop_events == [], [(e.data, e.message) for e in result.stop_events]
    # only read-only queries reached the robot, the whole time
    assert result.changing == [], result.changing
    assert result.connections_total.get("motion", 0) == 0
    if level is None:
        assert result.connections_total == {"dashboard": 0, "motion": 0, "feedback": 0}
    # Clear Stop (session.md 5 and 8.2: power locked, no lock, refused with its reason)
    assert result.clear_status == 403, result.clear_body
    assert result.clear_body["error"]["code"] == "phase_locked", result.clear_body
    assert result.clear_body["error"]["details"] == {
        "capability": "power",
        "passed": level,
        "needs_passed": 1,
    }
    assert result.latched_after_clear is False
    assert result.route_stop["latched"] is False
    assert result.route_stop["phase"] is None
    assert result.route_state == (result.before.state, result.before.message)


# -- (b) "Phase 1 passed": the latch and its sequence --------------------------------------------


@dataclass
class PoweredResult:
    scene: str
    before: Sample | None = None
    stop_status: int = 0
    stop_body: Any = None
    samples: list[Sample] = field(default_factory=list)
    commands: list[tuple[str, str]] = field(default_factory=list)
    stop_events: list[Any] = field(default_factory=list)
    clears: list[tuple[int, Any]] = field(default_factory=list)
    after_clear: Sample | None = None
    error: BaseException | None = None


def hold_control(server: Server, robot_id: str = CR3) -> LiveTab:
    """The first tab's hello gets every free lock (session.md 5)."""
    tab = server.tab(CLIENT)
    wait_until(lambda: tab.holds(robot_id), 4.0, f"the tab holds {robot_id}")
    return tab


def run_powered_at_rest(folder: Path, scene: str) -> PoweredResult:
    """A scene at "Phase 1 passed" whose arm is still: the latch, its sequence (unarmed, at rest
    within a supervisor cycle), the commands up to Clear Stop, and Clear Stop by the holder."""
    result = PoweredResult(scene)
    server = build(folder, [Robot(CR3, 1)])
    try:
        fake = server.fakes[CR3]
        wait_connected(server)
        hold_control(server)
        enter_scene(fake, scene)
        wait_scene(server, scene, 1)
        t0_ns = time.perf_counter_ns()
        result.before = sample(server, CR3, t0_ns)
        response = post_stop(server)
        result.stop_status = response.status_code
        result.stop_body = response.json()
        result.samples = watch(
            server,
            [CR3],
            t0_ns,
            3.0,
            until=lambda: (
                server.snap().control.stop.phase is not None
                and server.snap().control.stop.phase.value == "at_rest"
            ),
        )[CR3]
        result.samples += watch(server, [CR3], t0_ns, 0.5)[CR3]  # it stays at rest
        result.commands = changing(fake)
        response = clear_stop(server)
        result.clears.append((response.status_code, response.json()))
        time.sleep(0.2)
        result.after_clear = sample(server, CR3, t0_ns)
        response = clear_stop(server)  # accepted once: a second finds no latch
        result.clears.append((response.status_code, response.json()))
        result.stop_events = server.events(CR3, "stop", t0_ns)
    except BaseException as error:  # noqa: BLE001 - reported by the test that reads it
        result.error = error
    finally:
        server.close()
    return result


AT_REST_SCENES = ("rest", "enabled", "drag", "alarm")


@pytest.fixture(scope="module")
def powered_results(tmp_path_factory: pytest.TempPathFactory) -> dict[str, PoweredResult]:
    base = tmp_path_factory.mktemp("powered")
    results = run_batch(
        [lambda scene=scene: run_powered_at_rest(base / scene, scene) for scene in AT_REST_SCENES]
    )
    return dict(zip(AT_REST_SCENES, results, strict=True))


@pytest.mark.parametrize("scene", AT_REST_SCENES)
def test_at_phase_1_stop_latches_and_clear_stop_by_the_holder_is_accepted_once_at_rest(
    powered_results: dict[str, PoweredResult], scene: str
) -> None:
    """Ruling 167(a), `api.md` 5.4 second row, `motion.md` 12, `core.md` 7.3 and 7.4: at "Phase 1
    passed" (`power` granted, `drag` not) a still arm is latched (`latched: true`,
    `sent_to_robot: true`), the unarmed sequence comes to rest without sending the robot
    anything (in drag mode from outside: no `StopDrag()`, there is no `drag` grant, `core.md`
    3.1), the state is the one of the derivation with the latch set, and Clear Stop by the lock
    holder is accepted once at rest; a second finds no latch. The latch is only ever cleared by
    that Clear Stop (one `cleared` event)."""
    result = powered_results[scene]
    if result.error is not None:
        raise result.error
    assert result.before is not None
    assert (result.before.state, result.before.reason) == SCENE_STATE[scene]
    assert result.stop_status == 200, result.stop_body
    assert result.stop_body == {
        "robots": [
            {"robot_id": CR3, "latched": True, "state": LATCHED_STATE[scene], "sent_to_robot": True}
        ]
    }
    first = result.samples[0]
    assert first.latched is True, changes(result.samples)
    assert first.cause == "operator", changes(result.samples)
    assert all(s.latched for s in result.samples), changes(result.samples)
    assert result.samples[-1].phase == "at_rest", changes(result.samples)
    assert not [s for s in result.samples if s.phase in ("reset_robot", "disable_robot")]
    assert not [s for s in result.samples if s.phase == "estop_required"]
    assert {s.state for s in result.samples} == {LATCHED_STATE[scene]}, changes(result.samples)
    if LATCHED_STATE[scene] == "stop_latched":
        assert {s.message for s in result.samples} == {STATE_MESSAGES["stop_latched"]}
    # nothing sent: an unarmed Stop of an arm at rest writes no command (api.md 5.4)
    assert result.commands == [], result.commands
    # Clear Stop by the holder, accepted once
    assert result.clears[0] == (202, {"accepted": True}), result.clears
    assert result.clears[1][0] == 409, result.clears
    assert result.clears[1][1]["error"]["code"] in ("not_latched", "state_refused"), result.clears
    assert result.after_clear is not None
    assert result.after_clear.latched is False
    assert (result.after_clear.state, result.after_clear.reason) == SCENE_STATE[scene]
    whats = [e.data.get("what") for e in result.stop_events]
    assert whats.count("latched") == 1, whats
    assert whats.count("cleared") == 1, whats
    assert whats.index("cleared") > whats.index("at_rest"), whats


@pytest.mark.serial  # a: ResetRobot() at 1.5 s, DisableRobot() at 2.5 s, the E-stop at 4.0 s
def test_at_phase_1_an_arm_moved_from_outside_runs_the_whole_sequence_on_time(
    tmp_path: Path,
) -> None:
    """Ruling 167(e), `motion.md` 12: at "Phase 1 passed", an arm that something else keeps
    moving is latched and the sequence escalates on the operator latch's schedule: one
    `ResetRobot()` at 1.5 s, one `DisableRobot()` at 2.5 s, the phase `estop_required` at 4.0 s
    (each within the suites' 0.1 s), nothing else; Clear Stop is refused while the arm still
    moves and is accepted by the holder once it is at rest. The latch is held all the while
    (the invariant holds: `power` is available)."""
    server = build(tmp_path, [Robot(CR3, 1)])
    try:
        fake = server.fakes[CR3]
        wait_connected(server)
        hold_control(server)
        enter_scene(fake, "moved")
        wait_scene(server, "moved", 1)
        assert power_available(server, CR3)
        fake.clear_received()
        t0_ns = time.perf_counter_ns()
        response = post_stop(server)
        assert response.status_code == 200, response.text
        assert response.json() == {
            "robots": [
                {"robot_id": CR3, "latched": True, "state": "stop_latched", "sent_to_robot": True}
            ]
        }
        samples = watch(server, [CR3], t0_ns, OPERATOR_ESTOP_DUE_S + 0.6)[CR3]
        check_invariant(samples, has_power=True, robot_id=CR3)
        assert all(s.latched for s in samples), changes(samples)
        estop = [s.t_s for s in samples if s.phase == "estop_required"]
        assert estop, changes(samples)
        assert abs(estop[0] - OPERATOR_ESTOP_DUE_S) <= RUNG_TOL_S, changes(samples)
        resets = arrivals(fake, "resetrobot", t0_ns)
        disables = arrivals(fake, "disablerobot", t0_ns)
        assert len(resets) == 1, resets
        assert len(disables) == 1, disables
        assert abs(resets[0] - OPERATOR_RESET_DUE_S) <= RUNG_TOL_S, resets
        assert abs(disables[0] - OPERATOR_DISABLE_DUE_S) <= RUNG_TOL_S, disables
        sent = changing(fake, t0_ns)
        assert sorted(text for _, text in sent) == ["DisableRobot()", "ResetRobot()"], sent
        # still moving: Clear Stop is refused (guard G2)
        response = clear_stop(server)
        assert response.status_code == 409, response.text
        assert response.json()["error"]["code"] == "stop_in_progress", response.text
        fake.set_demo_motion(False)
        wait_until(
            lambda: getattr(server.snap().control.stop.phase, "value", None) == "at_rest",
            5.0,
            "at rest once the arm is still",
        )
        assert server.snap().control.stop.latched is True  # the server never clears it itself
        response = clear_stop(server)
        assert (response.status_code, response.json()) == (202, {"accepted": True})
        wait_until(lambda: not server.snap().control.stop.latched, 1.0, "latch cleared")
        whats = [e.data.get("what") for e in server.events(CR3, "stop", t0_ns)]
        assert whats.count("latched") == 1, whats
        assert whats.count("cleared") == 1, whats
    finally:
        server.close()


# -- (c) two robots: one without power and moved from outside, one simulated and jogging -------


def enable_through_the_routes(server: Server, robot_id: str) -> None:
    rig = server.rig
    wait_until(
        lambda: request(rig, "GET", f"/robots/{robot_id}/state").json()["control"]["at_rest"],
        6.0,
        f"{robot_id} at rest",
    )
    response = request(
        rig,
        "POST",
        f"/robots/{robot_id}/confirmations",
        client_id=CLIENT,
        json={"action": "enable"},
    )
    assert response.status_code == 201, response.text
    token = response.json()["token"]
    response = request(
        rig,
        "POST",
        f"/robots/{robot_id}/enable",
        client_id=CLIENT,
        json={"confirm_token": token},
    )
    assert response.status_code == 202, response.text
    wait_until(lambda: server.snap(robot_id).state.value == "enabled_idle", 8.0, f"{robot_id} idle")


@pytest.mark.serial  # a: the second robot at rest within the planned stop's 1.5 s
def test_two_robots_stop_latches_only_the_one_with_power_and_leaves_the_other_alone(
    tmp_path: Path,
) -> None:
    """Ruling 167(a) and (e), `ui.md` 8.7, `api.md` 5.4: `cr3` not simulated at "Phase 0 passed"
    and moved from outside, `cr3b` simulated and jogging. One `POST /stop`: the answer lists
    both in configuration order with their own values; `cr3b` is latched, its jog ends by the
    Stop and it is at rest within the planned stop's time with no `ResetRobot()` or
    `DisableRobot()`; `cr3` is never latched in 5 s, never enters a Stop phase, is sent nothing
    but read-only queries, publishes no `stop` event, and stays `external_control` with its own
    message. Clear Stop of `cr3b` by its holder works.

    Proven by breaking the product: B200 (the latch put back for a robot without `power`) fails
    it at `cr3`'s latch; B202 (`latched` hard-coded true) at the answer."""
    server = build(tmp_path, [Robot(CR3, 0), Robot(CR3B, simulated=True)])
    try:
        wait_connected(server, CR3)
        wait_connected(server, CR3B)
        tab = hold_control(server, CR3B)
        assert not tab.holds(CR3)  # no lock without power (session.md 5)
        enable_through_the_routes(server, CR3B)
        wait_until(
            lambda: server.snap(CR3B).motion_link.state.value == "up", 6.0, "cr3b motion link"
        )
        enter_scene(server.fakes[CR3], "moved")
        wait_scene(server, "moved", 0, CR3)
        motion_id = tab.start_jog(1, -1, robot_id=CR3B)
        tab.wait_motion(motion_id, "started")
        beats = tab.heartbeats(motion_id, CR3B)
        wait_until(
            lambda: max(abs(v) for v in server.fakes[CR3B].snapshot().joint_speeds_deg_s) > 1.0,
            4.0,
            "cr3b moving",
        )
        assert server.snap(CR3B).state.value == "streaming"
        before = sample(server, CR3, time.perf_counter_ns())
        t0_ns = time.perf_counter_ns()
        response = post_stop(server, OTHER_CLIENT)
        assert response.status_code == 200, response.text
        assert response.json() == {
            "robots": [
                {
                    "robot_id": CR3,
                    "latched": False,
                    "state": "external_control",
                    "sent_to_robot": False,
                },
                {
                    "robot_id": CR3B,
                    "latched": True,
                    "state": "stop_latched",
                    "sent_to_robot": True,
                },
            ]
        }
        samples = watch(server, [CR3, CR3B], t0_ns, SAMPLE_S)
        beats.set()
        # cr3b: latched and at rest within the planned stop's time, nothing escalated
        rest = [s.t_s for s in samples[CR3B] if s.phase == "at_rest"]
        assert rest, changes(samples[CR3B])
        assert rest[0] <= STOP_PLANNED_TIMEOUT_S, changes(samples[CR3B])
        assert all(s.latched for s in samples[CR3B]), changes(samples[CR3B])
        assert not arrivals(server.fakes[CR3B], "resetrobot", t0_ns)
        assert not arrivals(server.fakes[CR3B], "disablerobot", t0_ns)
        ended = tab.wait_motion(motion_id, "ended")
        assert ended["end_reason"] == "stop", ended
        # cr3: untouched
        check_invariant(samples[CR3], has_power=False, robot_id=CR3)
        assert not [s for s in samples[CR3] if s.phase is not None], changes(samples[CR3])
        assert {(s.state, s.reason, s.message) for s in samples[CR3]} == {
            (before.state, before.reason, before.message)
        }, changes(samples[CR3])
        assert before.state == "external_control"
        assert before.message.startswith(EXTERNAL_PREFIX)
        assert changing(server.fakes[CR3]) == []
        assert server.fakes[CR3].snapshot().connections_total["motion"] == 0
        assert server.events(CR3, "stop") == []
        # Clear Stop of cr3b by its holder
        response = clear_stop(server, CLIENT, CR3B)
        assert (response.status_code, response.json()) == (202, {"accepted": True})
        wait_until(lambda: not server.snap(CR3B).control.stop.latched, 1.0, "cr3b cleared")
        response = clear_stop(server, CLIENT, CR3)
        assert response.status_code == 403
        assert response.json()["error"]["code"] == "phase_locked"
        server.fakes[CR3].set_demo_motion(False)
    finally:
        server.close()


# -- (e) the drag message and the take-over refusal, by the grant ---------------------------------

DRAG_LEVELS: tuple[tuple[str, Robot], ...] = (
    ("phase_0", Robot(CR3, 0)),
    ("phase_1", Robot(CR3, 1)),
    ("phase_2", Robot(CR3, 2)),
    ("phase_3", Robot(CR3, 3)),
    ("phase_3_no_limits", Robot(CR3, 3, limits=False)),
    ("simulated", Robot(CR3, simulated=True)),
)


@pytest.mark.parametrize(("label", "robot"), DRAG_LEVELS, ids=[d[0] for d in DRAG_LEVELS])
def test_drag_mode_from_outside_is_worded_by_the_grant_and_stop_ends_it_only_with_the_grant(
    tmp_path: Path, label: str, robot: Robot
) -> None:
    """Ruling 167(c), 168(a) and (b); `core.md` 7.6; `session.md` 5; `gripper.md` 11.4. Drag
    mode started outside the dashboard on an enabled arm. The message says "Press Stop to turn
    drag mode off." exactly where `power` and `drag` are both granted (at "Phase 3 passed" and on
    a simulated robot; at "Phase 3 passed" also without joint limits, where `drag` is granted
    and not available: the grant decides, ruling 168(a)) and "Turn drag mode off at the robot."
    everywhere else ("Phase 0, 1 and 2 passed"); the take-over refusal follows the same rule
    with its own two wordings (no lock at all without `power`); and Stop sends `StopDrag()`
    exactly where it is granted (nothing at all without `power`).

    Proven by breaking the product: the condition of the drag message made always true
    (`core.md` 7.6's "Press Stop" wording on every robot) fails the three locked levels (B201)."""
    server = build(tmp_path, [robot])
    try:
        fake = server.fakes[CR3]
        wait_connected(server)
        caps = capabilities(server, CR3)
        granted = caps["power"]["unlocked"] and caps["drag"]["unlocked"]
        assert granted == (label.startswith("phase_3") or label == "simulated"), caps
        holder = server.tab(CLIENT) if caps["power"]["available"] else None
        other = server.tab(OTHER_CLIENT)
        if holder is not None:
            wait_until(lambda: holder.holds(CR3), 4.0, "the first tab holds control")
        enter_scene(fake, "drag")
        wait_scene(server, "drag", 0)  # any level that connects
        words = DRAG_STOP_WORDS if granted else DRAG_AT_ROBOT_WORDS
        assert server.snap().message == words
        body = request(server.rig, "GET", f"/robots/{CR3}/state").json()
        assert (body["state"], body["message"]) == ("external_control", words)
        # Take Over from a second tab
        after = other.take_over(CR3)
        answer = other.wait_state_after(
            after, lambda m: m["code"] is not None, 3.0, CR3, "the take-over answered"
        )
        if holder is None:
            assert answer["code"] == "phase_locked", answer
            assert answer["you_hold"] is False
        else:
            assert answer["code"] == "state_refused", answer
            assert answer["message"] == (
                TAKE_OVER_STOP_WORDS if granted else TAKE_OVER_AT_ROBOT_WORDS
            )
            assert answer["you_hold"] is False
            assert holder.holds(CR3)
        assert changing(fake) == []
        # Stop
        t0_ns = time.perf_counter_ns()
        response = post_stop(server)
        assert response.status_code == 200, response.text
        assert response.json()["robots"][0]["latched"] is bool(caps["power"]["available"])
        time.sleep(1.0)
        stop_drags = arrivals(fake, "stopdrag", t0_ns)
        if granted:
            assert len(stop_drags) == 1, changing(fake, t0_ns)
            wait_until(lambda: not fake.snapshot().dragging, 3.0, "drag mode ended by Stop")
        else:
            assert stop_drags == [], changing(fake, t0_ns)
            assert fake.snapshot().dragging is True
        if not caps["power"]["available"]:
            assert changing(fake) == []
            assert server.snap().message == words  # unchanged by Stop
        fake.set_dragging(False)
    finally:
        server.close()


# -- drag mode switched on at the robot during an enabled session of ours, without `drag` -------


DRAG_SESSION_CASES = [
    (level, variant) for level in (1, 2) for variant in ("no_stop", "stop_after", "stop_first")
]


@pytest.mark.parametrize(
    ("level", "variant"),
    DRAG_SESSION_CASES,
    ids=[f"phase_{lv}-{v}" for lv, v in DRAG_SESSION_CASES],
)
def test_drag_mode_switched_on_at_the_robot_in_our_session_without_the_drag_grant(
    tmp_path: Path, level: int, variant: str
) -> None:
    """The coordinator's scene of T7.16d: at "Phase 1 passed" and "Phase 2 passed" (`power`,
    and at 2 `jog`, granted; `drag` not), the arm enabled by this dashboard, a tab in control,
    the arm idle; then drag mode is switched on at the robot. `variant`: nobody presses Stop;
    Stop pressed 0.6 s later (the troubleshooting row's advice); Stop pressed at once.

    What the specification says, asserted (`core.md` 6.2, 7.2, 7.3, 7.6; `gripper.md` 11.4;
    `motion.md` 12):

    - the external-control detector sets `external_latched` with `drag_started_during_session`
      and resets the session; it latches NO Stop (6.2 sets the external latch, and no Stop
      cause of that name exists);
    - nothing at all is sent to the robot, also not after a Stop: `StopDrag()` needs the grant
      (3.1), and an unarmed Stop of an arm at rest escalates nothing; drag mode stays on until
      it is turned off at the robot;
    - no message on the way tells the reader to press Stop (7.6: "Turn drag mode off at the
      robot." without the grant);
    - an operator's Stop latches with cause `operator` and comes to rest; Clear Stop is then
      accepted although the drag flag is still on (guard G2 row 10 applies only with the `drag`
      grant), and the external latch is cleared only by its acknowledgement;
    - once drag mode is off at the robot and both latches are cleared the state is
      `enabled_unclaimed` (Enable is needed again).
    """
    server = build(tmp_path, [Robot(CR3, level)])
    try:
        fake = server.fakes[CR3]
        wait_connected(server)
        caps = capabilities(server, CR3)
        assert caps["power"]["available"] is True
        assert caps["drag"]["unlocked"] is False
        hold_control(server)
        enable_through_the_routes(server, CR3)
        time.sleep(0.3)
        fake.clear_received()
        t0_ns = time.perf_counter_ns()
        fake.set_dragging(True)
        stop_answer: Any = None
        stopped = variant == "no_stop"
        stop_at_s = 0.0 if variant == "stop_first" else 0.6
        samples: list[Sample] = []
        deadline_s = 2.0
        while (now_s := (time.perf_counter_ns() - t0_ns) / 1e9) < deadline_s:
            if not stopped and now_s >= stop_at_s:
                stop_answer = post_stop(server)
                stopped = True
            samples.append(sample(server, CR3, t0_ns))
            time.sleep(SAMPLE_PERIOD_S)
        snap = server.snap()
        assert snap.control.external_latched is True, changes(samples)
        assert (snap.state.value, snap.reason) == (
            "external_control",
            "drag_started_during_session",
        ), changes(samples)
        assert snap.message == LATCHED_EXTERNAL_DRAG
        assert snap.control.session_enabled is False
        assert not [s for s in samples if "Press Stop" in s.message], changes(samples)
        drag_words = {s.message for s in samples if s.reason == "drag_started_elsewhere"}
        assert drag_words <= {DRAG_AT_ROBOT_WORDS}, drag_words
        external = server.events(CR3, "external", t0_ns)
        assert [e.data.get("what") for e in external] == ["detected"], external
        if variant == "no_stop":
            assert not [s for s in samples if s.latched], changes(samples)
            assert server.events(CR3, "stop", t0_ns) == []
        else:
            assert stop_answer.status_code == 200, stop_answer.text
            robot_answer = stop_answer.json()["robots"][0]
            assert (robot_answer["latched"], robot_answer["sent_to_robot"]) == (True, True)
            assert snap.control.stop.latched is True
            assert snap.control.stop.cause == "operator"
            assert getattr(snap.control.stop.phase, "value", None) == "at_rest"
        assert changing(fake, t0_ns) == [], changing(fake, t0_ns)
        assert fake.snapshot().dragging is True
        # Clear Stop while the drag flag is on (no drag grant: G2 row 10 does not apply)
        response = clear_stop(server)
        if variant == "no_stop":
            assert response.status_code == 409, response.text
            assert response.json()["error"]["code"] == "not_latched"
        else:
            assert (response.status_code, response.json()) == (202, {"accepted": True})
        # the way out: drag mode off at the robot, then the acknowledgement
        fake.set_dragging(False)
        response = request(
            server.rig, "POST", f"/robots/{CR3}/external-control/acknowledge", client_id=CLIENT
        )
        assert (response.status_code, response.json()) == (202, {"accepted": True})
        wait_until(
            lambda: server.snap().state.value == "enabled_unclaimed", 3.0, "enabled_unclaimed"
        )
        assert server.snap().control.stop.latched is False
        assert changing(fake, t0_ns) == [], changing(fake, t0_ns)
    finally:
        server.close()
