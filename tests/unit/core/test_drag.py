"""M6 section 6 criterion 2: ``DragSupervisor``, the rules of drag mode (gripper.md 11.1, 11.3).

Driven through its public signature with constructed facts, against the specification and
BOARD.md ruling 118(b). The rules of ``update``, in order:

1. an alarm: ``ours`` false (no ``ended``: an alarm opens no settle window, ruling 118(b));
2. fresh feedback with ``drag_status == 0`` after drag mode was seen on (fresh) since ``started``:
   ``ours`` false, ``ended`` true; before it was seen on nothing is decided;
3. while ours, seen on and no ``drag_stop`` pending, the first that applies: the speed rule
   (``latch`` ``drag_speed``), a joint at a limit on fresh feedback (``end`` ``limit``),
   ``unattended_s >= 10`` (``end`` ``unattended``), both links up and the session not enabled
   (``end`` ``session``). ``end`` and ``latch`` are repeated every cycle while their condition
   holds.

The speed rule: two fresh views at least 40 ms apart on the controller's clock; above 1.2 times
the tool cap (strictly) on two consecutive evaluations. None of these rules is a safety function;
the physical E-stop is the safety device.
"""

from __future__ import annotations

import ast
import itertools
import math
from pathlib import Path

import pytest

from backend.core.drag import (
    DRAG_END_REASONS,
    DRAG_NOTICE_CODES,
    DRAG_SPEED_EVALUATIONS,
    DRAG_SPEED_LIMIT_FACTOR,
    DRAG_SPEED_SPAN_MS,
    DRAG_STOP_CAUSES,
    DRAG_UNATTENDED_S,
    DragDecision,
    DragFacts,
    DragSupervisor,
)

MS = 1_000_000
T0 = 1_000 * 1_000_000_000
CAP_MM_S = 250.0  # the configured tool speed cap; the drag limit is 300 mm/s
LIMIT_MM_S = 300.0
OVER_MM = 13.0  # per 40 ms: 325 mm/s
AT_MM = 12.0  # per 40 ms: exactly 300 mm/s

NOTHING_OURS = DragDecision(
    ours=True, ended=False, end=None, latch=None, joint=None, speed_mm_s=None
)
NOTHING_NOT_OURS = DragDecision(
    ours=False, ended=False, end=None, latch=None, joint=None, speed_mm_s=None
)


def view(
    ts_ms: int,
    x_mm: float = 0.0,
    *,
    y_mm: float = 0.0,
    z_mm: float = 0.0,
    **kw: object,
) -> DragFacts:
    """A fresh view in drag mode, nothing wrong: every rule's condition false."""
    values: dict[str, object] = {
        "now_ns": T0 + ts_ms * MS,
        "fresh": True,
        "drag_status": 1,
        "alarm": False,
        "links_up": True,
        "session_enabled": True,
        "drag_stop_pending": False,
        "tool_xyz_mm": (x_mm, y_mm, z_mm),
        "timestamp_ms": ts_ms,
        "limit_joint": None,
        "unattended_s": 0.0,
        "tool_speed_cap_mm_s": CAP_MM_S,
    }
    values.update(kw)
    return DragFacts(**values)  # type: ignore[arg-type]


def on(x_mm: float = 0.0, **kw: object) -> DragSupervisor:
    """Drag mode of ours, seen on by a fresh view at controller time 0 (the speed reference)."""
    sup = DragSupervisor()
    sup.started()
    assert sup.update(view(0, x_mm, **kw)) == NOTHING_OURS
    return sup


def latches(sup: DragSupervisor, rows: list[tuple[int, float]], **kw: object) -> list[int]:
    """Feed fresh views ``(controller ms, x mm)``; the controller times at which ``latch`` came."""
    got: list[int] = []
    for ts_ms, x_mm in rows:
        decision = sup.update(view(ts_ms, x_mm, **kw))
        assert decision.ours is True
        assert decision.end is None
        assert decision.ended is False
        if decision.latch is not None:
            assert decision.latch == "drag_speed"
            assert decision.speed_mm_s is not None
            got.append(ts_ms)
        else:
            assert decision.speed_mm_s is None
    return got


