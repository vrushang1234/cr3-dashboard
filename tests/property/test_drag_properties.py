"""Property tests of ``DragSupervisor`` (M6 section 6; gripper.md 11.1 and 11.3).

For random histories of views, facts and the core's calls (``started``, ``start_failed``):

- drag mode that is ours and has been seen on never goes on past a cycle in which a rule's
  condition holds without an ``end`` or a ``latch`` being returned (the rules of section 6,
  rule 3: limit on fresh feedback, unattended, session; the speed rule may come first);
- ``ours`` never becomes true without ``started()``;
- nothing is decided while not ours, nothing ends before drag mode was seen on, and ``ended``
  comes only from fresh feedback showing the flag off.

The model below follows the specification's words, not the product's code. Deterministic: the
repository's hypothesis profile derandomizes (``tests/conftest.py``).
"""

from __future__ import annotations

import math

from hypothesis import given
from hypothesis import strategies as st

from backend.core.drag import DRAG_UNATTENDED_S, DragFacts, DragSupervisor

MS = 1_000_000
T0 = 1_000 * 1_000_000_000
CAP_MM_S = 250.0
LIMIT_MM_S = 1.2 * CAP_MM_S

update_step = st.fixed_dictionaries(
    {
        "fresh": st.booleans(),
        "drag_status": st.sampled_from([0, 1, 1, 1]),
        "alarm": st.sampled_from([False] * 9 + [True]),
        "links_up": st.booleans(),
        "session_enabled": st.sampled_from([True, True, False]),
        "drag_stop_pending": st.sampled_from([False, False, True]),
        "limit_joint": st.sampled_from([None, None, None, 1, 2, 3, 4, 5, 6]),
        "unattended_s": st.sampled_from([0.0, 5.0, 9.999, DRAG_UNATTENDED_S, 30.0]),
        "dt_ms": st.sampled_from([-500, 0, 10, 39, 40, 41, 100, 1_000]),
        "dx_mm": st.sampled_from([0.0, 1.0, 12.0, 13.0, 50.0, 500.0, math.nan]),
    }
)
call = st.one_of(
    st.just(("started", None)),
    st.tuples(st.just("start_failed"), st.sampled_from([0, 1, None])),
    st.tuples(st.just("update"), update_step),
)


@given(st.lists(call, min_size=1, max_size=80))
def test_no_rule_holds_for_a_cycle_without_end_or_latch(calls: list[tuple[str, object]]) -> None:
    """Proven by breaking the product: with the session rule's ``return`` replaced by the
    no-decision return, hypothesis finds a history that fails this."""
    sup = DragSupervisor()
    ours = False  # the model's drag_ours
    seen_on = False  # drag mode seen on (fresh) since started, or start_failed(1)
    now_ms = 0
    ts_ms = 0
    x_mm = 0.0
    for name, arg in calls:
        before = sup.ours
        if name == "started":
            sup.started()
            ours, seen_on = True, False
            assert sup.ours is True
            continue
        if name == "start_failed":
            sup.start_failed(arg)  # type: ignore[arg-type]
            if ours and arg == 1:
                seen_on = True
            else:
                ours, seen_on = False, False
            assert sup.ours is ours
            assert not (sup.ours and not before), "start_failed made it ours"
            continue
        f = dict(arg)  # type: ignore[call-overload]
        now_ms += 20
        ts_ms += f.pop("dt_ms")
        x_mm += f.pop("dx_mm")
        facts = DragFacts(
            now_ns=T0 + now_ms * MS,
            tool_xyz_mm=(x_mm, 0.0, 0.0),
            timestamp_ms=ts_ms,
            tool_speed_cap_mm_s=CAP_MM_S,
            **f,
        )
        decision = sup.update(facts)
        assert not (decision.ours and not before), "update made it ours"
        assert decision.ours is sup.ours
        if not ours:
            assert (decision.ours, decision.ended, decision.end, decision.latch) == (
                False,
                False,
                None,
                None,
            )
            continue
        if facts.alarm:  # rule 1
            ours, seen_on = False, False
            assert (decision.ours, decision.ended, decision.end, decision.latch) == (
                False,
                False,
                None,
                None,
            )
            continue
        if facts.fresh and facts.drag_status == 1:
            seen_on = True
        if not seen_on:
            assert (decision.ours, decision.ended, decision.end, decision.latch) == (
                True,
                False,
                None,
                None,
            )
            continue
        if facts.fresh and facts.drag_status == 0:  # rule 2
            ours, seen_on = False, False
            assert (decision.ours, decision.ended, decision.end, decision.latch) == (
                False,
                True,
                None,
                None,
            )
            continue
        assert (decision.ours, decision.ended) == (True, False)
        if facts.drag_stop_pending:  # rule 3 is suspended
            assert (decision.end, decision.latch) == (None, None)
            continue
        expected = None
        if facts.fresh and facts.limit_joint is not None:
            expected = "limit"
        elif facts.unattended_s >= DRAG_UNATTENDED_S:
            expected = "unattended"
        elif facts.links_up and not facts.session_enabled:
            expected = "session"
        if decision.latch is not None:
            # The speed rule comes first, and only on fresh feedback.
            assert decision.latch == "drag_speed"
            assert facts.fresh
            assert decision.end is None
        else:
            assert decision.end == expected, (facts, decision)
            assert decision.joint == (facts.limit_joint if expected == "limit" else None)


