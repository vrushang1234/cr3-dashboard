"""T4.2 criteria 1 to 5: the Stop sequencer, table-driven from motion.md section 12."""

from __future__ import annotations

import ast
import sys
from pathlib import Path

import pytest

from backend.safety.stop import (
    PHASES,
    StopAction,
    StopInputs,
    StopSequencer,
    StopStatus,
)

NS = 1_000_000_000
A = StopAction


def inputs(
    t_s: float,
    *,
    stream: bool = False,
    motionless: bool | None = True,
    drag: bool = False,
) -> StopInputs:
    return StopInputs(
        now_ns=round(t_s * NS), stream_active=stream, motionless=motionless, drag_ours=drag
    )


# -- the unlatched state and the constants -------------------------------------------------------


def test_phases_are_the_five_stop_phases() -> None:
    assert PHASES == ("planned_stop", "reset_robot", "disable_robot", "estop_required", "at_rest")


def test_an_unlatched_sequencer_has_no_status_and_advance_returns_nothing() -> None:
    seq = StopSequencer()
    assert seq.status == StopStatus(
        latched=False, phase=None, cause=None, armed=False, phase_since_ns=None
    )
    assert seq.advance(inputs(1.0, motionless=False)) == ()
    assert seq.status.latched is False


def test_status_fields_after_latch() -> None:
    seq = StopSequencer()
    seq.latch("operator", inputs(10.0, motionless=False))
    status = seq.status
    assert (status.latched, status.phase, status.cause, status.armed) == (
        True,
        "planned_stop",
        "operator",
        True,
    )
    assert status.phase_since_ns == 10 * NS


# -- criterion 1: the table ----------------------------------------------------------------------


@pytest.mark.parametrize(
    ("kwargs", "armed"),
    [
        ({"motionless": False}, True),
        ({"stream": True, "motionless": True}, True),
        ({"drag": True, "motionless": True}, True),
        ({"stream": True, "motionless": None}, True),
        ({"motionless": None}, False),
        ({"motionless": True}, False),
    ],
)
def test_armed_at_latch_when_stream_drag_or_fresh_motion(
    kwargs: dict[str, object], armed: bool
) -> None:
    seq = StopSequencer()
    seq.latch("operator", inputs(0.0, **kwargs))  # type: ignore[arg-type]
    assert seq.status.armed is armed


def test_latch_returns_send_stop_drag_when_drag_is_ours_and_only_then() -> None:
    assert A.SEND_STOP_DRAG in StopSequencer().latch("operator", inputs(0.0, drag=True))
    assert A.SEND_STOP_DRAG not in StopSequencer().latch("operator", inputs(0.0, motionless=False))


def test_an_armed_arm_that_stops_in_time_reaches_at_rest_with_no_escalation() -> None:
    seq = StopSequencer()
    seq.latch("operator", inputs(0.0, motionless=False))
    assert seq.advance(inputs(0.5, motionless=False)) == ()
    assert seq.advance(inputs(1.0, motionless=True)) == ()
    assert seq.status.phase == "at_rest"
    assert seq.status.latched is True


def test_an_armed_arm_that_does_not_stop_escalates_on_the_schedule() -> None:
    seq = StopSequencer()
    assert seq.latch("operator", inputs(0.0, motionless=False)) == ()
    assert seq.advance(inputs(1.499, motionless=False)) == ()
    assert seq.status.phase == "planned_stop"
    actions = seq.advance(inputs(1.5, motionless=False))
    assert actions == (A.ABORT_STREAM, A.SEND_RESET)
    assert seq.status.phase == "reset_robot"
    assert seq.status.phase_since_ns == round(1.5 * NS)
    assert seq.advance(inputs(2.499, motionless=False)) == ()
    assert seq.advance(inputs(2.5, motionless=False)) == (A.SEND_DISABLE,)
    assert seq.status.phase == "disable_robot"
    assert seq.advance(inputs(3.999, motionless=False)) == ()
    assert seq.status.phase == "disable_robot"
    assert seq.advance(inputs(4.0, motionless=False)) == ()
    assert seq.status.phase == "estop_required"  # exactly 4.0 s after the latch


