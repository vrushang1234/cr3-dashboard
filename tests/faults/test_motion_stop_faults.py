"""Faults during a stop that is already running, and halts that fail (BOARD.md rulings 84, 100 N3,
101 N7, 104(d), 105 and 108(c)), through the real core and server against the fake robot.

- Ruling 84: a fault while the operator's Stop is making its planned stop (a `ServoJ` the
  controller rejects, the feedback link lost, an alarm, the E-stop, a disable from outside)
  takes the sequence to the reset rung at once: the stream is aborted and `ResetRobot()` sent,
  `DisableRobot()` follows 1.0 s and the E-stop instruction 2.5 s after the fault when the arm
  keeps moving. The cause shown stays `operator`; the fault is in the motion record and in the
  `escalated` event's data. During a halt (Take Over, shutdown), which has no latch, the fault is
  an ordinary fault latch at the reset rung (ruling 74).
- Rulings 101 N7 and 105: at shutdown a halt that has not ended the motion within its budget
  latches Stop as a fault with cause `halt_failed`: the stream is aborted, `ResetRobot()` goes at
  once, and the arm ends disabled within the shutdown budget. The halt can only overrun on a
  robot whose loop holds longer than the 1.5 s halt budget, which a simulated robot's
  provisional values never do (its `not_settled` comes at about 1.1 s); so the robot here is not
  simulated and has a calibration with a 2.0 s settle time.
- Rulings 100 N3, 105: a take-over whose halt fails (the arm keeps moving) latches Stop as a
  fault with cause `halt_failed`, with `ResetRobot()` at once.

Real time throughout: the serial pass.
"""

from __future__ import annotations

import json
import time
from collections.abc import Callable, Iterator
from dataclasses import dataclass
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from backend.core.calibration import write_calibration
from backend.core.state_machine import CommandKind
from backend.session.phase_lock import PhaseRecord, write_phase_lock
from backend.sim import FakeRobotConfig
from tests.conftest import CoreFactory, ServerFactory
from tests.motionrig import (
    QUERIES,
    RESET_AT_LATCH_S,
    RUNG_TOLERANCE_S,
    STOP_DISABLE_TIMEOUT_S,
    STOP_RESET_TIMEOUT_S,
    TICK_S,
    MotionRig,
    enabled_rig,
    ms,
)
from tests.serverutil import request
from tests.support import wait_until
from tests.wsutil import WsClient, control

pytestmark = pytest.mark.serial  # a: the reset rung at once, the rungs within 0.1 s

ARRIVAL_TOL_NS = 2_000_000
DETECT_S = 0.15  # the product sees the fault in the next packet or at once; plus one tick


def _reject_one(rig: MotionRig) -> None:
    rig.fake.faults.servoj_error_count = 1
    rig.fake.faults.servoj_error_after = 1


@dataclass(frozen=True)
class StopFault:
    name: str
    inject: Callable[[MotionRig], None]
    cause: str
    arm_keeps_moving: bool  # the fake arm goes on drifting after the fault (no reset, no disable)

    def __str__(self) -> str:
        return self.name


STOP_FAULTS = [
    StopFault("servoj_rejected", _reject_one, "servoj_rejected", True),
    StopFault(
        "feedback_link_lost",
        lambda rig: rig.fake.drop_connections("feedback"),
        "stale_feedback",
        True,
    ),
    StopFault("alarm", lambda rig: rig.fake.set_alarms(controller=[22]), "alarm", False),
    StopFault("estop", lambda rig: rig.fake.press_estop(), "alarm", False),
    StopFault(
        "disabled_from_outside",
        lambda rig: rig.fake.set_power(powered=True, enabled=False),
        "gate_failed",
        False,
    ),
]


def _stream_stopping(rig: MotionRig, motion_id: str) -> bool:
    motion = rig.snap().control.motion
    return motion is not None and motion.motion_id == motion_id and motion.status == "stopping"


