"""I5 of motion.md 19 (M5 section 10.2; motion.md 8.3): the first target of every stream is within
``START_TOL_DEG`` of the measured position, for any history of earlier streams.

Histories are random scripts (``tests/looputil.py``) of jogs and planned paths, each ended by a
release, the watchdog, a fault, a gate failure or an abort, with the arm's measured position
moved between and during streams (by up to 12 deg). A plan whose first sample is not within
``START_TOL_DEG`` of the measured position must send nothing at all (ruling 51, ``arm_moved``).
"""

from __future__ import annotations

from hypothesis import given, settings
from hypothesis import strategies as st

from tests.looputil import (
    HOME,
    Event,
    StartSpec,
    check_invariants,
    check_outcome,
    run_script,
    scripts,
)


@settings(max_examples=150)
@given(
    script=scripts(
        disruptions=("offset", "move", "move", "end_mine", "abort", "gate", "error_reply", "stall"),
        max_blocks=6,
    )
)
def test_every_stream_starts_at_the_measured_position(script) -> None:
    outcome = run_script(script)
    problems = check_outcome(outcome)
    assert problems == [], problems[:5]


@settings(max_examples=60)
@given(
    moves=st.lists(
        st.tuples(st.integers(0, 5), st.floats(-12.0, 12.0), st.sampled_from([1, -1])),
        min_size=1,
        max_size=3,
    ),
    run_ticks=st.integers(1, 40),
)
def test_a_jog_after_the_arm_was_moved_starts_where_the_arm_is(moves, run_ticks) -> None:
    script: list[Event] = []
    for joint, offset, direction in moves:
        script.append(Event(start=StartSpec(kind="jog", joint=joint, direction=direction)))
        script += [Event(heartbeat_age_ms=0.0) for _ in range(run_ticks)]
        script += [Event() for _ in range(50)]  # the watchdog ends it; the arm settles
        script.append(Event(move=(joint, offset)))  # moved by hand between streams
    outcome = run_script(script)
    assert check_outcome(outcome) == []
    assert len(outcome.stream_starts) == len(moves)


@settings(max_examples=60)
@given(
    error=st.sampled_from([0.0, 0.04, -0.06, 0.25, -0.5, 3.0]),
    delta=st.tuples(*[st.floats(-10.0, 10.0)] * 6),
)
def test_a_plan_runs_only_from_where_the_arm_is(error, delta) -> None:
    script = [
        Event(start=StartSpec(kind="plan", hold=False, delta=delta, start_error_deg=error))
    ] + [Event() for _ in range(5)]
    outcome = run_script(script, tail=60)
    assert check_outcome(outcome) == []
    if abs(error) > 0.1:
        assert outcome.rig.sink.sent == []
        record = outcome.rig.host.records[0][1]
        assert "arm_moved" in (record.get("end_reason"), record.get("fault"))


# -- the checker can fail --------------------------------------------------------------------------


def test_the_checker_reports_a_first_target_away_from_the_arm() -> None:
    script = [Event(start=StartSpec(kind="jog", joint=3))] + [
        Event(heartbeat_age_ms=0.0) for _ in range(10)
    ]
    outcome = run_script(script, tail=40)
    assert check_outcome(outcome) == []
    first = outcome.stream_starts[0]
    q = list(outcome.rig.log[first].sent[0])
    q[3] = HOME[3] + 0.15  # within the window, outside START_TOL_DEG
    outcome.rig.log[first].sent[0] = tuple(q)
    problems = check_invariants(
        outcome.rig.log,
        limits=outcome.rig.limits,
        windows=outcome.windows,
        stream_starts=outcome.stream_starts,
    )
    assert any(p.startswith("I5") for p in problems), problems
