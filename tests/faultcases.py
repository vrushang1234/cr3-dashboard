"""The faults of a stream, injected through the fake robot, and the one runner that checks them.

Each case says how the fault is made on the fake robot, how it is undone, and what the
specification requires of the product: the motion's end reason and fault (`motion.md` 6 and 7,
ruling 57c), the Stop latch and its cause (`motion.md` 6, `core.md` 7.5, rulings 60, 73 and 76),
and from which moment no `ServoJ` may arrive any more:

- `soft`: a fault of `motion.md` 6. Since ruling 76 the stream ends on the next tick; none arrives
  more than one tick after the motion's end.
- `packet`: a hard gate failure the product sees in the next feedback packet (alarm, E-stop,
  disable, queue stopped). No `ServoJ` arrives more than one packet plus one tick after the fault
  was made (`motion.md` 7, T5.10 criterion 6 as amended by ruling 60).
- `link`: a lost link (a session reset). No `ServoJ` arrives more than one tick after the product
  declared the link down (its own `link` event).
- `silent`: the feedback stream falls silent. Freshness (F1, 100 ms) fails first and ends the
  stream; the link is declared down at 0.25 s of silence; no `ServoJ` arrives more than F1 plus
  one tick after the silence began.
- `motion_link`: the motion connection is gone; nothing can arrive after the fault.
- `not_read`: the fake robot stops reading the motion port; nothing is read after the fault.
- `release`: an ordinary end with no fault (lock lost); like `soft`.

Every fault latch (rulings 73, 74 and 76) is checked for its exact cause, for the record's fault
naming the same thing, for `ResetRobot()` at the latch and only once, and for `DisableRobot()`
1.0 s after the latch exactly when the arm cannot be shown at rest. Every case then checks that
the fake arm comes to rest, that undoing the fault moves nothing (the controller's target was
cleared), and that the next motion works after the operator's recovery.
"""

from __future__ import annotations

import time
from collections.abc import Callable
from dataclasses import dataclass
from typing import Literal

from backend.core.events import Event
from backend.core.snapshot import StopPhase
from backend.core.state_machine import CommandKind
from backend.sim.records import ReceivedCommand
from tests.motionrig import (
    F1_STALE_S,
    FAULT_DISABLE_AFTER_S,
    ONE_TICK_AFTER_PACKET_S,
    ONE_TICK_S,
    RUNG_TOLERANCE_S,
    STALE_SILENCE_S,
    MotionRig,
    guard_window_deg,
    ms,
    parse_servoj,
)
from tests.support import wait_until

Ending = Literal["soft", "packet", "link", "silent", "motion_link", "not_read", "release"]
Latch = Literal["fault", "none"]
Phase = Literal["mid_jog", "mid_step", "first_tick", "stopping"]
# Whether the Stop sequence of a fault latch reaches its disable rung (ruling 76): `never` when the
# arm stops at the reset and fresh feedback shows it at rest within 1.0 s; `always` when feedback
# stays silent past 1.0 s (stale data is never at rest); `maybe` when the link may or may not be
# back with the arm shown at rest by then.
DisableRung = Literal["never", "maybe", "always"]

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
# For the faults during the planned stop: a follower twice as slow keeps the stream in its planned
# stop and hold for several hundred ms after the release, so the fault is injected inside it even
# on a loaded machine (the stop profile of a 4.5 deg/s jog lasts only about 0.13 s).
STOPPING_TAU_FACTOR = 2.0

# Ruling 76: the cause the core names when it ends a stream of ours for an event, which is both
# the Stop cause and the motion record's fault. One exact name per case; a wrong name fails.
RULING_76_CAUSE: dict[str, str] = {
    "alarm": "alarm",
    "estop": "alarm",  # ruling 73: "`alarm` for an alarm or the E-stop"
    "disabled_from_outside": "gate_failed",
    "queue_stopped": "gate_failed",
    "dashboard_link_dropped": "dashboard_down",
    "dashboard_link_dropped_at_rest": "dashboard_down",
    "feedback_link_dropped": "stale_feedback",
    "feedback_silent": "stale_feedback",
}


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
    # the motion record's allowed fault names, which are also the Stop cause; empty: no fault.
    # More than one only where the loop's first finding decides (ruling 75).
    faults: frozenset[str]
    latch: Latch
    undo: Callable[[MotionRig], None] = _nothing
    port: str | None = None  # for `link` and `silent`: the link that is lost
    undo_at_end: bool = False  # undo as soon as the motion has ended
    end_reason: str = "fault"
    release_reason: str | None = None  # for `release`: the reason given with motion_stop
    stale: bool = False  # freshness fails: targets must stay near the last fresh position
    disable_rung: DisableRung = "never"
    # For a lost dashboard link (rulings 85 and 114(a)): the fault latch's ResetRobot() is queued
    # while the link is down and written once at the reconnect, whether the arm is still moving
    # then ("moving") or the sequence came to rest first ("at_rest"): it is owed until written.
    reset_at_reconnect: Literal["moving", "at_rest"] | None = None

    def __str__(self) -> str:
        return self.name