def _check_reset_after_fault(rig: MotionRig, fault_ns: int, after_ns: int) -> Any:
    """`ResetRobot()` at once after the fault (ruling 84), after the last ServoJ by one tick
    period and with none after it (ruling 83)."""
    reset = rig.wait_dashboard("resetrobot", after_ns, 2.0)
    delay_ms = ms(reset.time_ns - fault_ns)
    assert -2.0 <= delay_ms <= RESET_AT_LATCH_S * 1000, (
        f"ResetRobot() {delay_ms:.1f} ms after the fault (ruling 84: at once)"
    )
    sent = rig.servojs(after_ns)
    if sent:
        assert reset.time_ns - sent[-1].time_ns >= TICK_S * 1e9 - ARRIVAL_TOL_NS, ms(
            reset.time_ns - sent[-1].time_ns
        )
    return reset


@pytest.mark.parametrize("fault", STOP_FAULTS, ids=str)
def test_a_fault_during_the_operators_planned_stop_goes_to_the_reset_rung_at_once(
    core_factory: CoreFactory, fault: StopFault
) -> None:
    rig = enabled_rig(core_factory)
    faults = rig.fake.faults
    faults.follower_ignores_stop_hold = True  # the planned stop runs on until the loop's bound
    faults.reset_ignored = True
    faults.disable_ignored = True
    motion_id, result = rig.jog(1, 1)
    assert result.accepted, result
    rig.wait_fake_moving(1, 3.0)
    time.sleep(0.2)
    t_stop = time.perf_counter_ns()
    assert rig.stop().accepted
    latched = rig.wait_stop_event("latched", t_stop, timeout_s=1.0)
    assert (latched.data["cause"], latched.data["phase"]) == ("operator", "planned_stop")
    rig.stop_heartbeats()
    time.sleep(0.3)
    assert _stream_stopping(rig, motion_id), "precondition: the planned stop is still running"
    assert not rig.dashboard_named("resetrobot", t_stop), "precondition: no reset yet"
    t_inject = time.perf_counter_ns()
    fault.inject(rig)
    escalated = rig.wait_stop_event("escalated", t_inject, "reset_robot", 2.0)
    assert escalated.data["cause"] == "operator", escalated.data  # the first cause stays
    assert escalated.data["fault"] == fault.cause, escalated.data
    assert ms(escalated.t_ns - t_inject) <= DETECT_S * 1000, ms(escalated.t_ns - t_inject)
    reset = _check_reset_after_fault(rig, escalated.t_ns, t_stop)
    end = rig.wait_motion_end(motion_id, 3.0)
    assert end.data["end_reason"] == "stop", end.data
    record = rig.record(motion_id)
    assert record["fault"] == fault.cause, record["fault"]
    assert record["ended_ns"] <= reset.time_ns + int(TICK_S * 1e9)
    stop = rig.snap().control.stop
    assert (stop.latched, stop.cause) == (True, "operator"), stop
    if fault.arm_keeps_moving:
        disable = rig.wait_dashboard("disablerobot", t_inject, 3.0)
        delay_s = (disable.time_ns - escalated.t_ns) / 1e9
        assert abs(delay_s - STOP_RESET_TIMEOUT_S) <= RUNG_TOLERANCE_S, delay_s
        estop = rig.wait_stop_event("escalated", t_inject, "estop_required", 4.0)
        delay_s = (estop.t_ns - escalated.t_ns) / 1e9
        expected_s = STOP_RESET_TIMEOUT_S + STOP_DISABLE_TIMEOUT_S
        assert abs(delay_s - expected_s) <= RUNG_TOLERANCE_S, delay_s
        assert any(abs(s) > 0 for s in rig.fake.snapshot().joint_speeds_deg_s), "precondition"
        rig.fake.press_estop()  # the physical E-stop is the safety device
    at_rest = rig.wait_stop_event("at_rest", t_stop, timeout_s=6.0)
    names = [r.name for r in rig.dashboard_received(t_stop) if r.time_ns <= at_rest.t_ns]
    assert names.count("resetrobot") == 1, names
    expected = {"resetrobot", "disablerobot"} if fault.arm_keeps_moving else {"resetrobot"}
    assert set(names) - QUERIES == expected, names
    assert not rig.servojs(reset.time_ns), "a ServoJ after ResetRobot()"
    assert rig.snap().control.stop.cause == "operator"


