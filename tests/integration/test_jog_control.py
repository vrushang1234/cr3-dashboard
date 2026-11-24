"""T5.10 criteria 3, 4, 11, 12 and 14 (M5 section 7.1) and the capability statuses per phase mark.

The standard (non-fault) behaviour of the motion thread through the core: the watchdog, Stop during
a jog, the limits not configured, no motion without the capabilities, two robots at once.
"""

from __future__ import annotations

import threading
import time
from pathlib import Path

import pytest

from backend.core.capabilities import Capability
from backend.core.snapshot import StopPhase
from backend.core.state_machine import CommandKind, RobotState
from backend.session.phase_lock import grant_for
from tests.conftest import CoreFactory, FakeRobotFactory
from tests.motionutil import (
    Heartbeats,
    enable_and_link,
    fake_config,
    heartbeat,
    jog_command,
    motion_events,
    motion_registry,
    motion_rig,
    new_id,
    record_of,
    run_jog,
    servoj_texts,
    set_speed,
    wait_idle,
    wait_motion_over,
)
from tests.phase2 import command, snap, submit, to_enabled, wait_for_state
from tests.support import wait_until

# -- criterion 3: the watchdog ---------------------------------------------------------------------


@pytest.mark.serial  # a: the stop begins 0.300 to 0.360 s after the last heartbeat
def test_heartbeats_stopped_begin_the_stop_300_to_360_ms_after_the_last_effective_time(
    core_factory: CoreFactory,
) -> None:
    rig = motion_rig(core_factory)
    set_speed(rig, 0.5)
    motion_id = new_id()
    assert jog_command(rig, 1, 1, motion_id).accepted
    last_ns = 0
    t_end = time.perf_counter() + 0.6
    while time.perf_counter() < t_end:
        last_ns = time.perf_counter_ns()
        heartbeat(rig, motion_id, at_ns=last_ns)
        time.sleep(0.1)
    # silence: the watchdog in the motion thread ends the motion
    end = wait_motion_over(rig, motion_id, 3.0)
    assert end.data["end_reason"] == "heartbeat_lost"
    record = record_of(rig, motion_id)
    after_s = (record["stop_begin_ns"] - last_ns) / 1e9
    assert 0.300 <= after_s <= 0.360, after_s
    assert record["end_reason"] == "heartbeat_lost"
    assert record["fault"] is None
    assert snap(rig).control.stop.latched is False
    wait_idle(rig)
    # a later heartbeat does not restart it
    time.sleep(0.25)  # the last ServoJ of the stream may still be read by the fake robot
    rig.fake.clear_received()
    heartbeat(rig, motion_id)
    heartbeat(rig, motion_id)
    time.sleep(0.4)
    assert servoj_texts(rig) == []
    assert snap(rig).control.motion is None
    assert [e.data["what"] for e in motion_events(rig, motion_id)] == ["started", "ended"]


def test_a_motion_that_never_gets_a_heartbeat_ends_by_the_watchdog(
    core_factory: CoreFactory,
) -> None:
    rig = motion_rig(core_factory)
    motion_id = new_id()
    assert jog_command(rig, 2, 1, motion_id).accepted
    end = wait_motion_over(rig, motion_id, 3.0)
    assert end.data["end_reason"] == "heartbeat_lost"
    assert snap(rig).control.stop.latched is False


# -- criterion 4: Stop during a jog ----------------------------------------------------------------


def test_stop_during_a_jog_latches_stops_the_arm_and_refuses_jogs_until_clear_stop(
    core_factory: CoreFactory,
) -> None:
    rig = motion_rig(core_factory)
    set_speed(rig, 0.5)
    motion_id = new_id()
    assert jog_command(rig, 1, 1, motion_id).accepted
    beats = Heartbeats(rig, motion_id).start()
    try:
        wait_until(lambda: rig.fake.snapshot().joint_speeds_deg_s[0] > 3.0, 3.0, "arm moving")
        result = submit(rig, CommandKind.STOP, reason="test")
        assert result.accepted
        end = wait_motion_over(rig, motion_id, 3.0)
    finally:
        beats.stop()
    assert end.data["end_reason"] == "stop"
    wait_until(lambda: snap(rig).control.at_rest, 5.0, "at rest")
    control = snap(rig).control
    assert control.stop.latched is True
    assert control.stop.cause == "operator"
    assert control.motion is None
    wait_for_state(rig, RobotState.STOP_LATCHED)
    assert max(abs(v) for v in rig.fake.snapshot().joint_speeds_deg_s) < 0.1
    # a jog is refused until the latch is cleared
    refused = jog_command(rig, 2, 1, new_id())
    assert refused.accepted is False
    wait_until(
        lambda: snap(rig).control.stop.phase is StopPhase.AT_REST, 8.0, "stop sequence at_rest"
    )
    cleared = submit(rig, CommandKind.CLEAR_STOP)
    assert cleared.accepted, cleared.code
    wait_until(lambda: snap(rig).control.stop.latched is False, 15.0, "latch cleared")
    wait_idle(rig, 15.0)
    ok = run_jog(rig, 2, 1, hold_s=0.5)
    assert ok.result.accepted
    assert ok.end_reason == "released"


