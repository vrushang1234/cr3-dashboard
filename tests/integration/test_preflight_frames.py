"""Non-zero user and tool frames: the cross-check and the kinematics probe still pass."""

import re
from pathlib import Path

from backend.sim import FakeRobot
from backend.sim.kinematics import Pose
from tests.support import run_preflight


def test_selected_frames_are_reported_and_everything_still_passes(
    fake_robot: FakeRobot, tmp_path: Path
) -> None:
    fake_robot.define_frame("tool", 1, Pose(10.0, -20.0, 95.0, 5.0, -7.0, 12.0))
    fake_robot.define_frame("user", 2, Pose(300.0, 100.0, 50.0, 0.0, 0.0, 30.0))
    fake_robot.select_frames(user_index=2, tool_index=1)
    run = run_preflight(fake_robot, tmp_path)
    assert run.code == 0
    assert run.report["verdict"] == "PASS"  # type: ignore[index]
    assert run.codes("C07") == {"state.snapshot": "INFO", "state.frames_nonzero": "INFO"}
    assert run.finding("C07", "state.frames_nonzero")["message"] == (
        "Active user frame 2, tool frame 1. Reported poses are in those frames."
    )
    assert run.codes("C08") == {"cross_check.ok": "PASS"}
    assert run.codes("C12") == {"kinematics.ok": "PASS"}
    assert run.report["decision_32"] == "usable"  # type: ignore[index]
    details = run.check("C12")["details"]
    assert (details["user_index"], details["tool_index"]) == (2, 1)
    assert run.status("C13") == "INFO"
    packet = run.check("C07")["details"]["packet"]
    assert (packet["user_index"], packet["tool_index"]) == (2, 1)
    assert packet["tool_frame"] == [10.0, -20.0, 95.0, 5.0, -7.0, 12.0]
    assert packet["user_frame"] == [300.0, 100.0, 50.0, 0.0, 0.0, 30.0]


def test_the_probe_asks_in_the_selected_frames(fake_robot: FakeRobot, tmp_path: Path) -> None:
    fake_robot.define_frame("tool", 3, Pose(1.0, 2.0, 3.0, 0.0, 0.0, 0.0))
    fake_robot.define_frame("user", 4, Pose(10.0, 20.0, 30.0, 0.0, 0.0, 10.0))
    fake_robot.select_frames(user_index=4, tool_index=3)
    run = run_preflight(fake_robot, tmp_path, "--skip-multi-connection")
    assert run.codes("C12") == {"kinematics.ok": "PASS"}
    kinematics = [
        r for r in fake_robot.received() if r.name in ("positivesolution", "inversesolution")
    ]
    assert kinematics
    for command in kinematics:
        assert re.search(r",4,3[,)]", command.text), command.text


def test_only_a_tool_frame_selected(fake_robot: FakeRobot, tmp_path: Path) -> None:
    fake_robot.define_frame("tool", 5, Pose(0.0, 0.0, 120.0, 0.0, 0.0, 0.0))
    fake_robot.select_frames(user_index=0, tool_index=5)
    run = run_preflight(fake_robot, tmp_path, "--skip-multi-connection")
    assert run.code == 0
    assert run.codes("C07")["state.frames_nonzero"] == "INFO"
    assert run.codes("C08") == {"cross_check.ok": "PASS"}
    assert run.codes("C12") == {"kinematics.ok": "PASS"}