def steady(
    step_mm: float, count: int, *, span_ms: int = 40, start_ms: int = 0
) -> list[tuple[int, float]]:
    """``count`` views after the reference, each ``span_ms`` later and ``step_mm`` further."""
    return [(start_ms + k * span_ms, k * step_mm) for k in range(1, count + 1)]


# -- the constants -------------------------------------------------------------------------------


def test_the_constants_of_gripper_md_2_and_m6_section_6() -> None:
    assert DRAG_SPEED_LIMIT_FACTOR == 1.20
    assert DRAG_SPEED_SPAN_MS == 40
    assert DRAG_SPEED_EVALUATIONS == 2
    assert DRAG_UNATTENDED_S == 10.0
    assert DRAG_STOP_CAUSES == ("drag_speed", "drag_stop_failed")
    assert DRAG_END_REASONS == ("limit", "unattended", "session", "shutdown")
    assert DRAG_NOTICE_CODES == ("drag_ended_limit", "drag_ended_unattended", "drag_ended_session")
    assert DRAG_SPEED_LIMIT_FACTOR * CAP_MM_S == LIMIT_MM_S


def test_the_module_reads_no_clock_and_does_no_io() -> None:
    tree = ast.parse(Path("backend/core/drag.py").read_text(encoding="utf-8"))
    imported: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            imported.update(alias.name.split(".")[0] for alias in node.names)
        elif isinstance(node, ast.ImportFrom) and node.module:
            imported.add(node.module.split(".")[0])
    assert imported <= {"math", "dataclasses", "typing", "__future__"}, imported


# -- ours: started, start_failed, not ours --------------------------------------------------------


def test_a_new_supervisor_is_not_ours_and_decides_nothing() -> None:
    sup = DragSupervisor()
    assert sup.ours is False
    everything = view(
        40,
        1e6,
        drag_status=1,
        limit_joint=2,
        unattended_s=100.0,
        session_enabled=False,
        alarm=False,
    )
    for _ in range(5):
        assert sup.update(everything) == NOTHING_NOT_OURS
    assert sup.ours is False


def test_started_makes_it_ours() -> None:
    sup = DragSupervisor()
    sup.started()
    assert sup.ours is True


@pytest.mark.parametrize("drag_status", [0, None])
def test_start_failed_without_drag_mode_shown_is_not_ours(drag_status: int | None) -> None:
    """Proven by breaking the product: with ``start_failed`` keeping ``ours`` whatever the
    status, this fails."""
    sup = DragSupervisor()
    sup.started()
    sup.start_failed(drag_status)
    assert sup.ours is False
    assert sup.update(view(40, limit_joint=1, session_enabled=False)) == NOTHING_NOT_OURS


def test_start_failed_with_drag_mode_shown_stays_ours_and_counts_as_seen_on() -> None:
    """gripper.md 11.1: the command took effect and only its reply was lost; ruling 118(b):
    drag mode then counts as seen on, so rule 4 can end it."""
    sup = DragSupervisor()
    sup.started()
    sup.start_failed(1)
    assert sup.ours is True
    # Not one fresh view has shown drag mode on; the links are back and the session is reset.
    decision = sup.update(view(40, fresh=False, session_enabled=False))
    assert (decision.ours, decision.end) == (True, "session")
    # And fresh feedback with the flag off ends it (seen on).
    sup = DragSupervisor()
    sup.started()
    sup.start_failed(1)
    decision = sup.update(view(40, drag_status=0))
    assert (decision.ours, decision.ended) == (False, True)


@pytest.mark.parametrize("drag_status", [0, 1, None])
def test_start_failed_never_makes_it_ours(drag_status: int | None) -> None:
    sup = DragSupervisor()
    sup.start_failed(drag_status)
    assert sup.ours is False
    sup = on()
    assert sup.update(view(40, alarm=True)) == NOTHING_NOT_OURS
    sup.start_failed(drag_status)
    assert sup.ours is False