# -- criterion 11: limits not configured -----------------------------------------------------------


def test_without_joint_limits_every_motion_command_is_refused_limits_not_configured(
    core_factory: CoreFactory,
) -> None:
    rig = motion_rig(core_factory, limits=None, enable=False)
    to_enabled(rig)
    time.sleep(0.3)
    statuses = {s.capability: s for s in rig.core.capability_statuses()}
    for cap in (Capability.JOG, Capability.STEP, Capability.GOTO):
        assert statuses[cap].available is False
    for cap in (Capability.JOG, Capability.STEP):
        assert statuses[cap].reason == "limits_not_configured"
    rig.fake.clear_received()
    for kind, params in (
        (CommandKind.JOG_START, {"motion_id": new_id(), "joint": 1, "direction": 1}),
        (
            CommandKind.PLAN_STEP,
            {"plan_id": "p1", "frame": "base", "axis": "x", "direction": 1, "step": 1},
        ),
        (CommandKind.RUN_PLAN, {"motion_id": new_id(), "plan_id": "p1"}),
    ):
        result = submit(rig, kind, **params)
        assert (result.accepted, result.code) == (False, "limits_not_configured"), kind
    assert [r for r in rig.fake.received() if r.port == "motion"] == []
    assert rig.fake.snapshot().connections_total["motion"] == 0


# -- criterion 12: the grant, the motion thread and the motion link --------------------------------


def motion_threads(robot_id: str) -> list[str]:
    return [
        t.name
        for t in threading.enumerate()
        if t.name in (f"cr3-motion-{robot_id}", f"cr3-plan-{robot_id}")
    ]


def test_without_jog_and_step_in_the_grant_there_is_no_motion_thread_or_link(
    core_factory: CoreFactory,
) -> None:
    rig = core_factory(
        robot_id="r0",
        fake_config=fake_config(),
        robot_extra={"joint_limits_deg": [[-150, 150]] * 6},
        granted=grant_for(1, simulated=False),
        simulated=False,
    )
    assert motion_threads("r0") == []
    to_enabled(rig)
    time.sleep(0.5)
    assert snap(rig).motion_link.state.value == "off"
    assert rig.fake.snapshot().connections_total["motion"] == 0
    for kind in (CommandKind.JOG_START, CommandKind.PLAN_STEP, CommandKind.RUN_PLAN):
        result = rig.core.submit(command(kind, "r0", motion_id="m", plan_id="p"))
        assert (result.accepted, result.code) == (False, "phase_locked"), kind
    statuses = {s.capability: s for s in rig.core.capability_statuses()}
    for cap in (Capability.JOG, Capability.STEP):
        assert statuses[cap].implemented is True
        assert statuses[cap].unlocked is False
        assert statuses[cap].reason == "phase_locked"
    assert rig.fake.snapshot().connections_total["motion"] == 0


def test_the_motion_link_is_off_until_enable_succeeds_and_closes_at_a_session_reset(
    core_factory: CoreFactory,
) -> None:
    rig = core_factory(
        robot_id="r0",
        fake_config=fake_config(),
        robot_extra={"joint_limits_deg": [[-150, 150]] * 6},
    )
    assert motion_threads("r0") == ["cr3-motion-r0", "cr3-plan-r0"] or sorted(
        motion_threads("r0")
    ) == ["cr3-motion-r0", "cr3-plan-r0"]
    wait_for_state(rig, RobotState.DISABLED)
    time.sleep(0.4)
    assert snap(rig).motion_link.state.value == "off"
    assert rig.fake.snapshot().connections_total["motion"] == 0
    enable_and_link(rig)
    # the core's side of the connection is up before the fake robot has counted its accept
    wait_until(
        lambda: rig.fake.snapshot().connections_open["motion"] == 1, 2.0, "the fake's accept"
    )
    result = submit(rig, CommandKind.DISABLE)
    assert result.accepted, result.code
    wait_until(lambda: snap(rig).motion_link.state.value == "off", 5.0, "motion link off")
    wait_until(
        lambda: rig.fake.snapshot().connections_open["motion"] == 0, 3.0, "motion socket closed"
    )


