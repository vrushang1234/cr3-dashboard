"""T2.7 criteria 1 to 3, 8, 10 to 12: the per-robot core against healthy fake robots (x2)."""

from __future__ import annotations

import os
import statistics
import sys
import threading
import time
from collections.abc import Callable, Iterator
from dataclasses import replace

import pytest

from backend.core.capabilities import Capability
from backend.core.drivers import Command
from backend.core.snapshot import LinkState, RobotSnapshot, StopPhase
from backend.core.state_machine import (
    COMMAND_CAPABILITY,
    CommandKind,
    RobotState,
    StateInputs,
    derive_state,
)
from backend.sim import FakeRobot
from tests.conftest import CoreFactory, CoreRig, FakeRobotFactory
from tests.support import wait_until

READ_ONLY = {"robotmode", "geterrorid"}


@pytest.fixture(params=[1, 2], ids=["one-robot", "two-robots"])
def rigs(request: pytest.FixtureRequest, core_factory: CoreFactory) -> list[CoreRig]:
    """One or two cores, each on its own fake robot, all started."""
    return [core_factory(robot_id=f"r{i}") for i in range(request.param)]


def wait_for_state(rig: CoreRig, state: RobotState, timeout_s: float = 3.0) -> RobotSnapshot:
    wait_until(lambda: rig.core.snapshot().state is state, timeout_s, f"state {state.value}")
    return rig.core.snapshot()


def command(kind: CommandKind, robot_id: str = "r0", **params: object) -> Command:
    return Command(robot_id, kind, params, "operator", "client-1")


def inputs_of(snap: RobotSnapshot) -> StateInputs:
    """The derivation's inputs as they can be read back from a published snapshot."""
    packet = snap.feedback.packet if snap.feedback is not None else None
    assert packet is not None
    control = snap.control
    return StateInputs(
        dashboard=snap.dashboard,
        feedback_link=snap.feedback_link,
        robot_type_ok=packet.robot_type == 3,
        robot_mode=packet.robot_mode,
        error_status=packet.error_status,
        run_queued_cmd=packet.run_queued_cmd,
        session_enabled=control.session_enabled,
        stop_latched=control.stop.latched,
        stop_cause=control.stop.cause,
        external_latched=control.external_latched,
        external_reason=control.external_reason,
        drag_ours=control.drag_ours,
        stream_active=control.motion is not None,
        queue_move_active=False,
        in_settle_time=False,
    )


# -- criterion 1 ----------------------------------------------------------------------------------


def test_reaches_disabled_within_a_second_with_both_links_up(core_factory: CoreFactory) -> None:
    rig = core_factory(start=False)
    started = time.perf_counter()
    rig.core.start()
    wait_for_state(rig, RobotState.DISABLED, 1.0)
    assert time.perf_counter() - started < 1.0
    snap = rig.core.snapshot()
    assert snap.dashboard.state is LinkState.UP
    assert snap.feedback_link.state is LinkState.UP
    assert snap.dashboard.reason is None
    assert snap.feedback_link.reason is None
    assert snap.reason is None
    assert snap.message == "The arm is disabled; its brakes are on."
    assert snap.robot_id == "cr3"


def test_decoded_values_equal_the_fake_robots(
    core_factory: CoreFactory, fake_robot_factory: FakeRobotFactory
) -> None:
    fake = fake_robot_factory()
    fake.set_joints((10.5, -20.25, 30.125, 40.0, -50.5, 60.75))
    fake.set_digital_inputs(0xA5)
    fake.set_digital_outputs(0x5A)
    fake.set_payload(1.25, 1.0, 2.0, 3.0)
    rig = core_factory(fake)
    wait_for_state(rig, RobotState.DISABLED)
    truth = fake.snapshot()
    view = rig.core.snapshot().feedback
    assert view is not None
    packet = view.packet
    assert packet.q_actual_deg == pytest.approx(truth.joints_deg, abs=1e-9)
    assert packet.tool_vector_actual == pytest.approx(truth.tool_pose, abs=1e-9)
    assert packet.robot_mode == truth.robot_mode == 4
    assert packet.digital_inputs == 0xA5
    assert packet.digital_outputs == 0x5A
    assert packet.speed_scaling == truth.speed_ratio
    assert (packet.load_kg, packet.center_x_mm, packet.center_y_mm, packet.center_z_mm) == (
        1.25,
        1.0,
        2.0,
        3.0,
    )
    assert packet.robot_type == 3