def test_a_new_start_must_be_seen_on_again() -> None:
    sup = on()
    assert sup.update(view(40, drag_status=0)).ended is True
    sup.started()
    # Fresh feedback still shows drag mode off (the new start is pending): nothing ends.
    for ts in range(80, 1_000, 40):
        decision = sup.update(view(ts, drag_status=0, limit_joint=1))
        assert decision == NOTHING_OURS, ts


# -- nothing is decided before drag mode was seen on ----------------------------------------------


def test_nothing_is_decided_before_drag_mode_was_seen_on_fresh() -> None:
    """Proven by breaking the product: with the ``if not self._seen_on`` early return removed
    from ``update`` this fails on the first update."""
    sup = DragSupervisor()
    sup.started()
    everything = {
        "limit_joint": 4,
        "unattended_s": 50.0,
        "session_enabled": False,
    }
    ts = 0
    # Fresh with the flag still off: the start is pending.
    for k in range(10):
        ts = 40 * k
        assert sup.update(view(ts, k * 100.0, drag_status=0, **everything)) == NOTHING_OURS
    # Stale views showing the flag on do not count as seen on.
    for k in range(10, 20):
        ts = 40 * k
        assert sup.update(view(ts, k * 100.0, fresh=False, **everything)) == NOTHING_OURS
    # Once a fresh view shows it on, the rules apply (at the latest on the next cycle).
    sup.update(view(ts + 40, 0.0, **everything))
    decision = sup.update(view(ts + 80, 0.0, **everything))
    assert (decision.ours, decision.end, decision.joint) == (True, "limit", 4)


def test_drag_status_0_before_seen_on_does_not_end_it() -> None:
    sup = DragSupervisor()
    sup.started()
    for ts in range(0, 3_000, 40):
        assert sup.update(view(ts, drag_status=0)) == NOTHING_OURS
    assert sup.ours is True


def test_the_speed_rule_does_not_count_before_seen_on() -> None:
    sup = DragSupervisor()
    sup.started()
    for k in range(10):  # fast motion in fresh views with the flag off
        assert sup.update(view(40 * k, k * 100.0, drag_status=0)) == NOTHING_OURS
    # Seen on now: this view is the first reference, not a third evaluation.
    assert sup.update(view(400, 1_000.0)) == NOTHING_OURS


# -- rule 1: an alarm ------------------------------------------------------------------------------


@pytest.mark.parametrize("seen_on", [True, False])
def test_an_alarm_ends_ours_without_ended(seen_on: bool) -> None:
    """Ruling 118(b): an alarm ends "ours" without opening the settle window (``ended`` false).
    Proven by breaking the product: with rule 1 removed this fails."""
    if seen_on:
        sup = on()
    else:
        sup = DragSupervisor()
        sup.started()
    decision = sup.update(view(40, alarm=True, drag_status=0, limit_joint=1))
    assert decision == NOTHING_NOT_OURS
    assert sup.ours is False
    # Afterwards nothing is ours: drag mode still on is not ours (drag_started_elsewhere).
    assert sup.update(view(80)) == NOTHING_NOT_OURS
    assert sup.update(view(120, drag_status=0)) == NOTHING_NOT_OURS


def test_an_alarm_comes_before_every_other_rule() -> None:
    sup = on()
    latches(sup, [(40, OVER_MM)])
    decision = sup.update(
        view(
            80,
            2 * OVER_MM,
            alarm=True,
            limit_joint=1,
            unattended_s=99.0,
            session_enabled=False,
        )
    )
    assert decision == NOTHING_NOT_OURS
    sup = on()
    assert sup.update(view(40, alarm=True, fresh=False)) == NOTHING_NOT_OURS
    sup = on()
    assert sup.update(view(40, alarm=True, drag_stop_pending=True)) == NOTHING_NOT_OURS


# -- rule 2: drag mode ended ---------------------------------------------------------------------


