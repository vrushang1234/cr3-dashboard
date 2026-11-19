"""The must-never-send set: wherever the specification refuses motion, no `ServoJ` ever reaches
the fake robot, whatever motion command is submitted (`core.md` 7.3, G6 and G7; `motion.md` 3
and 6; T5.10 criteria 11 and 12; rulings 45, 66 and 69; `PLAN.md` item 14).

Each case puts the robot in one refusing condition, submits every motion command (a jog of every
joint both ways, a step plan, a run of a plan, a go-to plan) and asserts the refusal code on the
product's side, and on the fake robot's side that no `ServoJ` and no kinematics query arrived
and, where the motion link must stay closed, that the motion port was never even connected.

Nothing here measures time; the windows in which nothing may arrive are short.
"""

from __future__ import annotations

import threading
import time
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

import pytest

from backend.core.calibration import write_calibration
from backend.core.capabilities import ALL_CAPABILITIES, Capability
from backend.core.state_machine import CommandKind, RobotState
from backend.session.phase_lock import grant_for
from backend.sim import FakeRobotConfig
from tests.conftest import CoreFactory
from tests.motionrig import MotionRig, build, stays
from tests.support import wait_until

KINEMATICS = {"positivesolution", "inversesolution"}


def _jog(rig: MotionRig, joint: int, direction: int) -> tuple[bool, str | None]:
    result = rig.submit(
        CommandKind.JOG_START,
        motion_id=f"m-{joint}-{direction}-{time.perf_counter_ns()}",
        joint=joint,
        direction=direction,
        effective_ns=time.perf_counter_ns(),
        late=False,
    )
    return result.accepted, result.code


def submit_every_motion_command(rig: MotionRig) -> dict[str, set[str | None]]:
    """Every motion-starting command; returns the refusal codes per command kind."""
    codes: dict[str, set[str | None]] = {"jog_start": set()}
    for joint in range(1, 7):
        for direction in (1, -1):
            accepted, code = _jog(rig, joint, direction)
            assert not accepted, f"jog J{joint} {direction:+d} was accepted"
            codes["jog_start"].add(code)
    step = rig.submit(
        CommandKind.PLAN_STEP,
        plan_id="p-never",
        frame="base",
        axis="x",
        direction=1,
        step=10.0,
        client_id="tab-a",
    )
    assert not step.accepted, "a step was planned"
    codes["plan_step"] = {step.code}
    run = rig.submit(
        CommandKind.RUN_PLAN,
        motion_id="s-never",
        plan_id="p-never",
        effective_ns=time.perf_counter_ns(),
        late=False,
        plan_ok=True,
    )
    assert not run.accepted, "a plan was run"
    codes["run_plan"] = {run.code}
    goto = rig.submit(CommandKind.PLAN_GOTO, plan_id="g-never", client_id="tab-a")
    assert not goto.accepted
    # heartbeats and motion_stop are always accepted and name no active motion: no effect
    now_ns = time.perf_counter_ns()
    rig.submit(CommandKind.MOTION_HEARTBEAT, motion_id="s-never", effective_ns=now_ns)
    rig.submit(CommandKind.MOTION_STOP, motion_id="s-never", reason="released")
    return codes


def assert_nothing_moved(rig: MotionRig, *, motion_port_closed: bool) -> None:
    def quiet() -> bool:
        snap = rig.fake.snapshot()
        names = {r.name for r in rig.fake.received()}
        return snap.servoj_total == 0 and not names & KINEMATICS and snap.servo_target_deg is None

    stays(quiet, 0.3, "a ServoJ or a kinematics query reached the robot")
    assert rig.snap().control.motion is None
    if motion_port_closed:
        assert rig.fake.snapshot().connections_total["motion"] == 0, "the motion port was opened"


@dataclass(frozen=True)
class Condition:
    name: str
    setup: Callable[[CoreFactory, Path], MotionRig]
    code: str  # the refusal code of jog_start and run_plan
    motion_port_closed: bool  # the motion link may never have been connected


def _enabled(rig: MotionRig) -> MotionRig:
    rig.enable()
    return rig


