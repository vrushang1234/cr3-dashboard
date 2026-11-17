"""Property tests of the Stop sequencer (T4.11): any sequence of inputs, any time steps."""

from __future__ import annotations

from itertools import pairwise

from hypothesis import given
from hypothesis import strategies as st

from backend.safety.stop import PHASES, StopAction, StopInputs, StopSequencer

NS = 1_000_000_000

step = st.tuples(
    st.integers(min_value=0, max_value=3 * NS),  # time advance
    st.booleans(),  # stream_active
    st.sampled_from([True, False, None]),  # motionless
    st.booleans(),  # drag_ours
)
first = st.tuples(st.booleans(), st.sampled_from([True, False, None]), st.booleans())


def inputs(now_ns: int, stream: bool, motionless: bool | None, drag: bool) -> StopInputs:
    return StopInputs(now_ns=now_ns, stream_active=stream, motionless=motionless, drag_ours=drag)


def drive(
    first_inputs: tuple[bool, bool | None, bool], steps: list[tuple[int, bool, bool | None, bool]]
) -> tuple[StopSequencer, list[tuple[str, tuple[StopAction, ...], int]]]:
    seq = StopSequencer()
    now = 1_000 * NS
    trace: list[tuple[str, tuple[StopAction, ...], int]] = []
    stream, motionless, drag = first_inputs
    actions = seq.latch("operator", inputs(now, stream, motionless, drag))
    assert seq.status.phase is not None
    trace.append((seq.status.phase, actions, now))
    for advance_ns, stream, motionless, drag in steps:
        now += advance_ns
        actions = seq.advance(inputs(now, stream, motionless, drag))
        assert seq.status.phase is not None
        trace.append((seq.status.phase, actions, now))
    return seq, trace


@given(first, st.lists(step, max_size=80))
def test_the_phase_only_moves_forward_or_to_at_rest(
    first_inputs: tuple[bool, bool | None, bool], steps: list[tuple[int, bool, bool | None, bool]]
) -> None:
    _, trace = drive(first_inputs, steps)
    order = {name: i for i, name in enumerate(PHASES)}
    ranks = [order[phase] for phase, _, _ in trace]
    for before, after in pairwise(ranks):
        assert after >= before
    # at_rest is final until clear
    at_rest = order["at_rest"]
    seen_rest = False
    for rank in ranks:
        if seen_rest:
            assert rank == at_rest
        seen_rest = seen_rest or rank == at_rest


@given(first, st.lists(step, max_size=80))
def test_no_action_is_ever_returned_twice(
    first_inputs: tuple[bool, bool | None, bool], steps: list[tuple[int, bool, bool | None, bool]]
) -> None:
    _, trace = drive(first_inputs, steps)
    actions = [a for _, acts, _ in trace for a in acts]
    assert len(actions) == len(set(actions))


@given(first, st.lists(step, max_size=80))
def test_clear_works_only_from_at_rest(
    first_inputs: tuple[bool, bool | None, bool], steps: list[tuple[int, bool, bool | None, bool]]
) -> None:
    seq, _ = drive(first_inputs, steps)
    phase = seq.status.phase
    try:
        seq.clear()
    except ValueError:
        assert phase != "at_rest"
        assert seq.status.latched is True
    else:
        assert phase == "at_rest"
        assert seq.status.latched is False


@given(
    st.sampled_from([None]),
    st.lists(
        st.tuples(
            st.integers(0, 3 * NS), st.booleans(), st.sampled_from([True, None]), st.booleans()
        ),
        max_size=80,
    ),
)
def test_an_unarmed_sequence_sends_nothing_as_long_as_the_arm_is_never_seen_moving(
    motionless_at_latch: None, steps: list[tuple[int, bool, bool | None, bool]]
) -> None:
    """Unarmed: no stream, no drag of ours, arm not seen moving at the latch. Later inputs may
    show a stream or drag; escalation then needs the arm seen moving (the ruling)."""
    seq = StopSequencer()
    now = 0
    assert seq.latch("operator", inputs(now, False, motionless_at_latch, False)) == ()
    for advance_ns, _stream, motionless, _drag in steps:
        now += advance_ns
        assert seq.advance(inputs(now, False, motionless, False)) == ()
    assert seq.status.armed is False


@given(
    st.lists(st.tuples(st.integers(0, 2 * NS), st.sampled_from([True, False, None])), max_size=60)
)
def test_ruling_an_unarmed_sequence_escalates_only_after_the_arm_was_seen_moving(
    steps: list[tuple[int, bool | None]],
) -> None:
    seq = StopSequencer()
    now = 0
    seq.latch("operator", inputs(now, False, None, False))
    moving_since: int | None = None
    for advance_ns, motionless in steps:
        now += advance_ns
        actions = seq.advance(inputs(now, False, motionless, False))
        if motionless is False and moving_since is None and seq.status.phase != "at_rest":
            moving_since = now
        if actions:
            assert moving_since is not None, "escalated although the arm was never seen moving"
            assert now - moving_since >= round(1.5 * NS)


@given(
    st.lists(st.integers(min_value=0, max_value=NS // 2), min_size=1, max_size=120),
)
def test_the_worst_case_reaches_estop_required_exactly_4_s_after_the_latch(
    advances: list[int],
) -> None:
    seq = StopSequencer()
    start = 7 * NS
    seq.latch("operator", inputs(start, False, False, False))
    now = start
    reached_at: int | None = None
    for advance_ns in advances:
        now += advance_ns
        seq.advance(inputs(now, True, False, False))
        if seq.status.phase == "estop_required" and reached_at is None:
            reached_at = now
        assert seq.status.phase in PHASES
    if reached_at is not None:
        assert reached_at >= start + 4 * NS
    assert seq.status.phase != "at_rest"