def test_fresh_drag_status_0_after_seen_on_ends_ours() -> None:
    sup = on()
    decision = sup.update(view(40, drag_status=0))
    assert decision == DragDecision(
        ours=False, ended=True, end=None, latch=None, joint=None, speed_mm_s=None
    )
    assert sup.ours is False
    # ``ended`` is reported once: the next update is not ours.
    assert sup.update(view(80, drag_status=0)) == NOTHING_NOT_OURS


def test_stale_drag_status_0_does_not_end_ours() -> None:
    sup = on()
    for ts in range(40, 2_000, 40):
        assert sup.update(view(ts, drag_status=0, fresh=False)) == NOTHING_OURS
    assert sup.ours is True


def test_ended_comes_before_rule_3_and_a_pending_drag_stop() -> None:
    sup = on()
    latches(sup, [(40, OVER_MM)])
    decision = sup.update(
        view(
            80, 2 * OVER_MM, drag_status=0, limit_joint=2, unattended_s=99.0, session_enabled=False
        )
    )
    assert (decision.ours, decision.ended, decision.end, decision.latch) == (
        False,
        True,
        None,
        None,
    )
    sup = on()
    decision = sup.update(view(40, drag_status=0, drag_stop_pending=True))
    assert (decision.ours, decision.ended) == (False, True)


# -- rule 3: precedence ------------------------------------------------------------------------

RULES = ("speed", "limit", "unattended", "session")


@pytest.mark.parametrize(
    "active",
    [subset for size in range(1, len(RULES) + 1) for subset in itertools.combinations(RULES, size)],
    ids="+".join,
)
def test_each_rule_alone_and_together_the_first_in_order_wins(active: tuple[str, ...]) -> None:
    """Proven by breaking the product: with the speed latch made to give way to the limit rule
    (``if speed_mm_s is not None and facts.limit_joint is None``) the ``speed+limit`` cases
    fail."""
    sup = on()
    if "speed" in active:
        assert latches(sup, [(40, OVER_MM)]) == []
        x_mm = 2 * OVER_MM
    else:
        assert latches(sup, [(40, 0.0)]) == []
        x_mm = 0.0
    decision = sup.update(
        view(
            80,
            x_mm,
            limit_joint=5 if "limit" in active else None,
            unattended_s=DRAG_UNATTENDED_S if "unattended" in active else 0.0,
            session_enabled="session" not in active,
        )
    )
    first = active[0]
    assert decision.ours is True
    assert decision.ended is False
    if first == "speed":
        assert (decision.latch, decision.end, decision.joint) == ("drag_speed", None, None)
        assert decision.speed_mm_s == pytest.approx(OVER_MM / 0.040)
    else:
        assert (decision.latch, decision.speed_mm_s) == (None, None)
        assert decision.end == first
        assert decision.joint == (5 if first == "limit" else None)


def test_with_nothing_wrong_nothing_is_decided() -> None:
    sup = on()
    for ts in range(40, 20_000, 40):
        assert sup.update(view(ts, unattended_s=9.0)) == NOTHING_OURS


# -- the limit rule ------------------------------------------------------------------------------


@pytest.mark.parametrize("joint", [1, 2, 3, 4, 5, 6])
def test_the_limit_rule_names_the_joint_it_was_given(joint: int) -> None:
    """``limit_joint`` is the lowest joint at or beyond a soft limit (the core finds it); the
    decision names that joint."""
    sup = on()
    decision = sup.update(view(40, limit_joint=joint))
    assert decision == DragDecision(
        ours=True, ended=False, end="limit", latch=None, joint=joint, speed_mm_s=None
    )


def test_the_limit_rule_needs_fresh_feedback() -> None:
    sup = on()
    assert sup.update(view(40, limit_joint=3, fresh=False)) == NOTHING_OURS
    decision = sup.update(view(80, limit_joint=3, fresh=False, unattended_s=10.0))
    assert (decision.end, decision.joint) == ("unattended", None)
    decision = sup.update(view(120, limit_joint=3))
    assert (decision.end, decision.joint) == ("limit", 3)


