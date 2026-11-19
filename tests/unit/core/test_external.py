"""T4.3 criterion 4: external-control detection (core.md 6.2), driven with constructed facts."""

from __future__ import annotations

import pytest

from backend.core.external import (
    DISABLED_ELSEWHERE,
    DRAG_STARTED_ELSEWHERE,
    EXTERNAL_CONFIRM_MS,
    MOVED_ELSEWHERE,
    SPEED_RATIO_CHANGED,
    ExternalDetector,
    ExternalFacts,
)
from backend.core.operations import OperationKind

MS = 1_000_000
T0 = 1_000 * 1_000_000_000


def facts(at_ms: float, **kw: object) -> ExternalFacts:
    values: dict[str, object] = {
        "session_enabled": True,
        "robot_mode": 5,
        "enable_status": 1,
        "error_status": 0,
        "drag_status": 0,
        "speed_scaling": 50.0,
        "recorded_speed_scaling": 50.0,
        "drag_ours": False,
        "stream_active": False,
        "in_settle_time": False,
        "explaining_operation": None,
    }
    values.update(kw)
    return ExternalFacts(now_ns=T0 + round(at_ms * MS), **values)  # type: ignore[arg-type]


def primed() -> ExternalDetector:
    detector = ExternalDetector()
    assert detector.update(facts(0)) is None
    return detector


def test_the_reason_names() -> None:
    assert DISABLED_ELSEWHERE == "disabled_elsewhere"
    assert SPEED_RATIO_CHANGED == "speed_ratio_changed"
    assert EXTERNAL_CONFIRM_MS == 100
    # Orchestrator's ruling: the latched reasons are named apart from the derived ones.
    assert DRAG_STARTED_ELSEWHERE == "drag_started_during_session"
    assert MOVED_ELSEWHERE == "moved_during_session"


def hold_and_latch(detector: ExternalDetector, start_ms: float, **bad: object) -> str | None:
    """Feed the same bad facts from `start_ms`; returns the reason, checking the 100 ms wait."""
    assert detector.update(facts(start_ms, **bad)) is None
    assert detector.update(facts(start_ms + EXTERNAL_CONFIRM_MS - 1, **bad)) is None
    return detector.update(facts(start_ms + EXTERNAL_CONFIRM_MS, **bad))


def test_a_healthy_session_reports_nothing() -> None:
    detector = ExternalDetector()
    for at_ms in range(0, 2000, 20):
        assert detector.update(facts(at_ms)) is None


# -- the four rows ---------------------------------------------------------------------------------


def test_disabled_elsewhere_by_enable_status_1_to_0() -> None:
    detector = primed()
    reason = hold_and_latch(detector, 20, enable_status=0, robot_mode=4)
    assert reason == DISABLED_ELSEWHERE


def test_disabled_elsewhere_by_mode_5_or_7_to_4_or_3() -> None:
    for before, after in ((5, 4), (7, 4), (5, 3), (7, 3)):
        detector = ExternalDetector()
        assert detector.update(facts(0, robot_mode=before)) is None
        reason = hold_and_latch(detector, 20, robot_mode=after, enable_status=1)
        assert reason == DISABLED_ELSEWHERE, (before, after)


def test_speed_ratio_changed() -> None:
    detector = primed()
    reason = hold_and_latch(detector, 20, speed_scaling=80.0)
    assert reason == SPEED_RATIO_CHANGED


def test_drag_started_elsewhere_is_the_latched_during_session_reason() -> None:
    detector = primed()
    reason = hold_and_latch(detector, 20, drag_status=1, robot_mode=6)
    assert reason == "drag_started_during_session"


def test_moved_elsewhere_is_the_latched_during_session_reason() -> None:
    detector = primed()
    reason = hold_and_latch(detector, 20, robot_mode=7)
    assert reason == "moved_during_session"