def test_packet_rate_is_125_hz(rigs: list[CoreRig]) -> None:
    for rig in rigs:
        wait_until(
            lambda rig=rig: rig.core.snapshot().health.packets_total >= 200, 3.0, "200 packets"
        )
    for rig in rigs:
        assert rig.core.snapshot().health.packet_rate_hz == pytest.approx(125.0, abs=5.0)


@pytest.mark.serial
def test_health_counts_a_clean_stream(rigs: list[CoreRig]) -> None:
    for rig in rigs:
        wait_until(lambda rig=rig: rig.core.snapshot().health.packets_total >= 150, 3.0, "packets")
        health = rig.core.snapshot().health
        assert health.resync_events == 0
        assert health.bytes_discarded == 0
        assert health.backlog_events == 0
        assert health.timestamp_regressions == 0
        assert health.clock_steps == 0
        assert health.exchange_failures == 0
        assert health.feedback_connections == 1
        assert health.dashboard_connections == 1
        assert health.exchanges_total >= 2


# -- criterion 2 ----------------------------------------------------------------------------------


def test_only_read_only_queries_are_sent_and_the_motion_port_stays_closed(
    rigs: list[CoreRig],
) -> None:
    for rig in rigs:
        wait_until(lambda rig=rig: rig.core.snapshot().health.packets_total >= 50, 3.0)
    time.sleep(1.3)  # long enough for the slow refresh
    for rig in rigs:
        received = rig.fake.received()
        assert {r.name for r in received} <= READ_ONLY
        assert {r.name for r in received} >= READ_ONLY
        assert all(r.port == "dashboard" for r in received)
        snap = rig.fake.snapshot()
        assert snap.connections_total["motion"] == 0
        assert snap.unmodelled_commands == ()
        # the exact connection counts belong to the link tests: a reconnect under load is not
        # what this test is about, but a connection must have been made on both ports
        assert snap.connections_total["dashboard"] >= 1
        assert snap.connections_total["feedback"] >= 1


# -- criterion 3 ----------------------------------------------------------------------------------


def test_every_snapshot_is_self_consistent(rigs: list[CoreRig]) -> None:
    rig = rigs[0]
    wait_for_state(rig, RobotState.DISABLED)
    stop = threading.Event()
    problems: list[str] = []
    seen: dict[int, RobotSnapshot] = {}
    last_seq = 0

    def poll() -> None:
        nonlocal last_seq
        while not stop.is_set():
            snap = rig.core.snapshot()
            if snap.seq < last_seq:
                problems.append(f"seq went back: {last_seq} -> {snap.seq}")
            last_seq = snap.seq
            if snap.seq in seen and seen[snap.seq] is not snap and seen[snap.seq] != snap:
                problems.append(f"two different snapshots with seq {snap.seq}")
            seen[snap.seq] = snap
            if snap.dashboard.state is LinkState.UP and snap.feedback_link.state is LinkState.UP:
                derived = derive_state(inputs_of(snap))
                if (snap.state, snap.reason) != derived:
                    problems.append(f"{(snap.state, snap.reason)} != {derived}")
            time.sleep(0.0005)

    thread = threading.Thread(target=poll, daemon=True)
    thread.start()
    time.sleep(0.3)
    rig.fake.set_power(powered=True, enabled=True)
    time.sleep(0.3)
    rig.fake.set_alarms(controller=[17])
    time.sleep(0.4)
    rig.fake.set_alarms()
    time.sleep(0.3)
    stop.set()
    thread.join(timeout=3)
    assert problems == []
    assert len(seen) > 20
    states = {s.state for s in seen.values()}
    assert {RobotState.DISABLED, RobotState.ERROR} <= states