# -- the unattended rule -------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("unattended_s", "end"),
    [
        (0.0, None),
        (9.999, None),
        (math.nextafter(DRAG_UNATTENDED_S, 0.0), None),
        (DRAG_UNATTENDED_S, "unattended"),
        (math.nextafter(DRAG_UNATTENDED_S, math.inf), "unattended"),
        (3_600.0, "unattended"),
        (math.inf, "unattended"),
    ],
)
def test_the_unattended_time_at_its_boundary(unattended_s: float, end: str | None) -> None:
    """Proven by breaking the product: with ``>=`` made ``>`` in the unattended rule the case
    exactly at 10 s fails."""
    sup = on()
    decision = sup.update(view(40, unattended_s=unattended_s))
    assert decision.end == end
    assert decision.ours is True


def test_the_unattended_rule_does_not_need_fresh_feedback_or_the_links() -> None:
    sup = on()
    decision = sup.update(view(40, fresh=False, links_up=False, unattended_s=12.0))
    assert decision.end == "unattended"


# -- the session rule and the links --------------------------------------------------------------


def test_ours_survives_session_enabled_false_while_the_links_are_down() -> None:
    sup = on()
    for ts in range(40, 5_000, 40):
        decision = sup.update(view(ts, fresh=False, links_up=False, session_enabled=False))
        assert decision == NOTHING_OURS, ts
    assert sup.ours is True
    # Both links are up again, the session is reset: the session rule ends drag mode.
    decision = sup.update(view(5_000, fresh=True, links_up=True, session_enabled=False))
    assert (decision.ours, decision.end) == (True, "session")


def test_the_session_rule_needs_both_links_up_and_not_fresh_feedback() -> None:
    sup = on()
    assert sup.update(view(40, links_up=False, session_enabled=False)) == NOTHING_OURS
    assert sup.update(view(80, session_enabled=True)) == NOTHING_OURS
    decision = sup.update(view(120, fresh=False, session_enabled=False))
    assert decision.end == "session"


# -- end repeated, and what a pending drag_stop suspends -----------------------------------------

ENDING = [
    pytest.param({"limit_joint": 6}, "limit", 6, id="limit"),
    pytest.param({"unattended_s": 11.0}, "unattended", None, id="unattended"),
    pytest.param({"session_enabled": False}, "session", None, id="session"),
]


@pytest.mark.parametrize(("condition", "end", "joint"), ENDING)
def test_end_is_repeated_every_cycle_while_its_condition_holds(
    condition: dict[str, object], end: str, joint: int | None
) -> None:
    """A ``drag_stop`` refused ``busy`` is submitted again next cycle (gripper.md 11.3)."""
    sup = on()
    for ts in range(40, 1_000, 40):
        decision = sup.update(view(ts, **condition))
        assert (decision.ours, decision.end, decision.joint) == (True, end, joint), ts
    assert sup.update(view(1_000)) == NOTHING_OURS  # the condition has gone


@pytest.mark.parametrize(("condition", "end", "joint"), ENDING)
def test_a_pending_drag_stop_suspends_rule_3(
    condition: dict[str, object], end: str, joint: int | None
) -> None:
    """Proven by breaking the product: with the ``drag_stop_pending`` check removed from
    ``update`` this fails on the first pending cycle."""
    sup = on()
    assert sup.update(view(40, **condition)).end == end
    for ts in range(80, 3_000, 40):
        decision = sup.update(view(ts, drag_stop_pending=True, **condition))
        assert decision == NOTHING_OURS, ts
    # The drag_stop failed (no longer pending) and the condition still holds: end again.
    decision = sup.update(view(3_000, **condition))
    assert (decision.end, decision.joint) == (end, joint)


def test_a_pending_drag_stop_suspends_the_speed_rule() -> None:
    sup = on()
    assert latches(sup, [(40, OVER_MM), (80, 2 * OVER_MM)]) == [80]
    for k in range(3, 30):
        decision = sup.update(view(40 * k, k * OVER_MM, drag_stop_pending=True))
        assert decision == NOTHING_OURS, k