@pytest.mark.parametrize(
    ("name", "cause"), [("servoj_rejected", "servoj_rejected"), ("alarm", "alarm")]
)
def test_a_fault_during_a_halt_is_a_fault_latch_at_the_reset_rung(
    core_factory: CoreFactory, name: str, cause: str
) -> None:
    """The halt of a Take Over or of the shutdown is a planned stop without a latch; a fault
    during it latches Stop with the fault's cause and starts at the reset rung (rulings 74, 84)."""
    rig = enabled_rig(core_factory)
    rig.fake.faults.follower_ignores_stop_hold = True
    motion_id, result = rig.jog(1, 1)
    assert result.accepted, result
    rig.wait_fake_moving(1, 3.0)
    time.sleep(0.2)
    t_halt = time.perf_counter_ns()
    assert rig.submit(CommandKind.HALT).accepted
    rig.stop_heartbeats()
    time.sleep(0.3)
    assert _stream_stopping(rig, motion_id), "precondition: the halt's planned stop is running"
    assert not rig.snap().control.stop.latched, "precondition: a halt latches nothing"
    t_inject = time.perf_counter_ns()
    if name == "servoj_rejected":
        _reject_one(rig)
    else:
        rig.fake.set_alarms(controller=[22])
    latched = rig.wait_stop_event("latched", t_inject, timeout_s=2.0)
    assert (latched.data["cause"], latched.data["phase"]) == (cause, "reset_robot"), latched.data
    assert ms(latched.t_ns - t_inject) <= DETECT_S * 1000
    reset = _check_reset_after_fault(rig, latched.t_ns, t_halt)
    end = rig.wait_motion_end(motion_id, 3.0)
    assert end.data["end_reason"] == "halted", end.data
    assert rig.record(motion_id)["fault"] == cause
    rig.wait_stop_event("at_rest", t_inject, timeout_s=4.0)
    time.sleep(0.2)
    assert len(rig.dashboard_named("resetrobot", t_halt)) == 1
    assert not rig.servojs(reset.time_ns)


# -- rulings 100 N3, 101 N7, 105: halts that fail ----------------------------------------------


@pytest.fixture
def tabs() -> Iterator[list[WsClient]]:
    opened: list[WsClient] = []
    yield opened
    for client in opened:
        client.close()


def test_a_take_over_whose_halt_fails_latches_a_halt_failed_fault_with_the_reset_at_once(
    server_factory: ServerFactory, tabs: list[WsClient]
) -> None:
    """The arm keeps moving (moved from elsewhere), so the take-over's halt cannot bring it to
    rest within 3.0 s: Stop is latched as a fault, cause `halt_failed`, at the reset rung, and
    `ResetRobot()` reaches the robot at once (the sequence is armed: the arm is moving)."""
    rig = server_factory(robots=1)
    a, _, _ = control(rig, "tab-a")
    tabs.append(a)
    b, _, _ = control(rig, "tab-b")
    tabs.append(b)
    fake = rig.fakes[0]
    fake.set_joint_speeds([5.0, 0.0, 0.0, 0.0, 0.0, 0.0])
    wait_until(
        lambda: not request(rig, "GET", "/robots/r0/state").json()["control"]["at_rest"],
        3.0,
        "moving",
    )
    t0 = time.perf_counter_ns()
    b.send({"type": "take_over", "robot_id": "r0", "t_ms": time.perf_counter() * 1000.0})
    b.wait_for(lambda m: m.get("code") == "halt_failed", 6.0, "halt_failed", keepalive=True)
    events, _ = rig.runtime.registry.events.since(0, limit=5000)
    latched = [
        e for e in events if e.kind == "stop" and e.data.get("what") == "latched" and e.t_ns >= t0
    ]
    assert len(latched) == 1, [e.data for e in latched]
    assert latched[0].data["cause"] == "halt_failed", latched[0].data
    assert latched[0].data["phase"] == "reset_robot", latched[0].data
    assert ms(latched[0].t_ns - t0) >= 2900.0, "the take-over waits its 3.0 s first"
    stop = request(rig, "GET", "/robots/r0/state").json()["control"]["stop"]
    assert (stop["latched"], stop["cause"]) == (True, "halt_failed"), stop
    wait_until(
        lambda: any(r.name == "resetrobot" and r.time_ns > t0 for r in fake.received()),
        2.0,
        "ResetRobot()",
    )
    reset = next(r for r in fake.received() if r.name == "resetrobot" and r.time_ns > t0)
    assert ms(reset.time_ns - latched[0].t_ns) <= RESET_AT_LATCH_S * 1000
    fake.set_joint_speeds([0.0] * 6)