def phase_2_only(factory: CoreFactory, tmp_path: Path) -> MotionRig:  # noqa: ARG001
    """The phase lock at the level where Phase 2 is unlocked and not yet passed (passed = 1):
    power and enable work, motion is locked."""
    rig = build(factory, simulated=False, granted=grant_for(1, simulated=False))
    assert Capability.POWER in grant_for(1, simulated=False)
    rig.wait_core_at_rest()
    rig.operation(CommandKind.ENABLE, confirmation_ok=True)
    rig.wait_state(RobotState.ENABLED_IDLE)
    return rig


def monitor_only(factory: CoreFactory, tmp_path: Path) -> MotionRig:  # noqa: ARG001
    """Only Phase 0 passed, on an arm enabled from elsewhere."""
    config = FakeRobotConfig(time_scale=20.0, initial_enabled=True)
    return build(
        factory, simulated=False, granted=grant_for(0, simulated=False), fake_config=config
    )


def limits_not_configured(factory: CoreFactory, tmp_path: Path) -> MotionRig:  # noqa: ARG001
    rig = build(factory, limits=None)
    rig.wait_core_at_rest()
    rig.operation(CommandKind.ENABLE, confirmation_ok=True)
    rig.wait_state(RobotState.ENABLED_IDLE)
    return rig


def before_enable(factory: CoreFactory, tmp_path: Path) -> MotionRig:  # noqa: ARG001
    rig = build(factory)
    rig.wait_state(RobotState.DISABLED)
    return rig


def enabled_elsewhere(factory: CoreFactory, tmp_path: Path) -> MotionRig:  # noqa: ARG001
    rig = build(factory, fake_config=FakeRobotConfig(time_scale=20.0, initial_enabled=True))
    rig.wait_state(RobotState.ENABLED_UNCLAIMED)
    return rig


def disabled_after_enable(factory: CoreFactory, tmp_path: Path) -> MotionRig:  # noqa: ARG001
    rig = _enabled(build(factory))
    rig.operation(CommandKind.DISABLE)
    rig.wait_state(RobotState.DISABLED)
    return rig


def paused(factory: CoreFactory, tmp_path: Path) -> MotionRig:  # noqa: ARG001
    rig = _enabled(build(factory))
    rig.fake.set_queue(running=True, paused=True)
    rig.wait_state(RobotState.PAUSED)
    return rig


def queue_not_running(factory: CoreFactory, tmp_path: Path) -> MotionRig:  # noqa: ARG001
    rig = _enabled(build(factory))
    rig.fake.set_queue(running=False, paused=False)
    rig.wait_state(RobotState.PAUSED)
    return rig


def latched(factory: CoreFactory, tmp_path: Path) -> MotionRig:  # noqa: ARG001
    rig = _enabled(build(factory))
    assert rig.stop().accepted
    rig.wait_state(RobotState.STOP_LATCHED)
    return rig


def in_error(factory: CoreFactory, tmp_path: Path) -> MotionRig:  # noqa: ARG001
    rig = _enabled(build(factory))
    rig.fake.set_alarms(controller=[22])
    rig.wait_state(RobotState.ERROR)
    return rig


def external_latched(factory: CoreFactory, tmp_path: Path) -> MotionRig:  # noqa: ARG001
    rig = _enabled(build(factory))
    rig.fake.set_power(powered=True, enabled=False)
    wait_until(lambda: rig.snap().control.external_latched, 3.0, "external control latched")
    return rig


def external_derived(factory: CoreFactory, tmp_path: Path) -> MotionRig:  # noqa: ARG001
    rig = _enabled(build(factory))
    rig.fake.faults.feedback_field_overrides = {"robot_mode": 8}  # recording mode, not ours
    rig.wait_state(RobotState.EXTERNAL_CONTROL)
    return rig