def test_snapshot_never_blocks(rigs: list[CoreRig]) -> None:
    rig = rigs[0]
    wait_for_state(rig, RobotState.DISABLED)
    durations: list[int] = []

    def hammer() -> None:
        snapshot = rig.core.snapshot
        clock = time.perf_counter_ns
        for _ in range(100_000):
            t0 = clock()
            snapshot()
            durations.append(clock() - t0)

    thread = threading.Thread(target=hammer)
    thread.start()
    thread.join(timeout=60)
    assert len(durations) == 100_000
    assert statistics.median(durations) < 1_000_000  # core.md 4.6; the median, not the maximum


def test_seq_rises_while_packets_arrive(rigs: list[CoreRig]) -> None:
    rig = rigs[0]
    wait_for_state(rig, RobotState.DISABLED)
    first = rig.core.snapshot().seq
    time.sleep(0.3)
    assert rig.core.snapshot().seq > first


# -- criterion 8: alarms --------------------------------------------------------------------------


def test_alarms_are_fetched_within_half_a_second_of_the_error_flag(
    core_factory: CoreFactory,
) -> None:
    rig = core_factory(alarm_refresh_s=30.0)  # the slow refresh cannot be what finds it
    wait_for_state(rig, RobotState.DISABLED)
    assert rig.core.snapshot().alarms.described == ()
    rig.fake.set_alarms(controller=[17], servo={2: [3]})
    started = time.perf_counter()
    wait_until(
        lambda: (
            rig.core.snapshot().alarms.error_ids is not None
            and bool(rig.core.snapshot().alarms.described)
        ),
        0.5,
    )
    assert time.perf_counter() - started < 0.5
    # The state follows the feedback packets, not the alarm fetch: wait for it, do not sample it.
    wait_for_state(rig, RobotState.ERROR, 3.0)
    snap = rig.core.snapshot()
    assert snap.state is RobotState.ERROR
    assert snap.message == "The robot has 2 alarm(s). See the alarm list."
    ids = snap.alarms.error_ids
    assert ids is not None
    assert ids.controller == (17,)
    assert ids.servo[1] == (3,)
    assert len(snap.alarms.described) == 2
    assert {d.info.alarm_id for d in snap.alarms.described} == {17, 3}
    assert snap.alarms.flag_mismatch is False
    assert snap.alarms.t_ns is not None
    # and fetched again when it goes away, in the other direction
    rig.fake.set_alarms()
    wait_until(lambda: rig.core.snapshot().alarms.described == (), 0.5)
    wait_for_state(rig, RobotState.DISABLED, 1.0)


def test_alarms_are_refreshed_every_alarm_refresh_s(core_factory: CoreFactory) -> None:
    rig = core_factory(alarm_refresh_s=0.5)
    wait_for_state(rig, RobotState.DISABLED)
    rig.fake.clear_received()
    time.sleep(2.2)
    fetches = [r for r in rig.fake.received() if r.name == "geterrorid"]
    assert 3 <= len(fetches) <= 6  # one per 0.5 s


def test_one_alarms_event_per_change_and_polls_do_not_flood_the_log(
    core_factory: CoreFactory,
) -> None:
    rig = core_factory(alarm_refresh_s=0.5)
    wait_for_state(rig, RobotState.DISABLED)
    time.sleep(0.8)
    events, _ = rig.events.since(0, limit=1000)
    baseline_alarms = [e for e in events if e.kind == "alarms"]
    baseline_exchange = len([e for e in events if e.kind == "exchange"])
    time.sleep(2.0)  # four unchanged polls
    events, _ = rig.events.since(0, limit=1000)
    assert len([e for e in events if e.kind == "alarms"]) == len(baseline_alarms)
    assert (
        len([e for e in events if e.kind == "exchange"]) == baseline_exchange
    )  # unchanged polls: no event
    rig.fake.set_alarms(controller=[17])
    wait_for_state(rig, RobotState.ERROR)
    time.sleep(0.8)
    rig.fake.set_alarms()
    wait_for_state(rig, RobotState.DISABLED)
    time.sleep(0.5)
    events, _ = rig.events.since(0, limit=1000)
    alarms = [e for e in events if e.kind == "alarms"]
    assert len(alarms) == len(baseline_alarms) + 2  # one for the appearance, one for the clearing
    assert all(e.robot_id == "cr3" for e in alarms)