def _write_not_simulated_setup(data_dir: Path) -> None:
    """Phase 4 passed for r0 at 127.0.0.1, and a calibration whose settle time (2.0 s) keeps a
    stream that the arm ignores holding past the 1.5 s halt budget of the shutdown."""
    data_dir.mkdir(parents=True, exist_ok=True)
    write_phase_lock(data_dir, [PhaseRecord("r0", "127.0.0.1", 4, ())])
    write_calibration(
        data_dir,
        {
            "format_version": 1,
            "robot_id": "r0",
            "host": "127.0.0.1",
            "created_utc": "2026-11-18T10:00:00Z",
            "source_zip": "test.zip",
            "coverage": {},
            "measured": {
                "v_cap_deg_s": 18.0,
                "payload": {"mass_kg": 1.3, "center_mm": [0.0, 0.0, 60.0]},
                "tool_reach_mm": 0.0,
            },
            "values": {
                "TRACK_LAG_S": 0.2,
                "GUARD_LAG_S": 0.3,
                "SETTLE_TIMEOUT_S": 2.0,
                "STOP_PLANNED_TIMEOUT_S": 2.5,
                "HEARTBEAT_TIMEOUT_MS": 300.0,
            },
            "applied_utc": "2026-11-18T10:05:00Z",
        },
    )


def test_a_halt_that_overruns_at_shutdown_latches_halt_failed_and_the_arm_ends_disabled(
    server_factory: ServerFactory,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("CR3_ROBOT_LOCK_PATH", str(tmp_path / "robot.lock"))
    _write_not_simulated_setup(tmp_path / "server0" / "data")
    server = server_factory(
        robots=1,
        simulated=False,
        fake_config=FakeRobotConfig(time_scale=20.0),
        robot_extra={
            "joint_limits_deg": [[-170, 170], [-170, 170], [-150, 150]] + [[-170, 170]] * 3
        },
    )
    unit = server.runtime.registry.unit("r0")
    fake = server.fakes[0]
    rig = MotionRig(
        SimpleNamespace(core=unit, fake=fake, events=server.runtime.registry.events),  # type: ignore[arg-type]
        "r0",
    )
    assert rig.snap().control.calibration_applied, "precondition: the calibration is in use"
    rig.enable()
    fake.faults.follower_ignores_stop_hold = True  # the arm does not stop for the halt
    motion_id, result = rig.jog(1, 1)
    assert result.accepted, result
    rig.wait_fake_moving(1, 3.0)
    time.sleep(0.2)
    t_request = time.perf_counter_ns()
    server.runtime.request_shutdown("test")
    try:
        latched = rig.wait_stop_event("latched", t_request, timeout_s=3.0)
    finally:
        rig.stop_heartbeats()
    assert latched.data["cause"] == "halt_failed", latched.data
    assert latched.data["phase"] == "reset_robot", latched.data
    assert abs(ms(latched.t_ns - t_request) / 1000 - 1.5) <= RUNG_TOLERANCE_S + 0.05, ms(
        latched.t_ns - t_request
    )
    reset = _check_reset_after_fault(rig, latched.t_ns, t_request)
    assert server.runtime.wait_shutdown(6.0)
    t_done = time.perf_counter_ns()
    assert ms(t_done - t_request) <= 4000.0 + 300.0, ms(t_done - t_request)  # the 4.0 s budget
    assert fake.snapshot().enabled is False, "the arm did not end disabled"
    disables = [r for r in fake.received() if r.name == "disablerobot" and r.time_ns > t_request]
    assert disables, "DisableRobot() was never sent"
    assert disables[0].time_ns - t_request <= 4.0e9
    assert not rig.servojs(reset.time_ns), "a ServoJ after ResetRobot()"
    path = server.data_dir / "state" / "motion-records" / "r0.jsonl"
    rows = [json.loads(x) for x in path.read_text(encoding="utf-8").splitlines() if x]
    record = next(r for r in rows if r["motion_id"] == motion_id)
    assert (record["end_reason"], record["fault"]) == ("halted", "halt_failed"), record
