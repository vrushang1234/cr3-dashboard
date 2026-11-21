"""T6.29 tests: the guards of `core.md` 7.3 as amended by BOARD.md rulings 141(c), 141(d) and
142(a), as unit tests of the table (`check_command` with `GuardFacts`).

- G3's new clause: under a latched Stop, `stop_at_rest` false (the core folds into it "the
  sequence at rest, no `DisableRobot()` outstanding, no restart due") refuses
  `stop_in_progress`, in every state of every row that G3 guards, after `confirmation_void` and
  `not_at_rest`; never without the latch; a row that the latch refuses before the guards
  (`drag_start`, `gripper_home`) keeps `state_refused`.
- `power_on`: no guard in the table, and one refusal after it: under a latched Stop with the
  sequence not at rest, `stop_in_progress`; allowed at rest under the latch (ruling 142(a)).
- G4 with `disable_outstanding` in every column of `disable` and `auto_disable` (ruling 141(d)):
  `stop_in_progress` in the error, external-control and latched states alike; the `Y` cells
  (no guard) are cells the record can never meet, because a record exists only under its latch
  (G2 refuses Clear Stop while it is outstanding) and no state with the latch set is one of them
  (shown over a grid of `derive_state`).
"""

from __future__ import annotations

import itertools
from collections.abc import Iterator

import pytest

from backend.core.capabilities import ALL_CAPABILITIES
from backend.core.snapshot import LinkState, LinkStatus
from backend.core.state_machine import (
    COMMAND_TABLE,
    CommandKind,
    GuardFacts,
    RobotState,
    StateInputs,
    check_command,
    derive_state,
)

S = RobotState
C = CommandKind
G3_ROWS = (C.ENABLE, C.DRAG_START, C.GRIPPER_HOME)  # core.md 7.3: the rows whose guard names G3
REFUSED_UNDER_LATCH = (C.DRAG_START, C.GRIPPER_HOME)  # motion-starting and gripper commands


def facts(**overrides: object) -> GuardFacts:
    base: dict[str, object] = {
        "dashboard_up": True,
        "feedback_fresh": True,
        "at_rest": True,
        "enable_status": 1,
        "stop_latched": False,
        "stop_at_rest": True,
        "external_latched": False,
        "operation_pending": False,
        "limits_configured": True,
        "gate_ready": True,
        "command_late": False,
        "confirmation_ok": True,
        "plan_ok": True,
        "has_end_effector": True,
        "end_effector_ok": True,
        "gripper_homed": True,
        "disable_outstanding": False,
    }
    base.update(overrides)
    return GuardFacts(**base)  # type: ignore[arg-type]


def verdict(kind: CommandKind, state: RobotState, f: GuardFacts) -> tuple[bool, str | None]:
    v = check_command(kind, state, f, implemented=ALL_CAPABILITIES, granted=ALL_CAPABILITIES)
    return v.allowed, v.code


def cells(kind: CommandKind, mark: str) -> list[RobotState]:
    return [state for state, cell in COMMAND_TABLE[kind].items() if cell == mark]


# -- G3 (ruling 141(c)) --------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("kind", "state"), [(k, s) for k in G3_ROWS for s in cells(k, "g")], ids=str
)
def test_g3_refuses_stop_in_progress_under_a_latch_not_at_rest(
    kind: CommandKind, state: RobotState
) -> None:
    in_progress = facts(stop_latched=True, stop_at_rest=False)
    expected = "state_refused" if kind in REFUSED_UNDER_LATCH else "stop_in_progress"
    assert verdict(kind, state, in_progress) == (False, expected)
    # Only under the latch: the same facts without it are allowed.
    assert verdict(kind, state, facts(stop_latched=False, stop_at_rest=False)) == (True, None)
    if kind not in REFUSED_UNDER_LATCH:
        # Under the latch at rest with nothing outstanding: allowed (ruling 142(a)).
        assert verdict(kind, state, facts(stop_latched=True, stop_at_rest=True)) == (True, None)
        # The clause comes after the token and the arm's rest.
        assert verdict(
            kind, state, facts(stop_latched=True, stop_at_rest=False, confirmation_ok=False)
        ) == (False, "confirmation_void")
        assert verdict(
            kind, state, facts(stop_latched=True, stop_at_rest=False, at_rest=False)
        ) == (False, "not_at_rest")


def test_g3_rows_are_the_ones_the_table_names() -> None:
    """The rows above are every row that has a `g` cell guarded by G3 (core.md 7.3): enable in
    DIS, EUNC, PAUS and LATCH; drag_start in IDLE; gripper_home in five states."""
    assert cells(C.ENABLE, "g") == [
        S.DISABLED,
        S.ENABLED_UNCLAIMED,
        S.PAUSED,
        S.STOP_LATCHED,
    ]
    assert cells(C.DRAG_START, "g") == [S.ENABLED_IDLE]
    assert S.STOP_LATCHED not in cells(C.GRIPPER_HOME, "g")


# -- power_on (rulings 141(c), 142(a)) ----------------------------------------------------------


