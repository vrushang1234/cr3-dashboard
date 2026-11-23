"""T4.6 criterion 10 (session.md 9): an unattended arm is disabled once, never from error/paused."""

from __future__ import annotations

import threading
import time

import pytest

from backend.core.capabilities import Capability
from backend.core.state_machine import CommandKind, RobotState
from backend.sim import FakeRobotConfig
from tests.conftest import CoreFactory, CoreRig
from tests.phase2 import (
    FAST,
    snap,
    submit,
    to_enabled,
    wait_for_state,
)
from tests.support import wait_until

IDLE_S = 2.5
ENABLED_FAKE = FakeRobotConfig(time_scale=20.0, initial_enabled=True)


def disables(rig: CoreRig) -> int:
    return sum(1 for r in rig.fake.received() if r.name == "disablerobot")


def idle_notices(rig: CoreRig) -> list[str]:
    events, _ = rig.events.since(0, limit=5000)
    return [e.message for e in events if e.kind == "notice" and "disabled" in e.message.lower()]


def wait_idle_over() -> None:
    """Past the idle time, which counts from the core's creation (no attendance touch)."""
    time.sleep(IDLE_S + 0.3)


def test_an_enabled_idle_arm_is_disabled_once_with_the_notice(core_factory: CoreFactory) -> None:
    rig = core_factory(robot_id="r0", fake_config=FAST, idle_disable_s=IDLE_S)
    to_enabled(rig)
    assert disables(rig) == 0
    wait_until(lambda: disables(rig) == 1, IDLE_S + 3.0, "idle disable")
    wait_for_state(rig, RobotState.DISABLED)
    time.sleep(1.0)
    assert disables(rig) == 1  # once, not repeatedly
    notices = idle_notices(rig)
    assert len(notices) == 1
    assert "No browser has been connected" in notices[0]
    assert snap(rig).control.session_enabled is False
    events, _ = rig.events.since(0, limit=5000)
    origins = [
        e.data["origin"] for e in events if e.kind == "operation" and e.data.get("op") == "disable"
    ]
    assert origins
    assert set(origins) == {"idle_timer"}


def test_an_unclaimed_enabled_arm_is_disabled(core_factory: CoreFactory) -> None:
    rig = core_factory(robot_id="r0", fake_config=ENABLED_FAKE, idle_disable_s=IDLE_S)
    wait_for_state(rig, RobotState.ENABLED_UNCLAIMED)
    wait_until(lambda: disables(rig) == 1, IDLE_S + 3.0, "idle disable")
    wait_for_state(rig, RobotState.DISABLED)
    # F4: the notice is published when the disable has succeeded, one supervisor cycle after the
    # state reads disabled, not at that moment.
    wait_until(lambda: len(idle_notices(rig)) == 1, 3.0, "the idle notice, after the success")
    time.sleep(0.5)
    assert len(idle_notices(rig)) == 1  # still once


def test_a_latched_stop_at_rest_is_disabled(core_factory: CoreFactory) -> None:
    rig = core_factory(robot_id="r0", fake_config=ENABLED_FAKE, idle_disable_s=IDLE_S)
    wait_for_state(rig, RobotState.ENABLED_UNCLAIMED)
    assert submit(rig, CommandKind.STOP).accepted
    wait_for_state(rig, RobotState.STOP_LATCHED)
    wait_until(lambda: disables(rig) == 1, IDLE_S + 3.0, "idle disable")
    assert snap(rig).control.stop.latched is True  # the latch survives; only the arm is disabled