# -- criterion 10 ---------------------------------------------------------------------------------

# Phases 2 (M4) and 3 (M5) implemented `power`, `jog` and `step`; M6 implements `points`, `goto`
# (T6.8), `drag` (T6.9) and the gripper (T6.11) in the core: every command is implemented now.
IMPLEMENTED = (
    None,
    Capability.MONITOR,
    Capability.POWER,
    Capability.JOG,
    Capability.STEP,
    Capability.POINTS,
    Capability.GOTO,
    Capability.DRAG,
    Capability.GRIPPER,
)
GRIPPER_KINDS = [k for k in CommandKind if COMMAND_CAPABILITY[k] is Capability.GRIPPER]
PHASE_4 = [
    k
    for k in CommandKind
    if COMMAND_CAPABILITY[k] in (Capability.POINTS, Capability.GOTO, Capability.DRAG)
]
PHASE_3_MOTION = [
    k for k in CommandKind if COMMAND_CAPABILITY[k] in (Capability.JOG, Capability.STEP)
]


def test_every_command_is_implemented() -> None:
    assert [k for k in CommandKind if COMMAND_CAPABILITY[k] not in IMPLEMENTED] == []


def test_the_gripper_commands_without_an_end_effector_are_refused_and_change_nothing(
    rigs: list[CoreRig],
) -> None:
    """M6 section 8.3 and core.md 7.3 (guards G10 and G13): on a robot with no end effector
    configured every gripper command is refused `no_end_effector`, changes nothing and sends
    nothing to the robot."""
    rig = rigs[0]
    wait_for_state(rig, RobotState.DISABLED)
    rig.fake.clear_received()
    before = rig.core.snapshot().control
    assert len(GRIPPER_KINDS) == 4
    params = {
        CommandKind.GRIPPER_HOME: {"confirmation_ok": True},
        CommandKind.GRIPPER_MOVE: {"opening_permille": 500, "force_percent": None},
        CommandKind.GRIPPER_SET_FORCE: {"force_percent": 50},
    }
    for kind in GRIPPER_KINDS:
        result = rig.core.submit(command(kind, "r0", **params.get(kind, {})))
        assert (result.accepted, result.code) == (False, "no_end_effector"), kind
        assert result.operation_id is None
    time.sleep(0.2)
    after = rig.core.snapshot().control
    for field in (
        "session_enabled",
        "session_epoch",
        "stop",
        "external_latched",
        "operation",
        "motion",
        "drag_ours",
    ):
        assert getattr(after, field) == getattr(before, field), field
    assert {r.name for r in rig.fake.received()} <= READ_ONLY
    assert rig.core.snapshot().state is RobotState.DISABLED
    assert rig.core.snapshot().end_effector is None


def test_in_a_disabled_arm_only_save_point_of_the_phase_4_commands_is_accepted_and_nothing_is_sent(
    rigs: list[CoreRig],
) -> None:
    """core.md 7.3 (M6): in DISABLED `save_point` is allowed (guard G9: fresh feedback, at rest)
    and returns the position without changing anything; `plan_goto`, `drag_start` and `drag_stop`
    are refused by the state table. None of them changes the control record or sends a command
    to the robot."""
    rig = rigs[0]
    wait_for_state(rig, RobotState.DISABLED)
    wait_until(lambda: rig.core.snapshot().control.at_rest, 3.0, "the arm at rest")
    rig.fake.clear_received()
    before = rig.core.snapshot().control
    for kind in PHASE_4:
        result = rig.core.submit(command(kind, "r0"))
        expected = (True, None) if kind is CommandKind.SAVE_POINT else (False, "state_refused")
        assert (result.accepted, result.code) == expected, (kind, result)
        assert result.operation_id is None
        if kind is CommandKind.SAVE_POINT:
            joints = dict(result.data or {})["joints_deg"]
            assert len(joints) == 6
            assert (
                max(abs(a - b) for a, b in zip(joints, rig.fake.snapshot().joints_deg, strict=True))
                < 1e-6
            )
    assert {k.value for k in PHASE_4} == {"plan_goto", "save_point", "drag_start", "drag_stop"}
    time.sleep(0.2)
    after = rig.core.snapshot().control
    for field in (
        "session_enabled",
        "session_epoch",
        "stop",
        "external_latched",
        "operation",
        "motion",
        "drag_ours",
    ):
        assert getattr(after, field) == getattr(before, field), field
    assert {r.name for r in rig.fake.received()} <= READ_ONLY
    assert rig.core.snapshot().state is RobotState.DISABLED