def test_power_on_is_refused_stop_in_progress_under_a_latch_not_at_rest() -> None:
    assert verdict(C.POWER_ON, S.POWERED_OFF, facts(stop_latched=True, stop_at_rest=False)) == (
        False,
        "stop_in_progress",
    )
    assert verdict(C.POWER_ON, S.POWERED_OFF, facts(stop_latched=True, stop_at_rest=True)) == (
        True,
        None,
    )
    assert verdict(C.POWER_ON, S.POWERED_OFF, facts(stop_latched=False, stop_at_rest=False)) == (
        True,
        None,
    )
    # busy (step 3) comes first; the table's '-' cells stay state_refused.
    assert verdict(
        C.POWER_ON,
        S.POWERED_OFF,
        facts(stop_latched=True, stop_at_rest=False, operation_pending=True),
    ) == (False, "busy")
    for state in cells(C.POWER_ON, "-"):
        assert verdict(C.POWER_ON, state, facts(stop_latched=True, stop_at_rest=False)) == (
            False,
            "state_refused",
        ), state


# -- G4 in every column (ruling 141(d)) -----------------------------------------------------------


def _good_for_g4(state: RobotState, **overrides: object) -> GuardFacts:
    """Facts under which G4's other clauses hold in `state`."""
    base: dict[str, object] = {
        "enable_status": 1,
        "at_rest": True,
        "stop_latched": state is S.STOP_LATCHED,
        "stop_at_rest": True,
    }
    base.update(overrides)
    return facts(**base)


@pytest.mark.parametrize("kind", [C.DISABLE, C.AUTO_DISABLE], ids=str)
@pytest.mark.parametrize("state", list(RobotState), ids=str)
def test_g4_refuses_while_the_disable_is_outstanding_in_every_column(
    kind: CommandKind, state: RobotState
) -> None:
    cell = COMMAND_TABLE[kind][state]
    outstanding = _good_for_g4(state, disable_outstanding=True)
    clear = _good_for_g4(state)
    if cell == "-":
        assert verdict(kind, state, outstanding) == (False, "state_refused")
    elif cell == "g":
        assert verdict(kind, state, outstanding) == (False, "stop_in_progress")
        assert verdict(kind, state, clear) == (True, None)
    else:
        # `Y`: no guard. Never met with the record (see the next test).
        assert cell == "Y"
        assert state in (S.ENABLED_UNCLAIMED, S.ENABLED_IDLE, S.PAUSED)


def test_g4_in_err_and_ext_keeps_its_order() -> None:
    """In ERR and EXT the first two clauses come first (`state_refused`, `not_at_rest`), then the
    outstanding disable; under the latch, the sequence's phase, then the outstanding disable."""
    for state in (S.ERROR, S.EXTERNAL_CONTROL):
        for kind in (C.DISABLE, C.AUTO_DISABLE):
            if COMMAND_TABLE[kind][state] != "g":
                continue
            assert verdict(kind, state, facts(enable_status=0, disable_outstanding=True)) == (
                False,
                "state_refused",
            )
            assert verdict(kind, state, facts(at_rest=False, disable_outstanding=True)) == (
                False,
                "not_at_rest",
            )
            assert verdict(kind, state, facts(disable_outstanding=True)) == (
                False,
                "stop_in_progress",
            )
    assert verdict(
        C.DISABLE,
        S.STOP_LATCHED,
        facts(stop_latched=True, stop_at_rest=True, disable_outstanding=True),
    ) == (False, "stop_in_progress")


def _link(port: str, state: LinkState) -> LinkStatus:
    return LinkStatus(port, state, None if state is LinkState.UP else "refused", 0, 0, None)  # type: ignore[arg-type]


def _latched_inputs() -> Iterator[StateInputs]:
    up = (_link("dashboard", LinkState.UP), _link("feedback", LinkState.UP))
    down = (_link("dashboard", LinkState.DOWN), _link("feedback", LinkState.UP))
    for (dash, feed), mode, flags in itertools.product(
        (up, down), (-1, 1, 2, 3, 4, 5, 6, 7, 8, 9, 10, 11), itertools.product((0, 1), repeat=7)
    ):
        error, ext, enabled, drag, stream, settle, queued = flags
        yield StateInputs(
            dashboard=dash,
            feedback_link=feed,
            robot_type_ok=True,
            robot_mode=mode,
            error_status=error,
            run_queued_cmd=queued,
            session_enabled=bool(enabled),
            stop_latched=True,
            stop_cause="operator",
            external_latched=bool(ext),
            external_reason="moved_elsewhere" if ext else None,
            drag_ours=bool(drag),
            stream_active=bool(stream),
            queue_move_active=False,
            in_settle_time=bool(settle),
            drag_status=drag,
        )


def test_no_state_with_the_latch_set_is_a_y_cell_of_disable() -> None:
    """Why the `Y` cells need no G4: with the latch set the state is one of D1 to D9, and
    every such cell of `disable` and `auto_disable` refuses an outstanding disable."""
    seen: set[RobotState] = set()
    for inputs in _latched_inputs():
        state, _ = derive_state(inputs)
        seen.add(state)
        for kind in (C.DISABLE, C.AUTO_DISABLE):
            allowed, code = verdict(kind, state, _good_for_g4(state, disable_outstanding=True))
            assert not allowed, (kind, state, inputs)
            assert code in ("state_refused", "stop_in_progress"), (kind, state, code)
    assert {S.ERROR, S.EXTERNAL_CONTROL, S.STOP_LATCHED, S.DISABLED} <= seen
    assert not seen & {S.ENABLED_UNCLAIMED, S.ENABLED_IDLE, S.PAUSED}
