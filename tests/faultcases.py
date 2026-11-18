"""The faults of a stream, injected through the fake robot, and the one runner that checks them.

Each case says how the fault is made on the fake robot, how it is undone, and what the
specification requires of the product: the motion's end reason and fault (`motion.md` 6 and 7,
ruling 57c), whether Stop is latched and with which cause (`motion.md` 6, `core.md` 7.5,
ruling 60), and from which moment no `ServoJ` may arrive any more:

- `soft`: a fault of `motion.md` 6. The loop makes its planned stop and holds; `ServoJ` keeps
  arriving until the stream ends, and none arrives more than one tick after the motion's end.
- `packet`: a hard gate failure the product sees in the next feedback packet (alarm, E-stop,
  disable, queue stopped). No `ServoJ` arrives more than one packet plus one tick after the fault
  was made (`motion.md` 7, T5.10 criterion 6 as amended by ruling 60).
- `link`: a lost link (a session reset). No `ServoJ` arrives more than one tick after the product
  declared the link down (its own `link` event).
- `motion_link`: the motion connection is gone; nothing can arrive after the fault.
- `not_read`: the fake robot stops reading the motion port; nothing is read after the fault.
- `release`: an ordinary end with no fault (lock lost); like `soft`.

Every case then checks that the fake arm comes to rest, that the latch is as specified, and that
the next motion works after the operator's recovery.
"""

from __future__ import annotations

import time
from collections.abc import Callable
from dataclasses import dataclass
from typing import Literal

from backend.core.events import Event
from tests.motionrig import (
    ONE_TICK_AFTER_PACKET_S,
    ONE_TICK_S,
    STALE_SILENCE_S,
    MotionRig,
    guard_window_deg,
    ms,
    parse_servoj,
)
from tests.support import wait_until

Ending = Literal["soft", "packet", "link", "motion_link", "not_read", "release"]
Latch = Literal["fault", "any", "none", "gate_failed"]
Phase = Literal["mid_jog", "mid_step", "first_tick", "stopping"]

# Every fault name of motion.md 6, plus `stop_overrun` (ruling 50).
MOTION_FAULTS = frozenset(
    {
        "stale_feedback",
        "gate_failed",
        "guard_violation",
        "tracking_error",
        "stalled",
        "tool_speed",
        "servoj_rejected",
        "motion_link_lost",
        "loop_stalled",
        "not_settled",
        "generator_error",
        "orientation_check",
        "stop_overrun",
    }
)

STEP_FRACTION = 0.1  # a 10 mm step then takes about 1 s
FEEDBACK_SLACK_S = 0.1  # the reader's one empty read and the supervisor's cycle
INJECT_AFTER_S = 0.3


def _nothing(rig: MotionRig) -> None:
    pass


def _jump_j2(rig: MotionRig) -> None:
    joints = list(rig.joints())
    joints[1] += 5.0
    rig.fake.set_joints(joints)


def _undo_not_read(rig: MotionRig) -> None:
    # The unread commands are discarded with the connection, as a restart of the controller's
    # motion port would; then the port reads again (see the report: reading them later would
    # execute stale targets).
    rig.fake.drop_connections("motion")
    rig.fake.faults.motion_no_read = False


def _set(attribute: str, value: object) -> Callable[[MotionRig], None]:
    def apply(rig: MotionRig) -> None:
        setattr(rig.fake.faults, attribute, value)

    return apply


@dataclass(frozen=True)
class FaultCase:
    name: str
    inject: Callable[[MotionRig], None]
    ending: Ending
    faults: frozenset[str]  # the motion record's allowed fault names; empty: no fault
    latch: Latch
    undo: Callable[[MotionRig], None] = _nothing
    port: str | None = None  # for `link`: the link whose loss is the session reset
    undo_at_end: bool = False  # undo as soon as the motion has ended
    end_reason: str = "fault"
    release_reason: str | None = None  # for `release`: the reason given with motion_stop
    stale: bool = False  # freshness fails: targets must stay near the last fresh position

    def __str__(self) -> str:
        return self.name