def test_phase_3_motion_commands_are_refused_by_the_state_in_a_disabled_arm_and_change_nothing(
    rigs: list[CoreRig],
) -> None:
    # Phase 3 is implemented: `jog_start`, `plan_step` and `run_plan` are no longer
    # `not_implemented`; in DISABLED the command table refuses them `state_refused`.
    rig = rigs[0]
    wait_for_state(rig, RobotState.DISABLED)
    rig.fake.clear_received()
    before = rig.core.snapshot().control
    for kind in PHASE_3_MOTION:
        result = rig.core.submit(command(kind, "r0"))
        assert (result.accepted, result.code) == (False, "state_refused"), kind
        assert result.operation_id is None
    time.sleep(0.2)
    after = rig.core.snapshot().control
    for field in ("session_enabled", "session_epoch", "stop", "external_latched", "operation"):
        assert getattr(after, field) == getattr(before, field), field
    assert {r.name for r in rig.fake.received()} <= READ_ONLY
    assert rig.core.snapshot().state is RobotState.DISABLED


def test_commands_without_capability_and_refresh_alarms_are_accepted(
    core_factory: CoreFactory,
) -> None:
    rig = core_factory(robot_id="r0")
    wait_for_state(rig, RobotState.DISABLED)
    for kind in (CommandKind.MOTION_HEARTBEAT, CommandKind.MOTION_STOP):
        assert rig.core.submit(command(kind)).accepted is True  # no effect: no motion is active
    rig.fake.clear_received()
    result = rig.core.submit(command(CommandKind.REFRESH_ALARMS))
    assert (result.accepted, result.code) == (True, None)
    wait_until(
        lambda: any(r.name == "geterrorid" for r in rig.fake.received()), 1.0, "GetErrorID()"
    )


def test_stop_without_power_phase_clears_the_latch_itself_once_the_arm_is_at_rest(
    core_factory: CoreFactory,
) -> None:
    """The Phase 1 rule applies only to a robot whose `power` capability is not available."""
    rig = core_factory(
        robot_id="r0",
        granted=frozenset({Capability.MONITOR, Capability.RECORD}),
        simulated=False,
    )
    wait_for_state(rig, RobotState.DISABLED)
    result = rig.core.submit(command(CommandKind.STOP))
    assert result.accepted is True
    assert result.code is None
    assert result.state is not None
    # Nothing can clear the latch without Phase 2, so the server does it once the arm rests.
    wait_until(lambda: not rig.core.snapshot().control.stop.latched, 3.0, "latch cleared at rest")
    assert rig.core.snapshot().state is RobotState.DISABLED
    assert {r.name for r in rig.fake.received()} <= READ_ONLY  # a stop sends nothing in Phase 1


def test_stop_with_power_phase_keeps_the_latch_until_clear_stop(
    core_factory: CoreFactory,
) -> None:
    rig = core_factory(robot_id="r0")
    wait_for_state(rig, RobotState.DISABLED)
    assert rig.core.submit(command(CommandKind.STOP)).accepted is True
    assert rig.core.snapshot().control.stop.latched is True
    wait_until(lambda: rig.core.snapshot().control.stop.phase is StopPhase.AT_REST, 3.0, "at_rest")
    time.sleep(0.3)
    assert rig.core.snapshot().control.stop.latched is True  # only clear_stop releases it
    assert rig.core.submit(command(CommandKind.CLEAR_STOP)).accepted is True
    wait_until(lambda: not rig.core.snapshot().control.stop.latched, 3.0, "latch cleared")