speed_step = st.tuples(
    st.sampled_from([40, 41, 60, 100, 1_000]),  # controller ms since the previous view
    st.sampled_from([0.0, 0.5, 0.95, 1.05, 2.0, 10.0]),  # fraction of the limit's distance
)


@given(st.lists(speed_step, min_size=1, max_size=40), st.integers(min_value=0, max_value=3))
def test_the_speed_rule_latches_exactly_after_two_consecutive_evaluations_over(
    steps: list[tuple[int, float]], nan_at: int
) -> None:
    """Fresh views at least 40 ms apart, nothing else wrong: ``latch`` on a view exactly when
    it and the evaluation before it were over the limit (strictly), a non-finite one counting
    as over. Proven by breaking the product: with ``DRAG_SPEED_EVALUATIONS`` read as 1 this
    fails."""
    sup = DragSupervisor()
    sup.started()
    ts_ms = 0
    x_mm = 0.0
    base = {
        "fresh": True,
        "drag_status": 1,
        "alarm": False,
        "links_up": True,
        "session_enabled": True,
        "drag_stop_pending": False,
        "limit_joint": None,
        "unattended_s": 0.0,
        "tool_speed_cap_mm_s": CAP_MM_S,
    }
    reference = sup.update(
        DragFacts(now_ns=T0, tool_xyz_mm=(x_mm, 0.0, 0.0), timestamp_ms=ts_ms, **base)
    )
    assert (reference.end, reference.latch) == (None, None)
    consecutive = 0
    for index, (dt_ms, fraction) in enumerate(steps):
        previous_x = x_mm
        ts_ms += dt_ms
        x_mm += fraction * LIMIT_MM_S * dt_ms / 1000.0
        if index == nan_at and len(steps) > 4:
            x_mm = math.nan
        distance = abs(x_mm - previous_x)
        over = not math.isfinite(distance) or distance / (dt_ms / 1000.0) > LIMIT_MM_S
        consecutive = consecutive + 1 if over else 0
        decision = sup.update(
            DragFacts(
                now_ns=T0 + (index + 1) * 20 * MS,
                tool_xyz_mm=(x_mm, 0.0, 0.0),
                timestamp_ms=ts_ms,
                **base,
            )
        )
        assert decision.end is None
        assert (decision.latch == "drag_speed") == (consecutive >= 2), (index, steps)