def test_an_arm_in_error_is_not_disabled_until_its_state_allows(core_factory: CoreFactory) -> None:
    rig = core_factory(robot_id="r0", fake_config=ENABLED_FAKE, idle_disable_s=IDLE_S)
    wait_for_state(rig, RobotState.ENABLED_UNCLAIMED)
    rig.fake.set_alarms(controller=[17])
    wait_for_state(rig, RobotState.ERROR)
    wait_idle_over()
    assert disables(rig) == 0
    assert idle_notices(rig) == []
    rig.fake.set_alarms()  # the alarm goes away: the state allows the disable
    wait_until(lambda: disables(rig) == 1, 3.0, "disable as soon as the state allows")
    wait_for_state(rig, RobotState.DISABLED)
    # F4: the notice is published when the disable has succeeded, one supervisor cycle after the
    # state reads disabled, not at that moment.
    wait_until(lambda: len(idle_notices(rig)) == 1, 3.0, "the idle notice, after the success")
    time.sleep(0.5)
    assert len(idle_notices(rig)) == 1  # still once


def test_a_paused_queue_is_not_disabled_until_its_state_allows(core_factory: CoreFactory) -> None:
    rig = core_factory(robot_id="r0", fake_config=ENABLED_FAKE, idle_disable_s=IDLE_S)
    wait_for_state(rig, RobotState.ENABLED_UNCLAIMED)
    rig.fake.set_queue(running=True, paused=True)
    wait_for_state(rig, RobotState.PAUSED)
    wait_idle_over()
    assert disables(rig) == 0
    rig.fake.set_queue(running=True, paused=False)
    wait_until(lambda: disables(rig) == 1, 3.0, "disable as soon as the state allows")


def test_a_disabled_arm_is_left_alone(core_factory: CoreFactory) -> None:
    rig = core_factory(robot_id="r0", fake_config=FAST, idle_disable_s=IDLE_S)
    wait_for_state(rig, RobotState.DISABLED)
    wait_idle_over()
    assert disables(rig) == 0
    assert idle_notices(rig) == []


def test_a_robot_without_the_power_capability_is_never_sent_anything(
    core_factory: CoreFactory,
) -> None:
    rig = core_factory(
        robot_id="r0",
        fake_config=ENABLED_FAKE,
        idle_disable_s=IDLE_S,
        granted=frozenset({Capability.MONITOR, Capability.RECORD}),
        simulated=False,
    )
    wait_idle_over()
    assert {r.name for r in rig.fake.received()} <= {"robotmode", "geterrorid"}
    assert snap(rig).control.session_enabled is False


def test_the_idle_timer_is_not_fired_before_the_time(core_factory: CoreFactory) -> None:
    rig = core_factory(robot_id="r0", fake_config=ENABLED_FAKE, idle_disable_s=30.0)
    wait_for_state(rig, RobotState.ENABLED_UNCLAIMED)
    time.sleep(1.0)
    assert disables(rig) == 0


# -- ruling 26: a failed idle disable is retried, no sooner than 30 s after the failure -----------
#
# The 30 s is a fixed constant of the product with no documented seam, so these two tests wait in
# real time. Each runs several robots at once so that the waits overlap.

RETRY_S = 30.0


def disable_times_s(rig: CoreRig) -> list[float]:
    return [r.time_ns / 1e9 for r in rig.fake.received() if r.name == "disablerobot"]


def wait_first_attempt(rig: CoreRig) -> float:
    wait_until(lambda: disables(rig) >= 1, IDLE_S + 5.0, "first idle disable")
    return disable_times_s(rig)[0]


def no_retry_until(rigs: list[CoreRig], first_s: list[float], until_s: float) -> None:
    """Poll every rig until ``until_s`` after its own first attempt: still exactly one attempt."""
    while True:
        now = time.perf_counter()
        for i, rig in enumerate(rigs):
            assert disables(rig) == 1, f"robot {i} was sent a second disable too early"
        if all(now - first_s[i] >= until_s for i in range(len(rigs))):
            return
        time.sleep(0.25)


