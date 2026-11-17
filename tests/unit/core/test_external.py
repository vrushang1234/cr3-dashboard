"""T4.3 criterion 4: external-control detection (core.md 6.2), driven with constructed facts."""

from __future__ import annotations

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