def test_ours_is_not_elsewhere() -> None:
    detector = primed()
    assert hold_and_latch(detector, 20, drag_status=1, robot_mode=6, drag_ours=True) is None
    detector = primed()
    assert hold_and_latch(detector, 20, robot_mode=7, stream_active=True) is None
    detector = primed()
    assert hold_and_latch(detector, 20, robot_mode=7, in_settle_time=True) is None


def test_the_reason_is_reported_once() -> None:
    detector = primed()
    assert hold_and_latch(detector, 20, speed_scaling=80.0) == SPEED_RATIO_CHANGED
    for at_ms in range(200, 1000, 20):
        assert detector.update(facts(at_ms, speed_scaling=80.0)) is None


def test_reset_starts_afresh() -> None:
    detector = primed()
    assert hold_and_latch(detector, 20, speed_scaling=80.0) == SPEED_RATIO_CHANGED
    detector.reset()
    assert detector.update(facts(500)) is None
    assert hold_and_latch(detector, 520, speed_scaling=80.0) == SPEED_RATIO_CHANGED


# -- the 100 ms confirmation ---------------------------------------------------------------------


def test_an_observation_that_goes_away_before_100_ms_does_not_latch() -> None:
    detector = primed()
    assert detector.update(facts(20, speed_scaling=80.0)) is None
    assert detector.update(facts(90, speed_scaling=80.0)) is None
    assert detector.update(facts(100)) is None  # back to normal
    assert detector.update(facts(150, speed_scaling=80.0)) is None  # the clock restarts here
    assert detector.update(facts(249, speed_scaling=80.0)) is None
    assert detector.update(facts(250, speed_scaling=80.0)) == SPEED_RATIO_CHANGED


def test_an_alarm_within_the_100_ms_prevents_the_latch() -> None:
    detector = primed()
    assert detector.update(facts(20, robot_mode=4, enable_status=0)) is None
    assert detector.update(facts(80, robot_mode=9, enable_status=0, error_status=1)) is None
    assert detector.update(facts(130, robot_mode=9, enable_status=0, error_status=1)) is None
    assert detector.update(facts(400, robot_mode=9, enable_status=0, error_status=1)) is None


def test_an_estop_reads_as_an_alarm_not_as_disabled_elsewhere() -> None:
    detector = primed()
    for at_ms in range(20, 600, 20):
        assert detector.update(facts(at_ms, robot_mode=9, enable_status=0, error_status=1)) is None


def test_nothing_is_reported_while_error_status_is_1() -> None:
    detector = primed()
    assert hold_and_latch(detector, 20, speed_scaling=80.0, error_status=1) is None
    detector = primed()
    assert hold_and_latch(detector, 20, robot_mode=7, error_status=1) is None


def test_nothing_is_reported_while_the_session_is_not_enabled() -> None:
    detector = ExternalDetector()
    for at_ms in range(0, 600, 20):
        assert (
            detector.update(facts(at_ms, session_enabled=False, enable_status=0, robot_mode=4))
            is None
        )
    assert hold_and_latch(detector, 700, session_enabled=False, speed_scaling=80.0) is None


# -- explaining operations -----------------------------------------------------------------------


def test_a_pending_disable_prevents_disabled_elsewhere() -> None:
    detector = primed()
    got = hold_and_latch(
        detector,
        20,
        enable_status=0,
        robot_mode=4,
        explaining_operation=OperationKind.DISABLE,
    )
    assert got is None


def test_a_pending_enable_explains_a_change_of_the_speed_ratio() -> None:
    detector = primed()
    got = hold_and_latch(
        detector, 20, speed_scaling=80.0, explaining_operation=OperationKind.ENABLE
    )
    assert got is None


def test_other_pending_operations_do_not_explain() -> None:
    detector = primed()
    got = hold_and_latch(
        detector, 20, speed_scaling=80.0, explaining_operation=OperationKind.CLEAR_STOP
    )
    assert got == SPEED_RATIO_CHANGED