def calibration_refused(factory: CoreFactory, tmp_path: Path) -> MotionRig:
    """Ruling 61 and 69: a calibration whose tracking window reaches the guard window below the
    configured joint speed cap (36 deg/s: 1.0 + 0.40 v = min(10, 2.0 + 0.45 v) at 22.5 deg/s).
    Ruling 95: the document says it was measured at the configured cap (one measured lower would
    be unusable and give the provisional values, not a refusal), so it is the inconsistency of
    ruling 61 that refuses it."""
    write_calibration(
        tmp_path / "data",
        {
            "format_version": 1,
            "robot_id": "r0",
            "host": "127.0.0.1",
            "created_utc": "2026-11-18T10:00:00Z",
            "source_zip": "test.zip",
            "coverage": {},
            "measured": {
                "v_cap_deg_s": 36.0,
                "payload": {"mass_kg": 1.3, "center_mm": [0.0, 0.0, 60.0]},
                "tool_reach_mm": 0.0,
            },
            "values": {
                "TRACK_LAG_S": 0.40,
                "GUARD_LAG_S": 0.45,
                "SETTLE_TIMEOUT_S": 1.0,
                "STOP_PLANNED_TIMEOUT_S": 1.5,
                "HEARTBEAT_TIMEOUT_MS": 300.0,
            },
            "applied_utc": "2026-11-18T10:05:00Z",
        },
    )
    rig = build(
        factory,
        simulated=False,
        granted=ALL_CAPABILITIES,
        document_extra={"limits": {"joint_speed_cap_deg_s": 36.0}},
    )
    statuses = {s.capability: s for s in rig.core.capability_statuses()}
    assert statuses[Capability.JOG].reason == "calibration_inconsistent", statuses[Capability.JOG]
    assert statuses[Capability.STEP].reason == "calibration_inconsistent"
    rig.wait_core_at_rest()
    rig.operation(CommandKind.ENABLE, confirmation_ok=True)
    rig.wait_state(RobotState.ENABLED_IDLE)
    return rig


CONDITIONS = [
    Condition("phase_2_not_passed", phase_2_only, "phase_locked", True),
    Condition("phase_0_only_enabled_elsewhere", monitor_only, "phase_locked", True),
    Condition("joint_limits_not_configured", limits_not_configured, "limits_not_configured", True),
    Condition("before_enable", before_enable, "state_refused", True),
    Condition("enabled_by_someone_else", enabled_elsewhere, "state_refused", True),
    Condition("disabled_after_enable", disabled_after_enable, "state_refused", False),
    Condition("paused", paused, "state_refused", False),
    Condition("queue_not_running", queue_not_running, "state_refused", False),
    Condition("stop_latched", latched, "state_refused", False),
    Condition("in_error", in_error, "state_refused", False),
    Condition("external_control_latched", external_latched, "state_refused", False),
    Condition("external_control_derived", external_derived, "state_refused", False),
    Condition("calibration_refused", calibration_refused, "calibration_inconsistent", True),
]


@pytest.mark.parametrize("condition", CONDITIONS, ids=lambda c: c.name)
def test_no_servoj_is_ever_sent(
    core_factory: CoreFactory, tmp_path: Path, condition: Condition
) -> None:
    rig = condition.setup(core_factory, tmp_path)
    codes = submit_every_motion_command(rig)
    assert codes["jog_start"] == {condition.code}, codes
    assert codes["run_plan"] == {condition.code}, codes
    assert codes["plan_step"] <= {condition.code, "state_refused", "limits_not_configured"}, codes
    assert_nothing_moved(rig, motion_port_closed=condition.motion_port_closed)
    assert not rig.events_of("motion"), rig.events_of("motion")


def test_with_the_motion_capabilities_locked_no_motion_thread_and_no_motion_link(
    core_factory: CoreFactory,
) -> None:
    """T5.10 criterion 12: the motion link stays off when no motion capability is granted."""
    rig = phase_2_only(core_factory, Path())
    assert rig.snap().motion_link.state.value == "off"
    assert not [t for t in threading.enumerate() if t.name.startswith("cr3-motion-")]
    stays(
        lambda: rig.fake.snapshot().connections_total["motion"] == 0,
        0.3,
        "the motion port was connected",
    )