def test_a_pending_drag_stop_does_not_suspend_rules_1_and_2() -> None:
    sup = on()
    assert sup.update(view(40, drag_stop_pending=True, drag_status=0)).ended is True
    sup = on()
    assert sup.update(view(40, drag_stop_pending=True, alarm=True)) == NOTHING_NOT_OURS


# -- the speed rule, as a table of timed views -----------------------------------------------------

SPEED_TABLES = [
    pytest.param(
        # The reference is the view at 0; a view 39 ms later is not evaluated and does not
        # become the reference: from 0 to 40 ms is 325 mm/s, from 40 to 80 ms 325 mm/s.
        [(39, OVER_MM), (40, OVER_MM), (80, 2 * OVER_MM)],
        [80],
        id="reference_and_the_40_ms_spacing",
    ),
    pytest.param(
        # Views closer than 40 ms never evaluate however fast they are.
        [(10, 100.0), (20, 200.0), (30, 300.0), (39, 400.0)],
        [],
        id="closer_than_the_span",
    ),
    pytest.param(steady(AT_MM, 20), [], id="exactly_at_the_limit"),
    pytest.param(steady(AT_MM + 1e-6, 2), [80], id="just_above_the_limit"),
    pytest.param(steady(0.9 * AT_MM, 20), [], id="0.9_times_the_limit"),
    pytest.param(steady(1.1 * AT_MM, 2), [80], id="1.1_times_the_limit"),
    pytest.param(steady(1.1 * 0.040 * CAP_MM_S, 20), [], id="above_the_cap_below_the_limit"),
    pytest.param(steady(OVER_MM, 1), [], id="one_evaluation_over"),
    pytest.param(
        [(40, OVER_MM), (80, OVER_MM + 1.0), (120, 2 * OVER_MM + 1.0), (160, 3 * OVER_MM + 1.0)],
        [160],
        id="over_under_over_over",
    ),
    pytest.param(
        [(40, OVER_MM), (80, 2 * OVER_MM), (120, 3 * OVER_MM), (160, 4 * OVER_MM)],
        [80, 120, 160],
        id="latch_repeated_while_over",
    ),
    pytest.param(
        [(40, OVER_MM), (80, 2 * OVER_MM), (120, 2 * OVER_MM), (160, 3 * OVER_MM)],
        [80],
        id="under_then_a_single_over_again",
    ),
    pytest.param(
        # 100 ms spacing: 30 mm is exactly 300 mm/s, 33 mm is 330 mm/s.
        [(100, 30.0), (200, 60.0), (300, 93.0), (400, 126.0)],
        [400],
        id="the_speed_is_distance_over_controller_time",
    ),
    pytest.param(
        # The repeated time stamp is skipped: it neither counts nor resets the count.
        [(40, OVER_MM), (40, OVER_MM), (80, 2 * OVER_MM)],
        [80],
        id="a_repeated_time_stamp_is_skipped",
    ),
    pytest.param(
        [(40, OVER_MM), (40, 500.0)],
        [],
        id="a_repeated_time_stamp_never_evaluates",
    ),
    pytest.param(
        # The controller's clock jumps back a long way: the rule is not switched off until the
        # clock has caught up again.
        [(40, OVER_MM), (100_000, 0.0), (5, 0.0), (45, OVER_MM), (85, 2 * OVER_MM)],
        [85],
        id="a_backward_time_stamp_cannot_switch_the_rule_off",
    ),
    pytest.param(
        [(40, math.nan), (80, 0.0)],
        [80],
        id="a_nan_position_counts_as_over",
    ),
    pytest.param(
        [(40, math.inf), (80, 0.0)],
        [80],
        id="an_infinite_position_counts_as_over",
    ),
    pytest.param(
        [(40, 1e308), (80, -1e308)],
        [80],
        id="an_overflowing_speed_counts_as_over",
    ),
]