ANY_FAULT = MOTION_FAULTS | {"aborted", "session", "session_reset"}

FROZEN = FaultCase(
    "frozen_follower",
    _set("follower_frozen", True),
    "soft",
    frozenset({"tracking_error", "stalled"}),
    "fault",
    undo=_set("follower_frozen", False),
)
LAGGING = FaultCase(
    "arm_drifts_off_target",
    _set("follower_tau_factor", 8.0),
    "soft",
    frozenset({"tracking_error"}),
    "fault",
    undo=_set("follower_tau_factor", 1.0),
)
JUMP = FaultCase("arm_jumps", _jump_j2, "soft", frozenset({"guard_violation"}), "fault")
MOTION_LINK = FaultCase(
    "motion_link_dropped",
    lambda rig: rig.fake.drop_connections("motion"),
    "motion_link",
    frozenset({"motion_link_lost"}),
    "fault",
)
SERVOJ_ERROR = FaultCase(
    "servoj_error_reply",
    _set("servoj_error_after", 1),
    "soft",
    frozenset({"servoj_rejected"}),
    "fault",
    undo=_set("servoj_error_after", None),
)
NOT_READ = FaultCase(
    "motion_port_not_read",
    _set("motion_no_read", True),
    "not_read",
    frozenset({"tracking_error", "stalled", "motion_link_lost"}),
    "fault",
    undo=_undo_not_read,
)
ALARM = FaultCase(
    "alarm",
    lambda rig: rig.fake.set_alarms(controller=[22]),
    "packet",
    ANY_FAULT,
    "any",
)
ESTOP = FaultCase(
    "estop",
    lambda rig: rig.fake.press_estop(),
    "packet",
    ANY_FAULT,
    "any",
    undo=lambda rig: rig.fake.release_estop(),
)
DISABLED = FaultCase(
    "disabled_from_outside",
    lambda rig: rig.fake.set_power(powered=True, enabled=False),
    "packet",
    ANY_FAULT,
    "gate_failed",
)
QUEUE = FaultCase(
    "queue_stopped",
    lambda rig: rig.fake.set_queue(running=False, paused=False),
    "packet",
    ANY_FAULT,
    "gate_failed",
)
DASHBOARD = FaultCase(
    "dashboard_link_dropped",
    lambda rig: rig.fake.drop_connections("dashboard"),
    "link",
    ANY_FAULT,
    "any",
    port="dashboard",
)
LOCK_LOST = FaultCase(
    "lock_lost",
    _nothing,
    "release",
    frozenset(),
    "none",
    end_reason="lock_lost",
    release_reason="lock_lost",
)
FEEDBACK_SILENT = FaultCase(
    "feedback_silent",
    _set("feedback_silent", True),
    "link",
    frozenset({"stale_feedback"}),
    "fault",
    port="feedback",
    undo=_set("feedback_silent", False),
    undo_at_end=True,
)
FEEDBACK_TIMESTAMP_FROZEN = FaultCase(
    "feedback_timestamp_frozen",
    _set("feedback_timestamp_frozen", True),
    "soft",
    frozenset({"stale_feedback"}),
    "fault",
    undo=_set("feedback_timestamp_frozen", False),
    undo_at_end=True,
    stale=True,
)
FEEDBACK_DELAYED = FaultCase(
    "feedback_delayed",
    _set("feedback_delay_s", 0.12),
    "soft",
    frozenset({"stale_feedback"}),
    "fault",
    undo=_set("feedback_delay_s", 0.0),
    undo_at_end=True,
    stale=True,
)
FEEDBACK_PAUSED = FaultCase(
    "feedback_paused_then_backlog",
    _set("feedback_pause_s", 0.2),
    "soft",
    frozenset({"stale_feedback"}),
    "fault",
    stale=True,
)
FEEDBACK_DROPPED = FaultCase(
    "feedback_link_dropped",
    lambda rig: rig.fake.drop_connections("feedback"),
    "link",
    ANY_FAULT,
    "any",
    port="feedback",
)