# -- M6 (T6.5): drag mode of ours (criterion 6; gripper.md 11.2; BOARD.md ruling 118(a)) ----------

# Drag mode of ours as the controller is assumed to report it (gripper.md 11).
DRAG = {"drag_ours": True, "robot_mode": 6, "drag_status": 1}


def feed(detector: ExternalDetector, start_ms: int, end_ms: int, **kw: object) -> list[str]:
    """Every 20 ms from ``start_ms`` up to ``end_ms`` (exclusive); the reasons reported."""
    got = [detector.update(facts(at_ms, **kw)) for at_ms in range(start_ms, end_ms, 20)]
    return [reason for reason in got if reason is not None]


SUSPENDED = [
    pytest.param({"enable_status": 0}, id="enable_status_falls"),
    pytest.param({"enable_status": 0, "robot_mode": 4}, id="disabled_mode_4"),
    pytest.param({"robot_mode": 3, "enable_status": 0}, id="powered_off_mode_3"),
    pytest.param({"speed_scaling": 80.0}, id="speed_ratio"),
    pytest.param({"robot_mode": 7, "at_rest": False, "drag_status": 1}, id="mode_7_motion"),
    pytest.param({"robot_mode": 7, "at_rest": False, "drag_status": 0}, id="mode_7_flag_off"),
]


@pytest.mark.parametrize("bad", SUSPENDED)
def test_the_three_rows_neither_start_nor_hold_during_drag_of_ours(bad: dict[str, object]) -> None:
    """Proven by breaking the product: with the ``_SUSPENDED_IN_DRAG`` check of ``_observe``
    removed this fails for every case."""
    detector = primed()
    assert feed(detector, 20, 5_000, **{**DRAG, **bad}) == []


@pytest.mark.parametrize("bad", SUSPENDED)
def test_an_observation_in_progress_is_dropped_when_drag_of_ours_begins(
    bad: dict[str, object],
) -> None:
    detector = primed()
    assert detector.update(facts(20, **bad)) is None  # seen, not yet confirmed
    assert feed(detector, 40, 2_000, **{**DRAG, **bad}) == []


@pytest.mark.parametrize("mode", [2, 8, 11])
def test_modes_2_8_and_11_latch_during_drag_of_ours(mode: int) -> None:
    """Ruling 7's row is unchanged in drag mode of ours."""
    detector = primed()
    assert feed(detector, 20, 200, **DRAG) == []
    reason = hold_and_latch(detector, 200, drag_ours=True, drag_status=1, robot_mode=mode)
    assert reason == MODE_REASONS[mode]


MODE_REASONS = {
    2: "mode_brake_open_during_session",
    8: "mode_recording_during_session",
    11: "mode_jog_during_session",
}


def test_drag_mode_of_ours_is_not_drag_started_elsewhere() -> None:
    detector = primed()
    assert feed(detector, 20, 3_000, **DRAG) == []
    detector = primed()
    assert feed(detector, 20, 3_000, drag_ours=True, drag_status=1, robot_mode=5) == []


def test_drag_started_elsewhere_still_latches_with_drag_ours_false() -> None:
    detector = primed()
    assert hold_and_latch(detector, 20, drag_status=1, robot_mode=5) == DRAG_STARTED_ELSEWHERE


# Ruling 118(a): the comparison values are kept as they were when the suspension began.


@pytest.mark.parametrize(
    "disabled",
    [
        {"enable_status": 0, "robot_mode": 4},
        {"enable_status": 0, "robot_mode": 5},
        {"enable_status": 1, "robot_mode": 4},
        {"enable_status": 0, "robot_mode": 3},
    ],
)
def test_an_arm_disabled_during_drag_of_ours_latches_after_it_ends(
    disabled: dict[str, object],
) -> None:
    """Proven by breaking the product: with ruling 118(a)'s branch in ``update`` removed (the
    previous values always updated) this never latches."""
    detector = primed()
    assert feed(detector, 20, 500, **DRAG) == []
    # The arm is disabled from elsewhere while drag mode of ours is on: nothing yet.
    assert feed(detector, 500, 3_000, drag_ours=True, drag_status=0, **disabled) == []
    # Drag mode of ours has ended (drag_ours false); the ordinary 100 ms confirmation applies.
    assert detector.update(facts(3_000, **disabled)) is None
    assert detector.update(facts(3_000 + EXTERNAL_CONFIRM_MS - 1, **disabled)) is None
    assert detector.update(facts(3_000 + EXTERNAL_CONFIRM_MS, **disabled)) == DISABLED_ELSEWHERE