def test_refresh_alarms_is_refused_while_the_dashboard_is_down(core_factory: CoreFactory) -> None:
    rig = core_factory(start=False, robot_id="r0")
    rig.fake.set_listening("dashboard", False)
    rig.core.start()
    wait_until(
        lambda: (
            rig.core.snapshot().dashboard.state is not LinkState.UP
            and rig.core.snapshot().dashboard.reason == "refused"
        ),
        3.0,
    )
    result = rig.core.submit(command(CommandKind.REFRESH_ALARMS))
    assert (result.accepted, result.code) == (False, "dashboard_down")


def test_without_monitor_the_unit_opens_no_socket_and_reports_phase_locked(
    core_factory: CoreFactory, fake_robot: FakeRobot
) -> None:
    rig = core_factory(fake_robot, robot_id="r0", granted=frozenset(), simulated=False)
    time.sleep(0.5)
    snap = rig.core.snapshot()
    assert snap.state is RobotState.DISCONNECTED
    assert snap.reason == "phase_locked"
    assert snap.dashboard.reason == "phase_locked"
    assert snap.message.startswith("Phase 0 has not been passed on this robot")
    totals = fake_robot.snapshot().connections_total
    assert totals == {"dashboard": 0, "motion": 0, "feedback": 0}
    assert fake_robot.received() == ()
    result = rig.core.submit(command(CommandKind.REFRESH_ALARMS))
    assert result.accepted is False
    assert result.code == "phase_locked"
    statuses = {s.capability: s for s in rig.core.capability_statuses()}
    assert statuses[Capability.MONITOR].reason == "phase_locked"
    assert statuses[Capability.RECORD].reason == "phase_locked"
    rig.core.stop()


def test_capability_statuses_of_a_simulated_core_in_m6(core_factory: CoreFactory) -> None:
    rig = core_factory()
    statuses = {s.capability: s for s in rig.core.capability_statuses()}
    assert [s.capability for s in rig.core.capability_statuses()] == list(Capability)
    for cap in (Capability.MONITOR, Capability.RECORD, Capability.POWER):
        assert statuses[cap].available
        assert statuses[cap].reason is None
    # no joint limits configured in this rig: the capabilities that need them (core.md 3.1; M6
    # adds `drag`) are implemented and unlocked but not available
    for cap in (Capability.JOG, Capability.STEP, Capability.GOTO, Capability.DRAG):
        assert statuses[cap].implemented is True
        assert statuses[cap].unlocked is True
        assert statuses[cap].available is False
        assert statuses[cap].reason == "limits_not_configured"
    assert statuses[Capability.POINTS].available is True  # points need no limits
    assert statuses[Capability.POINTS].reason is None
    for cap in Capability:
        assert statuses[cap].implemented is True, cap
        assert statuses[cap].unlocked is True, cap  # a simulated robot has everything unlocked
    # no end effector configured in this rig (core.md 3.1: `no_end_effector`)
    assert statuses[Capability.GRIPPER].available is False
    assert statuses[Capability.GRIPPER].reason == "no_end_effector"


# -- criterion 11 ---------------------------------------------------------------------------------


def core_threads(robot_id: str) -> list[str]:
    return [
        t.name
        for t in threading.enumerate()
        if t.name.startswith("cr3-") and t.name.endswith(f"-{robot_id}")
    ]


def open_fds() -> int | None:
    if not sys.platform.startswith("linux"):
        return None
    return len(os.listdir("/proc/self/fd"))  # noqa: PTH208


def test_threads_are_named_and_daemon(core_factory: CoreFactory) -> None:
    rig = core_factory(robot_id="r7")
    wait_for_state(rig, RobotState.DISABLED)
    names = core_threads("r7")
    assert {"cr3-fb-r7", "cr3-dash-r7", "cr3-sup-r7"} <= set(names)
    for thread in threading.enumerate():
        if thread.name in names:
            assert thread.daemon