def _cause(name: str) -> frozenset[str]:
    return frozenset({RULING_76_CAUSE[name]})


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
    _cause("alarm"),
    "fault",
)
ESTOP = FaultCase(
    "estop",
    lambda rig: rig.fake.press_estop(),
    "packet",
    _cause("estop"),
    "fault",
    undo=lambda rig: rig.fake.release_estop(),
)
DISABLED = FaultCase(
    "disabled_from_outside",
    lambda rig: rig.fake.set_power(powered=True, enabled=False),
    "packet",
    _cause("disabled_from_outside"),
    "fault",
)
QUEUE = FaultCase(
    "queue_stopped",
    lambda rig: rig.fake.set_queue(running=False, paused=False),
    "packet",
    _cause("queue_stopped"),
    "fault",
)


def _drop_dashboard_arm_drifting(rig: MotionRig) -> None:
    # the arm drifts on once its target stops changing, so it is still moving at the reconnect
    rig.fake.faults.follower_ignores_stop_hold = True
    rig.fake.drop_connections("dashboard")


def _drop_dashboard_and_stay_down(rig: MotionRig) -> None:
    # the product cannot reconnect until the undo, by which time the arm is at rest
    rig.fake.set_listening("dashboard", False)
    rig.fake.drop_connections("dashboard")