@dataclass
class Started:
    motion_id: str
    start_ns: int
    joint_speed_deg_s: float  # of the leading joint at cruise (J1 for the jogs here)


def start_jog(rig: MotionRig) -> Started:
    start_ns = time.perf_counter_ns()
    motion_id, result = rig.jog(1, 1)
    assert result.accepted, result
    return Started(motion_id, start_ns, 4.5)


def start_step(rig: MotionRig) -> Started:
    rig.set_speed(STEP_FRACTION)
    plan_id = rig.plan_step("x", 1, 10.0)
    start_ns = time.perf_counter_ns()
    motion_id, result = rig.run_plan(plan_id)
    assert result.accepted, result
    return Started(motion_id, start_ns, 0.0)


def _wait_new_packet(rig: MotionRig) -> None:
    """Return just after a new packet reached the core, so the next one is about 8 ms away."""
    seq = rig.snap().health.packets_total
    wait_until(lambda: rig.snap().health.packets_total > seq, 1.0, "a new packet")


def run_case(rig: MotionRig, case: FaultCase, phase: Phase) -> None:
    """Start a motion, inject the fault at `phase`, check everything, recover, move again."""
    # -- start and inject --------------------------------------------------------------------
    refused = False
    if phase == "first_tick":
        _wait_new_packet(rig)
        t_inject = time.perf_counter_ns()
        case.inject(rig)
        start_ns = time.perf_counter_ns()
        motion_id, result = rig.jog(1, 1)
        if not result.accepted:
            # the product already saw the fault at admission (motion.md 7: not_ready)
            assert result.code in ("not_ready", "state_refused"), result
            refused = True
        started = Started(motion_id, start_ns, 4.5)
    else:
        started = start_step(rig) if phase == "mid_step" else start_jog(rig)
        rig.wait_fake_moving(1, 0.3)
        time.sleep(INJECT_AFTER_S)
        if phase == "stopping":
            rig.release(started.motion_id)
            wait_until(
                lambda: (m := rig.snap().control.motion) is not None and m.status == "stopping",
                1.0,
                "the motion stopping",
            )
        # precondition, from the fake robot's side: the arm is moving under ServoJ right now
        rig.wait_fake_moving(1, 0.3)
        motion = rig.snap().control.motion
        assert motion is not None
        assert motion.motion_id == started.motion_id
        if phase == "stopping":
            assert motion.status == "stopping"
        joints_at_inject = rig.joints()
        _wait_new_packet(rig)
        t_inject = time.perf_counter_ns()
        if case.ending == "release":
            assert case.release_reason is not None
            rig.release(started.motion_id, case.release_reason)
        else:
            case.inject(rig)
    motion_id = started.motion_id

    # -- the motion ends -----------------------------------------------------------------------
    end: Event | None = None
    try:
        if not refused:
            end = rig.wait_motion_end(motion_id, 8.0)
    finally:
        rig.stop_heartbeats()
    if case.undo_at_end:
        case.undo(rig)

    # -- what the fake robot received ----------------------------------------------------------
    after = rig.servojs(t_inject)
    if case.ending == "packet":
        bound_ns = t_inject + int(ONE_TICK_AFTER_PACKET_S * 1e9)
        late = [ms(r.time_ns - t_inject) for r in after if r.time_ns > bound_ns]
        assert not late, f"ServoJ arrived {late} ms after the fault (bound one packet + one tick)"
    elif case.ending == "link":
        assert case.port is not None
        down = rig.link_down_event(case.port, t_inject)
        assert down is not None, f"the {case.port} link never went down"
        if case.port == "feedback" and case.name == "feedback_silent":
            # core.md 4.3: no byte for 0.25 s closes the link (ruling 28: plus one empty read)
            assert ms(down.t_ns - t_inject) <= (STALE_SILENCE_S + FEEDBACK_SLACK_S) * 1000
        bound_ns = down.t_ns + int(ONE_TICK_S * 1e9)
        late = [ms(r.time_ns - down.t_ns) for r in after if r.time_ns > bound_ns]
        assert not late, f"ServoJ arrived {late} ms after the {case.port} link went down"
    elif case.ending == "motion_link":
        assert not after, f"{len(after)} ServoJ arrived after the motion connection was dropped"
    elif case.ending == "not_read":
        late = [ms(r.time_ns - t_inject) for r in after if r.time_ns > t_inject + ONE_TICK_S * 1e9]
        assert not late, f"ServoJ read {late} ms after the port stopped reading"
    if end is not None:
        # nothing at all more than one tick after the motion's end, whatever the ending
        late = [ms(r.time_ns - end.t_ns) for r in after if r.time_ns > end.t_ns + ONE_TICK_S * 1e9]
        assert not late, f"ServoJ arrived {late} ms after the motion ended"
    if case.stale and phase != "first_tick":
        # motion.md 7: while freshness fails the guard measures against the last fresh position,
        # so every target stays within the guard window of where the arm really was
        window = guard_window_deg(started.joint_speed_deg_s) + 0.01
        for r in after:
            target = parse_servoj(r.text)
            for j in range(6):
                assert abs(target[j] - joints_at_inject[j]) <= window, (r.text, joints_at_inject)

    # -- what the product reports --------------------------------------------------------------
    record = rig.record(motion_id) if end is not None else None
    if end is not None and record is not None:
        assert record["end_reason"] == end.data["end_reason"]
        if phase == "stopping" and case.ending != "release":
            # ruling 57c: the end reason says why the motion began to end; the fault what went
            # wrong. The motion began to end with the release.
            assert end.data["end_reason"] in ("released", case.end_reason), end.data
        else:
            assert end.data["end_reason"] == case.end_reason, (end.data, record["fault"])
        if case.faults:
            # motion.md 6: a session reset ends the motion as a fault; ruling 57c: the record's
            # fault says what went wrong whatever the end reason
            assert record["fault"] in case.faults, (
                f"{case.name}: the record's fault is {record['fault']!r} "
                f"(end_reason {record['end_reason']!r}, aborted {record.get('aborted')!r})"
            )
        else:
            assert record["fault"] is None, record["fault"]

    # -- the arm comes to rest and nothing more is sent ----------------------------------------
    if not case.undo_at_end and case.ending != "not_read":
        rig.wait_fake_at_rest(3.0)
    rig.assert_quiet(0.15)

    # -- the latch ----------------------------------------------------------------------------
    stop = rig.snap().control.stop
    if case.latch == "none":
        assert not stop.latched, stop
    elif case.latch == "fault" and record is not None:
        assert stop.latched, (stop, record["fault"])
        assert stop.cause == record["fault"], (stop, record["fault"])
    elif case.latch == "gate_failed" and not refused:
        assert stop.latched, stop
        assert stop.cause == "gate_failed", stop
    elif case.latch in ("any", "fault") and not refused:
        # ruling 60: a hard gate failure during a stream latches Stop, also when the same event
        # resets the session
        assert stop.latched, f"ruling 60: Stop not latched after {case.name} ({stop})"
    if stop.latched and not refused:
        latched = rig.stop_event("latched", started.start_ns)
        assert latched is not None
        assert latched.data["cause"] == stop.cause

    # -- recovery and the next motion ----------------------------------------------------------
    t_undo = time.perf_counter_ns()
    if not case.undo_at_end:
        case.undo(rig)
    if case.ending == "not_read":
        # the product finds the dropped connection at its idle drain, once a second (motion.md 3)
        wait_until(
            lambda: rig.link_down_event("motion", t_undo) is not None,
            2.5,
            "the product to notice the dropped motion connection",
        )
    # An arm that was held (frozen follower) goes on to the target it was last given once it is
    # free again (see the report); the product then sees it move. Let that finish first.
    rig.wait_fake_at_rest(3.0)
    time.sleep(0.3)
    rig.wait_core_at_rest()
    rig.recover()
    rig.jog_works()