@pytest.mark.parametrize(
    ("level", "reason", "available"),
    [(0, "phase_locked", False), (1, "phase_locked", False), (2, None, True)],
)
def test_capability_statuses_per_phase_mark_with_limits_configured(
    core_factory: CoreFactory, level: int, reason: str | None, available: bool
) -> None:
    rig = core_factory(
        robot_id="r0",
        fake_config=fake_config(),
        robot_extra={"joint_limits_deg": [[-150, 150]] * 6},
        granted=grant_for(level, simulated=False),
        simulated=False,
    )
    statuses = {s.capability: s for s in rig.core.capability_statuses()}
    for cap in (Capability.JOG, Capability.STEP):
        assert statuses[cap].implemented is True
        assert statuses[cap].unlocked is (level >= 2)
        assert statuses[cap].reason == reason
        assert statuses[cap].available is available
    for cap in (Capability.POINTS, Capability.GOTO, Capability.DRAG, Capability.GRIPPER):
        assert statuses[cap].reason in ("not_implemented", "phase_locked")
        assert statuses[cap].available is False
    assert statuses[Capability.POWER].available is (level >= 1)
    assert statuses[Capability.MONITOR].available is True


# -- criterion 14: two robots at once --------------------------------------------------------------


def test_two_robots_jog_at_once_independently_and_stop_stops_both(
    tmp_path: Path, fake_robot_factory: FakeRobotFactory
) -> None:
    fakes = [fake_robot_factory(fake_config()) for _ in range(2)]
    registry = motion_registry(tmp_path, fakes)
    try:
        registry.start()
        for i in range(2):
            rid = f"r{i}"
            wait_until(lambda rid=rid: registry.snapshot(rid).state is RobotState.DISABLED, 5.0)
            wait_until(lambda rid=rid: registry.snapshot(rid).control.at_rest, 5.0)
            res = registry.submit(command(CommandKind.ENABLE, rid, confirmation_ok=True))
            assert res.accepted, res.code
        for i in range(2):
            rid = f"r{i}"
            wait_until(lambda rid=rid: registry.snapshot(rid).state is RobotState.ENABLED_IDLE, 5.0)
            wait_until(lambda rid=rid: registry.snapshot(rid).motion_link.state.value == "up", 5.0)
        ids = [new_id(), new_id()]
        # r0 jogs J1 up, r1 jogs J4 down
        for rid, mid, joint, direction in (("r0", ids[0], 1, 1), ("r1", ids[1], 4, -1)):
            result = registry.submit(
                command(
                    CommandKind.JOG_START,
                    rid,
                    motion_id=mid,
                    joint=joint,
                    direction=direction,
                    effective_ns=time.perf_counter_ns(),
                    late=False,
                )
            )
            assert result.accepted, (rid, result.code)
        stop = threading.Event()

        def beat() -> None:
            while not stop.is_set():
                now = time.perf_counter_ns()
                for i in range(2):
                    registry.submit(
                        command(
                            CommandKind.MOTION_HEARTBEAT,
                            f"r{i}",
                            motion_id=ids[i],
                            effective_ns=now,
                        )
                    )
                time.sleep(0.1)

        thread = threading.Thread(target=beat, daemon=True)
        thread.start()
        try:
            wait_until(
                lambda: (
                    fakes[0].snapshot().joint_speeds_deg_s[0] > 2.0
                    and fakes[1].snapshot().joint_speeds_deg_s[3] < -2.0
                ),
                4.0,
                "both arms moving",
            )
            a, b = fakes[0].snapshot().joints_deg, fakes[1].snapshot().joints_deg
            assert registry.snapshot("r0").control.motion.motion_id == ids[0]  # type: ignore[union-attr]
            assert registry.snapshot("r1").control.motion.motion_id == ids[1]  # type: ignore[union-attr]
            # independently: nothing but the commanded joint moved on either robot
            time.sleep(0.3)
            a2, b2 = fakes[0].snapshot().joints_deg, fakes[1].snapshot().joints_deg
            assert a2[0] > a[0]
            assert b2[3] < b[3]
            assert all(abs(a2[j] - a[j]) < 0.01 for j in range(1, 6))
            assert all(abs(b2[j] - b[j]) < 0.01 for j in (0, 1, 2, 4, 5))
            results = registry.stop_all(client_id="client-1", reason="test")
            assert [r.robot_id for r in results] == ["r0", "r1"]
            for i in range(2):
                wait_until(
                    lambda i=i: registry.snapshot(f"r{i}").control.motion is None, 4.0, "ended"
                )
        finally:
            stop.set()
            thread.join(2.0)
        for i in range(2):
            snapshot = registry.snapshot(f"r{i}")
            assert snapshot.control.stop.latched is True
            assert snapshot.control.stop.cause == "operator"
            wait_until(lambda i=i: registry.snapshot(f"r{i}").control.at_rest, 5.0, "at rest")
    finally:
        registry.stop()