@pytest.mark.parametrize("state_setup", ["healthy", "alarm", "powered_off", "dead_robot"])
def test_stop_returns_within_three_seconds_in_every_state(
    core_factory: CoreFactory, state_setup: str
) -> None:
    rig = core_factory(robot_id="r9", alarm_refresh_s=0.5)
    wait_for_state(rig, RobotState.DISABLED)
    if state_setup == "alarm":
        rig.fake.set_alarms(controller=[17])
        wait_for_state(rig, RobotState.ERROR)
    elif state_setup == "powered_off":
        rig.fake.set_power(powered=False, enabled=False)
        wait_for_state(rig, RobotState.POWERED_OFF)
    elif state_setup == "dead_robot":
        rig.fake.set_listening("dashboard", False)
        rig.fake.set_listening("feedback", False)
        rig.fake.drop_connections("dashboard")
        rig.fake.drop_connections("feedback")
        wait_until(lambda: rig.core.snapshot().state is RobotState.DISCONNECTED, 3.0)
    started = time.perf_counter()
    rig.core.stop(timeout_s=3.0)
    assert time.perf_counter() - started < 3.0
    assert core_threads("r9") == []
    wait_until(
        lambda: sum(rig.fake.snapshot().connections_open.values()) == 0, 2.0, "all sockets closed"
    )


def test_stop_is_idempotent_and_a_never_started_core_can_be_stopped(
    core_factory: CoreFactory,
) -> None:
    rig = core_factory(start=False)
    rig.core.stop()
    rig.core.stop()
    started = core_factory()
    wait_for_state(started, RobotState.DISABLED)
    started.core.stop()
    started.core.stop()


def test_thirty_start_stop_cycles_leak_nothing(
    core_factory: CoreFactory, fake_robot: FakeRobot
) -> None:
    baseline_threads = {t.ident for t in threading.enumerate()}
    # one warm-up cycle so lazily created process-wide state exists before counting
    warm = core_factory(fake_robot, robot_id="cyc")
    wait_until(lambda: warm.core.snapshot().health.packets_total > 0, 3.0)
    warm.core.stop()
    fds_before = open_fds()
    for _ in range(30):
        rig = core_factory(fake_robot, robot_id="cyc")
        wait_until(lambda rig=rig: rig.core.snapshot().health.packets_total > 0, 3.0)
        rig.core.stop(timeout_s=3.0)
        assert core_threads("cyc") == []
    leaked = [
        t.name
        for t in threading.enumerate()
        if t.ident not in baseline_threads and t.name.startswith("cr3-")
    ]
    assert leaked == []
    wait_until(
        lambda: sum(fake_robot.snapshot().connections_open.values()) == 0, 2.0, "all sockets closed"
    )
    fds_after = open_fds()
    if fds_before is not None and fds_after is not None:
        assert fds_after <= fds_before + 2


# -- criterion 12 ---------------------------------------------------------------------------------


def test_two_cores_run_side_by_side_with_independent_state(core_factory: CoreFactory) -> None:
    a = core_factory(robot_id="a")
    b = core_factory(robot_id="b")
    wait_for_state(a, RobotState.DISABLED)
    wait_for_state(b, RobotState.DISABLED)
    a.fake.set_alarms(controller=[17])
    wait_for_state(a, RobotState.ERROR)
    time.sleep(0.3)
    assert b.core.snapshot().state is RobotState.DISABLED
    b.fake.set_power(powered=False, enabled=False)
    wait_for_state(b, RobotState.POWERED_OFF)
    assert a.core.snapshot().state is RobotState.ERROR
    a.fake.set_listening("feedback", False)
    a.fake.drop_connections("feedback")
    wait_until(lambda: a.core.snapshot().state is RobotState.DISCONNECTED, 3.0)
    assert b.core.snapshot().state is RobotState.POWERED_OFF
    assert b.core.snapshot().feedback_link.state is LinkState.UP
    assert a.core.snapshot().robot_id == "a"
    assert b.core.snapshot().robot_id == "b"
    assert a.fake.snapshot().connections_total["dashboard"] == 1
    assert {r.name for r in b.fake.received()} <= READ_ONLY


def test_replaced_snapshot_is_a_value(core_factory: CoreFactory) -> None:
    rig = core_factory()
    wait_for_state(rig, RobotState.DISABLED)
    snap = rig.core.snapshot()
    with pytest.raises(AttributeError):
        snap.state = RobotState.ERROR  # type: ignore[misc]
    assert replace(snap, seq=snap.seq + 1).seq == snap.seq + 1


def iterate(function: Callable[[], object], count: int) -> Iterator[object]:
    for _ in range(count):
        yield function()
