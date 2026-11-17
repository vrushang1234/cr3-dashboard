"""C10 and C11 under each MultiClientPolicy."""

from pathlib import Path

import pytest

from backend.sim import FakeRobot, MultiClientPolicy
from tests.support import run_preflight


@pytest.mark.parametrize(
    ("policy", "code", "status", "exit_code"),
    [
        (MultiClientPolicy.ALLOW, "multi.dashboard.both_work", "INFO", 0),
        (MultiClientPolicy.CLOSE_NEW, "multi.dashboard.second_rejected", "INFO", 0),
        (MultiClientPolicy.DROP_OLD, "multi.dashboard.first_dropped", "WARN", 0),
    ],
)
def test_dashboard_policy(
    fake_robot: FakeRobot,
    tmp_path: Path,
    policy: MultiClientPolicy,
    code: str,
    status: str,
    exit_code: int,
) -> None:
    fake_robot.faults.dashboard_multi_client = policy
    run = run_preflight(fake_robot, tmp_path)
    assert run.codes("C10") == {code: status}
    assert run.code == exit_code
    # whichever way the robot behaves, the later dashboard checks still work
    assert run.status("C09") == "PASS"
    assert run.status("C12") == "PASS"
    assert run.status("C14") == "INFO"
    assert run.report["verdict"] == ("PASS_WITH_WARNINGS" if status == "WARN" else "PASS")  # type: ignore[index]


def test_dashboard_messages(fake_robot: FakeRobot, tmp_path: Path) -> None:
    fake_robot.faults.dashboard_multi_client = MultiClientPolicy.CLOSE_NEW
    run = run_preflight(fake_robot, tmp_path / "a", "--skip-kinematics")
    assert run.finding("C10", "multi.dashboard.second_rejected")["message"] == (
        "The robot serves only one dashboard connection; a second one is turned away."
    )
    details = run.check("C10")["details"]
    assert details["first_answered_after"] is True
    fake_robot.faults.dashboard_multi_client = MultiClientPolicy.DROP_OLD
    run = run_preflight(fake_robot, tmp_path / "b", "--skip-kinematics")
    assert run.finding("C10", "multi.dashboard.first_dropped")["message"] == (
        "Opening a second dashboard connection made the robot drop the first."
    )
    details = run.check("C10")["details"]
    assert details["second_connected"] is True
    assert details["second_answered"] is True
    assert details["first_answered_after"] is False
    assert details["reconnected"] is True


@pytest.mark.parametrize(
    ("policy", "code", "status"),
    [
        (MultiClientPolicy.ALLOW, "multi.feedback.both_work", "INFO"),
        (MultiClientPolicy.CLOSE_NEW, "multi.feedback.second_rejected", "INFO"),
        (MultiClientPolicy.DROP_OLD, "multi.feedback.first_dropped", "WARN"),
    ],
)
def test_feedback_policy(
    fake_robot: FakeRobot, tmp_path: Path, policy: MultiClientPolicy, code: str, status: str
) -> None:
    fake_robot.faults.feedback_multi_client = policy
    run = run_preflight(fake_robot, tmp_path)
    assert run.codes("C11") == {code: status}
    assert run.code == 0
    assert run.status("C05") == "PASS"
    assert run.status("C12") == "PASS"
    assert run.report["verdict"] == ("PASS_WITH_WARNINGS" if status == "WARN" else "PASS")  # type: ignore[index]


def test_feedback_messages_and_details(fake_robot: FakeRobot, tmp_path: Path) -> None:
    run = run_preflight(fake_robot, tmp_path / "a", "--skip-kinematics")
    details = run.check("C11")["details"]
    assert details["second_connected"] is True
    assert details["first_packets"] >= 10
    assert details["second_packets"] >= 10
    fake_robot.faults.feedback_multi_client = MultiClientPolicy.CLOSE_NEW
    run = run_preflight(fake_robot, tmp_path / "b", "--skip-kinematics")
    assert run.finding("C11", "multi.feedback.second_rejected")["message"] == (
        "The robot serves only one status connection; a second one gets nothing."
    )
    assert run.check("C11")["details"]["first_packets"] >= 10
    fake_robot.faults.feedback_multi_client = MultiClientPolicy.DROP_OLD
    run = run_preflight(fake_robot, tmp_path / "c", "--skip-kinematics")
    assert run.finding("C11", "multi.feedback.first_dropped")["message"] == (
        "Opening a second status connection interrupted the first."
    )
    assert run.check("C11")["details"]["second_packets"] >= 10


def test_both_policies_together(fake_robot: FakeRobot, tmp_path: Path) -> None:
    fake_robot.faults.dashboard_multi_client = MultiClientPolicy.DROP_OLD
    fake_robot.faults.feedback_multi_client = MultiClientPolicy.DROP_OLD
    run = run_preflight(fake_robot, tmp_path)
    assert run.code == 0
    assert run.report["verdict"] == "PASS_WITH_WARNINGS"  # type: ignore[index]
    assert run.codes("C10") == {"multi.dashboard.first_dropped": "WARN"}
    assert run.codes("C11") == {"multi.feedback.first_dropped": "WARN"}
    assert "2 warning(s)" in run.stdout
    assert "Result: PASS_WITH_WARNINGS  (0 failed, 2 warning(s))" in run.stdout
