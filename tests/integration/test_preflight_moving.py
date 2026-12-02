"""A robot that is moving: loose tolerances, and the kinematics probe is skipped."""

from pathlib import Path

import pytest

from backend.sim import FakeRobot
from tests.support import run_preflight


@pytest.mark.parametrize("enabled", [False, True])
def test_moving_robot(fake_robot: FakeRobot, tmp_path: Path, enabled: bool) -> None:
    fake_robot.set_power(powered=True, enabled=enabled)
    fake_robot.set_joint_speeds((0.0, 0.0, 0.0, 0.0, 0.0, 2.0))
    run = run_preflight(fake_robot, tmp_path)
    assert run.code == 0
    assert run.codes("C07")["state.moving"] == "WARN"
    assert run.finding("C07", "state.moving")["message"] == (
        "The robot is moving. Comparisons use loose tolerances and the kinematics probe is "
        "skipped. Run this again with the robot at rest."
    )
    assert run.check("C07")["details"]["moving"] is True
    assert run.codes("C08") == {"cross_check.moving": "WARN"}
    assert run.finding("C08", "cross_check.moving")["message"] == (
        "The robot was moving, so the comparison is only approximate. "
        "Run this again with the robot at rest."
    )
    assert run.check("C08")["details"]["moving"] is True
    assert run.codes("C12") == {"kinematics.skipped_moving": "SKIP"}
    assert run.report["decision_32"] == "unknown"  # type: ignore[index]
    assert run.report["verdict"] == "PASS_WITH_WARNINGS"  # type: ignore[index]
    assert not [
        r for r in fake_robot.received() if r.name in ("positivesolution", "inversesolution")
    ]
    # the mode is 7 only when the robot is enabled; either way it is "moving" by joint speed
    assert run.status("C09") == "PASS"
    assert run.status("C05") == "PASS"


def test_slow_drift_below_the_threshold_is_not_moving(
    fake_robot: FakeRobot, tmp_path: Path
) -> None:
    fake_robot.set_joint_speeds((0.0, 0.0, 0.0, 0.0, 0.0, 0.04))  # below 0.5 deg/s
    run = run_preflight(fake_robot, tmp_path, "--skip-multi-connection")
    assert "state.moving" not in run.codes("C07")
    assert run.codes("C08") == {"cross_check.ok": "PASS"}


@pytest.mark.parametrize("speed_deg_s", [0.0544, 0.1088])
def test_the_speed_noise_of_a_still_cr3_is_not_moving(
    fake_robot: FakeRobot, tmp_path: Path, speed_deg_s: float
) -> None:
    """BOARD.md ruling 208: the robot reports a still joint's speed as one or two steps of
    0.0544 deg/s (first robot day). The probe must run."""
    fake_robot.set_joint_speeds((speed_deg_s, 0.0, -speed_deg_s, 0.0, 0.0, speed_deg_s))
    run = run_preflight(fake_robot, tmp_path, "--skip-multi-connection")
    assert "state.moving" not in run.codes("C07")
    assert run.check("C07")["details"]["moving"] is False
    assert "kinematics.skipped_moving" not in run.codes("C12")


def test_a_joint_faster_than_the_rest_speed_is_moving(
    fake_robot: FakeRobot, tmp_path: Path
) -> None:
    fake_robot.set_joint_speeds((0.0, 0.0, 0.0, 0.0, 0.0, 0.6))  # above 0.5 deg/s
    run = run_preflight(fake_robot, tmp_path, "--skip-multi-connection")
    assert run.codes("C07")["state.moving"] == "WARN"
    assert run.codes("C12") == {"kinematics.skipped_moving": "SKIP"}


def test_a_running_robot_mode_is_moving(fake_robot: FakeRobot, tmp_path: Path) -> None:
    fake_robot.set_power(powered=True, enabled=True)
    fake_robot.set_joint_speeds((0.0, 0.0, 0.0, 0.0, 0.0, 10.0))
    run = run_preflight(fake_robot, tmp_path, "--skip-multi-connection")
    assert run.check("C03")["details"]["robot_mode"] == 7
    assert run.codes("C07")["state.moving"] == "WARN"
    assert run.check("C07")["details"]["packet"]["running_status"] == 1
    assert run.codes("C12") == {"kinematics.skipped_moving": "SKIP"}