def test_the_kept_values_are_those_from_before_the_suspension_began() -> None:
    """Mode 7 before drag mode, mode 4 after: the transition 7 to 4 is seen."""
    detector = ExternalDetector()
    assert detector.update(facts(0, robot_mode=7, at_rest=True)) is None
    assert feed(detector, 20, 1_000, **DRAG) == []
    assert hold_and_latch(detector, 1_000, robot_mode=4, enable_status=1) == DISABLED_ELSEWHERE


def test_a_disable_that_returned_before_drag_ended_latches_nothing() -> None:
    detector = primed()
    assert feed(detector, 20, 500, **DRAG) == []
    assert feed(detector, 500, 1_500, drag_ours=True, enable_status=0, robot_mode=4) == []
    assert feed(detector, 1_500, 2_000, **DRAG) == []  # enabled again, still drag of ours
    assert feed(detector, 2_000, 5_000) == []  # drag mode ended; everything as it was


def test_a_disable_of_ours_pending_when_drag_ends_explains_the_transition() -> None:
    detector = primed()
    assert feed(detector, 20, 500, **DRAG) == []
    assert feed(detector, 500, 1_000, drag_ours=True, enable_status=0, robot_mode=4) == []
    got = hold_and_latch(
        detector, 1_000, enable_status=0, robot_mode=4, explaining_operation=OperationKind.DISABLE
    )
    assert got is None


def test_a_speed_ratio_changed_during_drag_of_ours_latches_after_it_ends() -> None:
    detector = primed()
    assert feed(detector, 20, 3_000, **DRAG, speed_scaling=80.0) == []
    assert detector.update(facts(3_000, speed_scaling=80.0)) is None
    assert detector.update(facts(3_000 + EXTERNAL_CONFIRM_MS - 1, speed_scaling=80.0)) is None
    assert detector.update(facts(3_000 + EXTERNAL_CONFIRM_MS, speed_scaling=80.0)) == (
        SPEED_RATIO_CHANGED
    )


def test_a_speed_ratio_that_returned_before_drag_ended_latches_nothing() -> None:
    detector = primed()
    assert feed(detector, 20, 1_000, **DRAG, speed_scaling=80.0) == []
    assert feed(detector, 1_000, 1_500, **DRAG) == []
    assert feed(detector, 1_500, 4_000) == []


def test_moved_during_session_after_drag_of_ours_needs_the_ordinary_rules() -> None:
    """After drag mode of ours the settle window is the core's (``in_settle_time``); outside it
    measured motion in mode 7 latches as before."""
    detector = primed()
    assert feed(detector, 20, 1_000, **DRAG, at_rest=False) == []
    assert feed(detector, 1_000, 2_000, robot_mode=7, in_settle_time=True) == []
    assert hold_and_latch(detector, 2_000, robot_mode=7, at_rest=False) == MOVED_ELSEWHERE


def test_with_drag_ours_false_the_rows_are_as_before() -> None:
    detector = primed()
    assert hold_and_latch(detector, 20, enable_status=0, robot_mode=4) == DISABLED_ELSEWHERE
    detector = primed()
    assert hold_and_latch(detector, 20, speed_scaling=80.0) == SPEED_RATIO_CHANGED
    detector = primed()
    assert hold_and_latch(detector, 20, robot_mode=7, at_rest=False) == MOVED_ELSEWHERE
