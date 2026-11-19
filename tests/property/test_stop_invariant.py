"""I6 and I7 of motion.md 19 (M5 section 10.2), driven through ``MotionLoop.tick``.

I6: after any stop cause, ``s`` advances by at most the stop distance of motion.md 5.4 for the
speed at that moment (ruling 38's allowance included), never decreases, and the motion never
returns to ``running``. Judged on the leading joint of the targets sent, which with an arm that
follows (and no guard clamp) are the generator's own.

I7: a held motion never sends a ``running`` tick more than the heartbeat timeout after its newest
effective heartbeat; the checker is stricter than I7's "plus one tick": the stop must begin on the
first tick past the timeout.

Stop causes: release, ``halt``, the watchdog (heartbeats that stop, arrive late or belong to
another motion), an error reply, a loop stall, stale feedback, a tracking fault. The checkers are
shown to report each kind of violation.
"""

from __future__ import annotations

from hypothesis import given, settings
from hypothesis import strategies as st

from tests.looputil import (
    Event,
    StartSpec,
    check_outcome,
    check_stops,
    guard_moved_target_ticks,
    run_script,
    scripts,
    stop_bound_deg,
)

STOP_CAUSES = (
    "end_mine",
    "end_none",
    "end_other",
    "error_reply",
    "stall",
    "jitter",
    "heartbeats_stop",
    "heartbeats_late",
    "heartbeat_other",
)


@settings(max_examples=150)
@given(script=scripts(disruptions=STOP_CAUSES, max_blocks=5))
def test_after_any_stop_cause_the_motion_only_slows_and_never_runs_again(script) -> None:
    outcome = run_script(script)
    problems = check_outcome(outcome)
    assert problems == [], problems[:5]


@settings(max_examples=80)
@given(
    joint=st.integers(0, 5),
    fraction=st.sampled_from([0.05, 0.25, 0.5, 1.0]),
    stop_at=st.integers(0, 60),
    cause=st.sampled_from(["end_mine", "end_none", "error_reply", "heartbeats_stop", "stale"]),
)
def test_a_stop_at_any_tick_of_a_jog(joint, fraction, stop_at, cause) -> None:
    script = [Event(start=StartSpec(kind="jog", joint=joint, fraction=fraction))] + [
        Event(heartbeat_age_ms=0.0) for _ in range(70)
    ]
    event = script[stop_at]
    if cause == "end_mine":
        event.end = "mine"
    elif cause == "end_none":
        event.end = "none"
    elif cause == "error_reply":
        event.error_reply = True
    elif cause == "stale":
        for later in script[stop_at:]:
            later.gate = "stale"
    else:
        for later in script[stop_at:]:
            later.heartbeat_age_ms = None
    outcome = run_script(script, tail=80)
    assert check_outcome(outcome) == []
    assert len(outcome.rig.host.records) == 1


@settings(max_examples=60)
@given(
    ages=st.lists(st.floats(0.0, 500.0), min_size=1, max_size=80),
    order=st.permutations(list(range(10))),
    hold=st.booleans(),
)
def test_a_held_motion_never_outlives_its_newest_heartbeat(ages, order, hold) -> None:
    # Heartbeats with arbitrary ages (late, in bursts, out of order), then none.
    script = [Event(start=StartSpec(kind="jog", joint=order[0] % 6, hold=hold))]
    script += [
        Event(heartbeat_age_ms=age, dt_ms=30 + 10 * order[k % 10]) for k, age in enumerate(ages)
    ]
    outcome = run_script(script, tail=40)
    assert check_outcome(outcome) == []


# -- the checkers can fail -------------------------------------------------------------------------


def _released_jog() -> object:
    script = [Event(start=StartSpec(kind="jog", joint=2, fraction=1.0))]
    script += [Event(heartbeat_age_ms=0.0) for _ in range(25)]
    script[20].end = "mine"
    outcome = run_script(script, tail=40)
    assert check_outcome(outcome) == []
    return outcome


def test_the_stop_checker_reports_travel_beyond_the_stop_distance() -> None:
    outcome = _released_jog()
    rig = outcome.rig  # type: ignore[attr-defined]
    stop_at = next(no for no, _, s in rig.host.statuses if s == "stopping")
    v = abs(rig.log[stop_at - 1].sent[0][2] - rig.log[stop_at - 2].sent[0][2]) / 0.030
    last = rig.log[stop_at + 3]
    q = list(last.sent[0])
    q[2] += stop_bound_deg(v) + 0.5
    last.sent[0] = tuple(q)
    problems = check_stops(rig, outcome.stream_ticks, outcome.leads)  # type: ignore[attr-defined]
    assert any("travelled" in p for p in problems), problems


def test_the_stop_checker_reports_a_target_that_goes_back() -> None:
    outcome = _released_jog()
    rig = outcome.rig  # type: ignore[attr-defined]
    stop_at = next(no for no, _, s in rig.host.statuses if s == "stopping")
    entry = rig.log[stop_at + 2]
    q = list(entry.sent[0])
    q[2] = rig.log[stop_at + 1].sent[0][2] - 0.01
    entry.sent[0] = tuple(q)
    problems = check_stops(rig, outcome.stream_ticks, outcome.leads)  # type: ignore[attr-defined]
    assert any("went back" in p for p in problems), problems


def test_the_stop_checker_reports_a_return_to_running() -> None:
    outcome = _released_jog()
    rig = outcome.rig  # type: ignore[attr-defined]
    stop_at = next(no for no, _, s in rig.host.statuses if s == "stopping")
    rig.host.statuses.append((stop_at + 2, "m1", "running"))
    problems = check_stops(rig, outcome.stream_ticks, outcome.leads)  # type: ignore[attr-defined]
    assert any("returned to running" in p for p in problems), problems


def test_the_heartbeat_checker_reports_a_motion_running_too_long() -> None:
    outcome = _released_jog()
    limits = outcome.alive_limit_ns  # type: ignore[attr-defined]
    assert limits
    tick = max(limits)
    limits[tick] = outcome.rig.log[tick].now_ns - 1  # type: ignore[attr-defined]
    assert any(p.startswith("I7") for p in check_outcome(outcome))  # type: ignore[arg-type]


def test_a_target_the_guard_moved_after_another_fault_is_not_judged_as_the_generators() -> None:
    """A case hypothesis once found (BOARD.md ruling 113). A jog starts; the next tick comes
    160 ms late, so the loop reports `loop_stalled` and begins its stop; then the arm is displaced
    by 11 deg. The guard pulls the target to the edge of its window around the new measured
    position, 0.75 deg on, which is the guard's work and not the generator's. The loop reports
    only a motion's FIRST fault, so no `guard_violation` is in the host's list, and the checker
    must recognise the guard's hand from the measured position itself."""
    script = [
        Event(),
        Event(),
        Event(),
        Event(),
        Event(start=StartSpec(kind="jog", joint=2, direction=1, fraction=1.0, hold=True)),
        Event(dt_ms=160),
        Event(move=(2, 11.0)),
    ]
    outcome = run_script(script)
    rig = outcome.rig
    assert [cause for _, cause, _ in rig.host.faults] == ["loop_stalled"]
    moved = guard_moved_target_ticks(rig, outcome.windows)
    assert moved, "precondition: the arm left the guard window around the previous target"
    sent = [entry.sent[-1][2] for entry in rig.log if entry.sent]
    assert max(sent) - sent[0] > 0.5, "precondition: the guard moved the target on"
    # the target never leaves the guard window (I2), and the stop check does not blame the stop
    assert check_outcome(outcome) == []