@pytest.mark.parametrize(("rows", "expected"), SPEED_TABLES)
def test_the_speed_rule_table(rows: list[tuple[int, float]], expected: list[int]) -> None:
    """Rows of ``(controller ms, x mm)`` after the reference view at ``(0, 0)``; the times at
    which ``latch`` ``drag_speed`` comes back. Proven by breaking the product: each of these
    changes makes at least one row fail: ``>`` made ``>=`` (exactly_at_the_limit); the
    ``DRAG_SPEED_EVALUATIONS`` count made 1 (one_evaluation_over); the non-finite mapping removed
    (a_nan_position_counts_as_over); the backward stamp not made the reference
    (a_backward_time_stamp_cannot_switch_the_rule_off)."""
    sup = on()
    assert latches(sup, rows) == expected


def test_the_latch_reports_the_measured_speed() -> None:
    sup = on()
    sup.update(view(40, OVER_MM))
    decision = sup.update(view(80, 2 * OVER_MM))
    assert decision.latch == "drag_speed"
    assert decision.speed_mm_s == pytest.approx(325.0)
    sup = on()
    sup.update(view(40, math.nan))
    decision = sup.update(view(80, 0.0))
    assert decision.latch == "drag_speed"
    assert decision.speed_mm_s is not None
    assert math.isinf(decision.speed_mm_s) or math.isnan(decision.speed_mm_s)


def test_the_speed_is_the_distance_in_three_dimensions() -> None:
    # Per 50 ms: (9, 12) is 15 mm, exactly 300 mm/s; (12, 16) is 20 mm, 400 mm/s.
    sup = on()
    for k in range(1, 10):
        decision = sup.update(view(50 * k, 9.0 * k, y_mm=12.0 * k))
        assert decision.latch is None, k
    sup = on()
    sup.update(view(50, 12.0, z_mm=16.0))
    assert sup.update(view(100, 24.0, z_mm=32.0)).latch == "drag_speed"
    # Every axis counts: 9 mm per 40 ms in one axis is 225 mm/s; in each of three, 390 mm/s.
    sup = on()
    sup.update(view(40, 9.0))
    assert sup.update(view(80, 18.0)).latch is None
    sup = on()
    sup.update(view(40, 9.0, y_mm=9.0, z_mm=9.0))
    assert sup.update(view(80, 18.0, y_mm=18.0, z_mm=18.0)).latch == "drag_speed"


def test_a_stale_view_between_two_overs_forgets_the_count() -> None:
    """Proven by breaking the product: with ``self._over_count = 0`` removed from the stale
    branch of the speed rule this latches at 80."""
    sup = on()
    assert latches(sup, [(40, OVER_MM)]) == []
    decision = sup.update(view(60, 1.5 * OVER_MM, fresh=False))
    assert decision == NOTHING_OURS
    assert sup.update(view(80, 2 * OVER_MM)).latch is None
    # The rule still works afterwards: at the latest two evaluations later it latches.
    got = latches(sup, [(120, 3 * OVER_MM), (160, 4 * OVER_MM)])
    assert got[-1:] == [160]


def test_stale_views_alone_never_latch() -> None:
    sup = on()
    for k in range(1, 50):
        assert sup.update(view(40 * k, k * 100.0, fresh=False)) == NOTHING_OURS


def test_the_cap_is_the_configured_tool_speed_cap() -> None:
    """325 mm/s: over the limit for a cap of 250 mm/s, under it for 300 mm/s (limit 360)."""
    rows = steady(OVER_MM, 6)
    assert latches(on(tool_speed_cap_mm_s=250.0), rows, tool_speed_cap_mm_s=250.0) != []
    assert latches(on(tool_speed_cap_mm_s=300.0), rows, tool_speed_cap_mm_s=300.0) == []
    assert latches(on(tool_speed_cap_mm_s=100.0), steady(5.0, 2), tool_speed_cap_mm_s=100.0) == [80]


def test_the_speed_rule_is_not_needed_for_the_others() -> None:
    """Motion slower than the limit does not hide the limit, unattended or session rules."""
    sup = on()
    sup.update(view(40, 0.5 * AT_MM))
    decision = sup.update(view(80, AT_MM, limit_joint=1))
    assert (decision.end, decision.latch) == ("limit", None)