@pytest.mark.parametrize("stop_at_s", [0.2, 1.6, 2.6, 4.5])
def test_motionless_leaves_any_rung_for_at_rest(stop_at_s: float) -> None:
    seq = StopSequencer()
    seq.latch("operator", inputs(0.0, motionless=False))
    steps = round(stop_at_s / 0.02)
    for i in range(steps):
        seq.advance(inputs(i * 0.02, motionless=False))
    seq.advance(inputs(stop_at_s, motionless=True))
    assert seq.status.phase == "at_rest"


def test_a_stream_still_active_keeps_planned_stop_from_resting() -> None:
    seq = StopSequencer()
    seq.latch("operator", inputs(0.0, stream=True, motionless=True))
    assert seq.advance(inputs(0.5, stream=True, motionless=True)) == ()
    assert seq.status.phase == "planned_stop"
    seq.advance(inputs(0.6, stream=False, motionless=True))
    assert seq.status.phase == "at_rest"


def test_unknown_feedback_counts_as_not_motionless() -> None:
    seq = StopSequencer()
    seq.latch("operator", inputs(0.0, motionless=False))
    seq.advance(inputs(1.0, motionless=None))
    assert seq.status.phase == "planned_stop"
    assert seq.advance(inputs(1.5, motionless=None)) == (A.ABORT_STREAM, A.SEND_RESET)
    assert seq.advance(inputs(2.0, motionless=None)) == ()
    assert seq.status.phase == "reset_robot"


def test_estop_required_is_left_only_for_at_rest() -> None:
    seq = StopSequencer()
    seq.latch("operator", inputs(0.0, motionless=False))
    for i in range(220):
        seq.advance(inputs(i * 0.02, motionless=False))
    assert seq.status.phase == "estop_required"
    assert seq.advance(inputs(100.0, motionless=False)) == ()
    assert seq.advance(inputs(200.0, motionless=None)) == ()
    assert seq.status.phase == "estop_required"
    seq.advance(inputs(300.0, motionless=True))
    assert seq.status.phase == "at_rest"


def test_custom_timeouts_are_used() -> None:
    seq = StopSequencer(planned_timeout_s=0.1, reset_timeout_s=0.2, disable_timeout_s=0.3)
    seq.latch("operator", inputs(0.0, motionless=False))
    assert seq.advance(inputs(0.1, motionless=False)) == (A.ABORT_STREAM, A.SEND_RESET)
    assert seq.advance(inputs(0.3, motionless=False)) == (A.SEND_DISABLE,)
    seq.advance(inputs(0.6, motionless=False))
    assert seq.status.phase == "estop_required"


@pytest.mark.parametrize("bad", [0.0, -1.0, float("nan"), float("inf")])
def test_a_bad_timeout_is_a_value_error(bad: float) -> None:
    with pytest.raises(ValueError, match="timeout"):
        StopSequencer(planned_timeout_s=bad)


# -- unarmed sequences ---------------------------------------------------------------------------


def test_an_unarmed_sequence_never_escalates_while_the_arm_is_not_seen_moving() -> None:
    seq = StopSequencer()
    assert seq.latch("operator", inputs(0.0, motionless=None)) == ()
    for t_s in (1.0, 2.0, 5.0, 60.0):
        assert seq.advance(inputs(t_s, motionless=None)) == ()
    assert seq.status.phase == "planned_stop"
    assert seq.status.armed is False


def test_an_unarmed_sequence_with_the_arm_at_rest_reaches_at_rest() -> None:
    seq = StopSequencer()
    seq.latch("operator", inputs(0.0, motionless=True))
    seq.advance(inputs(0.02, motionless=True))
    assert seq.status.phase == "at_rest"