@pytest.mark.serial  # a: the retry no sooner than 30 s after the failure, and by 35 s plus 15
def test_a_rejected_and_a_timed_out_idle_disable_are_retried_30_s_after_the_failure(
    core_factory: CoreFactory,
) -> None:
    rejected = core_factory(robot_id="r0", fake_config=ENABLED_FAKE, idle_disable_s=IDLE_S)
    rejected.fake.faults.error_id_by_command = {"disablerobot": -1}
    timed_out = core_factory(robot_id="r0", fake_config=ENABLED_FAKE, idle_disable_s=IDLE_S)
    timed_out.fake.faults.silent_commands = frozenset({"disablerobot"})
    rigs = [rejected, timed_out]
    first = [wait_first_attempt(rig) for rig in rigs]
    time.sleep(0.3)  # the fake has decided how to answer the first attempts
    rejected.fake.faults.error_id_by_command = {}
    timed_out.fake.faults.silent_commands = frozenset()
    # nothing is sent again soon after the failure (before the change a timeout was retried at once)
    time.sleep(5.0)
    for rig in rigs:
        assert disables(rig) == 1
    no_retry_until(rigs, first, RETRY_S - 0.5)
    for i, rig in enumerate(rigs):
        # The retry is due 30 s after the FAILURE, which is at the latest the 5 s reply limit
        # after the attempt (the robot that never answers), and the supervisor starts it at its
        # next idle evaluation (20 ms). The latest moment is therefore first + 35 s (+ 20 ms);
        # the wait runs to 15 s beyond that, since a loaded machine must not fail the test.
        # "Not before" stays exact (above, and the 30 s check below).
        left_s = first[i] + RETRY_S + 5.0 + 15.0 - time.perf_counter()
        wait_until(lambda rig=rig: disables(rig) >= 2, max(left_s, 5.0), "the retry")  # type: ignore[misc]
        wait_for_state(rig, RobotState.DISABLED)
    time.sleep(0.5)
    for i, rig in enumerate(rigs):
        times = disable_times_s(rig)
        assert len(times) == 2
        assert times[1] - first[i] >= RETRY_S, (i, times[1] - first[i])
        assert rig.fake.snapshot().enabled is False
        assert len(idle_notices(rig)) == 1, i  # once per period of absence, however many attempts


@pytest.mark.slow
def test_no_retry_while_a_browser_attends_or_once_the_state_leaves_the_idle_states(
    core_factory: CoreFactory,
) -> None:
    # Attendance is a number the test controls. It starts fresh, so that the idle timer cannot
    # fire before the fake robot has been told to reject the disable (it once did: the first
    # disable then succeeded and the arm was simply disabled). It is made old once the faults are
    # set, and later refreshed every 0.5 s.
    attended = {"ns": time.perf_counter_ns()}
    stop_touching = threading.Event()

    def toucher() -> None:
        while not stop_touching.is_set():
            attended["ns"] = time.perf_counter_ns()
            time.sleep(0.5)

    attending = core_factory(
        robot_id="r0",
        fake_config=ENABLED_FAKE,
        idle_disable_s=IDLE_S,
        attendance=lambda: attended["ns"],
    )
    alarmed = core_factory(robot_id="r0", fake_config=ENABLED_FAKE, idle_disable_s=IDLE_S)
    rigs = [attending, alarmed]
    for rig in rigs:
        rig.fake.faults.error_id_by_command = {"disablerobot": -1}
    attended["ns"] = time.perf_counter_ns() - int((IDLE_S + 10.0) * 1e9)  # now long unattended
    first = [wait_first_attempt(rig) for rig in rigs]
    time.sleep(0.3)
    for rig in rigs:
        assert rig.fake.snapshot().enabled is True  # the first attempt was rejected
        rig.fake.faults.error_id_by_command = {}
    try:
        threading.Thread(target=toucher, daemon=True).start()  # the browser comes and stays
        alarmed.fake.set_alarms(controller=[17])  # the other arm leaves the idle states
        wait_for_state(alarmed, RobotState.ERROR)
        no_retry_until(rigs, first, RETRY_S + 3.0)
        assert snap(alarmed).state is RobotState.ERROR
        assert attending.fake.snapshot().enabled is True  # never disabled by the idle timer
    finally:
        stop_touching.set()