DASHBOARD = FaultCase(
    "dashboard_link_dropped",
    _drop_dashboard_arm_drifting,
    "link",
    _cause("dashboard_link_dropped"),
    "fault",
    undo=_set("follower_ignores_stop_hold", False),
    port="dashboard",
    disable_rung="maybe",  # DisableRobot() too if the reconnect takes more than 1.0 s
    reset_at_reconnect="moving",
)
DASHBOARD_AT_REST = FaultCase(
    "dashboard_link_dropped_at_rest",
    _drop_dashboard_and_stay_down,
    "link",
    _cause("dashboard_link_dropped_at_rest"),
    "fault",
    undo=lambda rig: rig.fake.set_listening("dashboard", True),
    port="dashboard",
    reset_at_reconnect="at_rest",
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
# The stream stays silent until the Stop sequence has reached its disable rung (ruling 76: the arm
# cannot be shown at rest on stale data), then feedback returns and the sequence ends at rest.
FEEDBACK_SILENT = FaultCase(
    "feedback_silent",
    _set("feedback_silent", True),
    "silent",
    _cause("feedback_silent"),
    "fault",
    port="feedback",
    undo=_set("feedback_silent", False),
    disable_rung="always",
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
    _cause("feedback_link_dropped"),
    "fault",
    port="feedback",
    disable_rung="maybe",  # the product reconnects; DisableRobot unless back and at rest by 1.0 s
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


def _dashboard_reset(rig: MotionRig, case: FaultCase, latched: Event) -> ReceivedCommand | None:
    """Rulings 85 and 114(a) for a fault latch while the dashboard link is down: the reset is
    queued and written once, on the new connection, at the reconnect, also when the sequence
    came to rest before it (the reset of a fault latch is owed until it has been written; rulings
    8 and 19 drop only an operator Stop's commands and `DisableRobot()` once at rest, which
    `tests/faults/test_owed_reset.py` checks). Until then Clear Stop is refused
    `stop_in_progress`."""
    dropped = {r.connection_id for r in rig.dashboard_received() if r.time_ns <= latched.t_ns}

    def reconnected() -> bool:
        return any(r.connection_id not in dropped for r in rig.dashboard_received(latched.t_ns))

    if case.reset_at_reconnect == "moving":
        reset = rig.wait_dashboard("resetrobot", latched.t_ns - int(0.5e9), 4.0)
        assert reset.connection_id not in dropped, "the reset went on the lost connection"
        return reset
    at_rest = rig.wait_stop_event("at_rest", latched.t_ns, timeout_s=6.0)
    assert not reconnected(), "precondition: no reconnect before the sequence was at rest"
    assert not rig.dashboard_named("resetrobot", latched.t_ns - int(0.5e9)), (
        "precondition: the reset was not written before the reconnect"
    )
    refused = rig.submit(CommandKind.CLEAR_STOP)
    assert (refused.accepted, refused.code) == (False, "stop_in_progress"), (
        f"Clear Stop with the fault's reset unwritten: {refused} (ruling 114(a))"
    )
    case.undo(rig)  # the robot listens again: the product reconnects
    wait_until(reconnected, 6.0, "the dashboard reconnect")
    reset = rig.wait_dashboard("resetrobot", latched.t_ns - int(0.5e9), 2.0)
    assert reset.connection_id not in dropped, "the reset went on the lost connection"
    assert reset.time_ns > at_rest.t_ns, "precondition: the sequence was at rest before the reset"
    return reset


def _fault_latch_sequence(rig: MotionRig, case: FaultCase, latched: Event) -> None:
    """Rulings 74 and 76 for a Stop latched by a stream's fault: the sequence starts at the reset
    rung with `ResetRobot()` at the latch, sends it only once, and sends `DisableRobot()` 1.0 s
    after the latch exactly when the arm cannot be shown at rest by then; it ends at rest."""
    # With the dashboard link lost the reset is queued as Stop commands are (ruling 85) and
    # written once at the reconnect, at rest or not (ruling 114(a)).
    reset_now = case.port != "dashboard"
    reset = rig.assert_reset_at_latch(latched) if reset_now else None
    if case.port == "dashboard":
        reset = _dashboard_reset(rig, case, latched)
    if case.disable_rung == "always":
        disable = rig.wait_dashboard("disablerobot", latched.t_ns, FAULT_DISABLE_AFTER_S + 2.0)
        delay_s = (disable.time_ns - latched.t_ns) / 1e9
        assert abs(delay_s - FAULT_DISABLE_AFTER_S) <= RUNG_TOLERANCE_S, (
            f"DisableRobot() {delay_s:.3f} s after the latch (ruling 76: {FAULT_DISABLE_AFTER_S} s)"
        )
        # stale data is never at rest: the sequence cannot end while feedback is silent
        assert rig.stop_event("at_rest", latched.t_ns) is None
        assert rig.snap().control.stop.phase is not StopPhase.AT_REST
        case.undo(rig)  # feedback returns
    at_rest = rig.wait_stop_event("at_rest", latched.t_ns, timeout_s=6.0)
    time.sleep(0.2)  # anything sent twice would have arrived by now
    if reset is not None:
        rig.assert_no_servoj_after(reset)
    resets = rig.dashboard_named("resetrobot", latched.t_ns - int(0.5e9))
    assert len(resets) == 1, [ms(r.time_ns - latched.t_ns) for r in resets]
    disables = rig.dashboard_named("disablerobot", latched.t_ns)
    if case.disable_rung == "never":
        assert not disables, (
            f"DisableRobot() {[ms(d.time_ns - latched.t_ns) for d in disables]} ms after the "
            "latch, though the arm stopped at the reset"
        )
    else:
        assert len(disables) <= 1, disables
        for disable in disables:
            delay_s = (disable.time_ns - latched.t_ns) / 1e9
            assert abs(delay_s - FAULT_DISABLE_AFTER_S) <= RUNG_TOLERANCE_S, delay_s
            assert disable.time_ns <= at_rest.t_ns, "DisableRobot() after the sequence was at rest"


def run_case(rig: MotionRig, case: FaultCase, phase: Phase) -> None:
    """Start a motion, inject the fault at `phase`, check everything, recover, move again."""
    # -- start and inject --------------------------------------------------------------------
    refused = False
    if phase == "stopping":
        rig.fake.faults.follower_tau_factor = STOPPING_TAU_FACTOR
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
            # That the fault was made inside the planned stop is checked on the motion record
            # below (its stop began before and the stream ended after); waiting here for the arm
            # to be seen moving could wait for a moment that has already passed.
        else:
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
    elif case.ending in ("link", "silent"):
        assert case.port is not None
        port = case.port
        # The link event is published by the thread that saw the loss. The stream can end before
        # it (the loop's freshness check sees a silent stream at 100 ms, and a starved reader
        # too), so the event is waited for, not looked up once at the motion's end.
        wait_until(
            lambda: rig.link_down_event(port, t_inject) is not None,
            2.0,
            f"the {port} link to go down",
        )
        down = rig.link_down_event(port, t_inject)
        assert down is not None
        if case.ending == "silent":
            # core.md 4.3: no byte for 0.25 s closes the link (ruling 28: plus one empty read)
            assert ms(down.t_ns - t_inject) <= (STALE_SILENCE_S + FEEDBACK_SLACK_S) * 1000
            # motion.md 7 R9 and ruling 76: freshness (F1) fails first and ends the stream on the
            # next tick; the last packet came just before the silence began
            bound_ns = t_inject + int((F1_STALE_S + ONE_TICK_S) * 1e9)
            late = [ms(r.time_ns - t_inject) for r in after if r.time_ns > bound_ns]
            assert not late, f"ServoJ arrived {late} ms after the silence began (F1 + one tick)"
        bound_ns = down.t_ns + int(ONE_TICK_S * 1e9)
        late = [ms(r.time_ns - down.t_ns) for r in after if r.time_ns > bound_ns]
        assert not late, f"ServoJ arrived {late} ms after the {port} link went down"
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
        if phase == "stopping":
            assert record["stop_begin_ns"] <= t_inject < record["ended_ns"], (
                "precondition: the fault was made during the planned stop"
            )
        if phase == "stopping" and case.ending != "release":
            # rulings 57c and 73: the end reason says why the motion began to end (the release);
            # the fault says what went wrong
            assert end.data["end_reason"] == "released", (end.data, record["fault"])
        else:
            assert end.data["end_reason"] == case.end_reason, (end.data, record["fault"])
        if case.faults:
            # motion.md 6, rulings 57c, 73 and 76: the record's fault names the event, whatever
            # the end reason
            assert record["fault"] in case.faults, (
                f"{case.name}: the record's fault is {record['fault']!r}, expected one of "
                f"{sorted(case.faults)} (end_reason {record['end_reason']!r}, "
                f"aborted {record.get('aborted')!r})"
            )
        else:
            assert record["fault"] is None, record["fault"]

    # -- the arm comes to rest and nothing more is sent ----------------------------------------
    if not case.undo_at_end and case.ending != "not_read":
        rig.wait_fake_at_rest(3.0)
    rig.assert_quiet(0.15)

    # -- the latch and the Stop sequence -------------------------------------------------------
    stop = rig.snap().control.stop
    if case.latch == "none" or refused:
        # a release, or a motion refused at admission: no stream ended for a fault
        assert not stop.latched, stop
        assert not rig.dashboard_named("resetrobot", started.start_ns), "ResetRobot() was sent"
    else:
        assert record is not None
        # rulings 60, 73 and 76: Stop is latched, and its cause is the record's fault
        assert stop.latched, f"Stop not latched after {case.name} ({stop})"
        assert stop.cause == record["fault"], (stop, record["fault"])
        latched = rig.stop_event("latched", started.start_ns)
        assert latched is not None
        assert latched.data["cause"] == stop.cause
        _fault_latch_sequence(rig, case, latched)

    # -- recovery: undoing the fault moves nothing, and the next motion works -------------------
    held = rig.wait_fake_at_rest(3.0)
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
    time.sleep(0.3)
    freed = rig.wait_fake_at_rest(3.0)
    moved = max(abs(a - b) for a, b in zip(freed, held, strict=True))
    # Ruling 74: the reset at the latch cleared the controller's target, so an arm that was held
    # back (a frozen follower) does not go on to its old target once it is free again.
    assert moved <= 0.01, f"the arm moved {moved:.3f} deg when the fault was undone"
    rig.fake.faults.follower_tau_factor = 1.0
    rig.wait_core_at_rest()
    rig.recover()
    rig.jog_works()