def test_ruling_an_unarmed_sequence_arms_itself_when_the_arm_is_seen_moving() -> None:
    """Orchestrator's ruling: escalation is then counted from that moment."""
    seq = StopSequencer()
    seq.latch("operator", inputs(0.0, motionless=None))
    assert seq.advance(inputs(3.0, motionless=None)) == ()
    assert seq.advance(inputs(5.0, motionless=False)) == ()  # seen moving: armed from here
    assert seq.status.armed is True
    assert seq.status.phase == "planned_stop"
    assert seq.advance(inputs(6.499, motionless=False)) == ()
    assert seq.advance(inputs(6.5, motionless=False)) == (A.ABORT_STREAM, A.SEND_RESET)
    assert seq.advance(inputs(7.5, motionless=False)) == (A.SEND_DISABLE,)
    seq.advance(inputs(9.0, motionless=False))
    assert seq.status.phase == "estop_required"


def test_ruling_a_self_armed_sequence_still_rests_when_the_arm_stops() -> None:
    seq = StopSequencer()
    seq.latch("operator", inputs(0.0, motionless=None))
    seq.advance(inputs(1.0, motionless=False))
    seq.advance(inputs(1.5, motionless=True))
    assert seq.status.phase == "at_rest"


# -- criteria 3 and 4: once only ----------------------------------------------------------------


def test_a_second_latch_changes_nothing_and_returns_nothing() -> None:
    seq = StopSequencer()
    seq.latch("operator", inputs(0.0, motionless=False))
    before = seq.status
    assert seq.latch("tracking_error", inputs(1.0, motionless=False, drag=True)) == ()
    assert seq.status == before
    assert seq.status.cause == "operator"
    seq.advance(inputs(1.5, motionless=False))
    mid = seq.status
    assert seq.latch("stalled", inputs(1.6, motionless=False)) == ()
    assert seq.status == mid  # a latch during a running sequence does not restart it


def test_every_action_is_returned_exactly_once_in_the_worst_case() -> None:
    seq = StopSequencer()
    seen: list[A] = list(seq.latch("operator", inputs(0.0, drag=True, motionless=False)))
    for i in range(1, 600):
        seen.extend(seq.advance(inputs(i * 0.02, drag=True, stream=True, motionless=False)))
    assert sorted(a.value for a in seen) == sorted(
        [A.SEND_STOP_DRAG.value, A.ABORT_STREAM.value, A.SEND_RESET.value, A.SEND_DISABLE.value]
    )


# -- clear ---------------------------------------------------------------------------------------


@pytest.mark.parametrize("t_s", [0.0, 1.6, 2.6, 4.2])
def test_clear_is_a_value_error_before_at_rest(t_s: float) -> None:
    seq = StopSequencer()
    seq.latch("operator", inputs(0.0, motionless=False))
    seq.advance(inputs(t_s, motionless=False))
    with pytest.raises(ValueError, match=r".*"):
        seq.clear()
    assert seq.status.latched is True


def test_clear_on_an_unlatched_sequencer_is_a_value_error() -> None:
    with pytest.raises(ValueError, match=r".*"):
        StopSequencer().clear()


def test_clear_at_rest_unlatches_and_a_new_sequence_may_start() -> None:
    seq = StopSequencer()
    seq.latch("operator", inputs(0.0, motionless=False))
    seq.advance(inputs(0.1, motionless=True))
    seq.clear()
    assert seq.status.latched is False
    assert seq.status.phase is None
    again = seq.latch("tracking_error", inputs(5.0, motionless=False, drag=True))
    assert again == (A.SEND_STOP_DRAG,)
    assert seq.status.cause == "tracking_error"
    assert seq.advance(inputs(6.5, motionless=False)) == (A.ABORT_STREAM, A.SEND_RESET)


# -- criterion 5 --------------------------------------------------------------------------------


def test_the_module_imports_only_the_standard_library_and_reads_no_clock() -> None:
    source = Path("backend/safety/stop.py").read_text(encoding="utf-8")
    tree = ast.parse(source)
    modules: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            modules.update(alias.name.split(".")[0] for alias in node.names)
        elif isinstance(node, ast.ImportFrom) and node.module:
            modules.add(node.module.split(".")[0])
    assert "backend" not in modules
    assert not modules - set(sys.stdlib_module_names) - {"__future__"}
    assert not modules & {"time", "datetime", "asyncio", "threading"}  # no clock can be read
