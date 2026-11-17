"""The command-line options of the preflight tool."""

import io
import json
import re
import sys
from pathlib import Path

import pytest

from backend.sim import FakeRobot, FakeRobotConfig
from tests.conftest import FakeRobotFactory
from tests.support import run_main, run_preflight


def test_label_appears_in_the_zip_name(fake_robot: FakeRobot, tmp_path: Path) -> None:
    run = run_preflight(fake_robot, tmp_path, "--label", "bench-1_test", "--skip-multi-connection")
    assert run.code == 0
    assert run.zip_path is not None
    assert re.fullmatch(r"preflight-\d{8}T\d{6}Z-bench-1_test\.zip", run.zip_path.name)
    assert run.report["target"]["label"] == "bench-1_test"  # type: ignore[index]


def test_out_directory_is_created_with_its_parents(fake_robot: FakeRobot, tmp_path: Path) -> None:
    target = tmp_path / "a" / "b" / "c"
    run = run_preflight(fake_robot, target, "--skip-multi-connection")
    assert run.code == 0
    assert run.zip_path is not None
    assert run.zip_path.parent == target
    assert f"Diagnostics file: {run.zip_path}" in run.stdout


def test_skip_kinematics(fake_robot: FakeRobot, tmp_path: Path) -> None:
    run = run_preflight(fake_robot, tmp_path, "--skip-kinematics", "--skip-multi-connection")
    assert run.code == 0
    assert run.status("C12") == "SKIP"
    assert run.codes("C12") == {"kinematics.skipped_by_flag": "SKIP"}
    assert run.report["decision_32"] == "unknown"  # type: ignore[index]
    assert run.report["options"]["skip_kinematics"] is True  # type: ignore[index]
    assert not [
        r for r in fake_robot.received() if r.name in ("positivesolution", "inversesolution")
    ]
    assert "decision 32): unknown" in run.stdout


def test_skip_multi_connection(fake_robot: FakeRobot, tmp_path: Path) -> None:
    run = run_preflight(fake_robot, tmp_path, "--skip-multi-connection")
    assert run.code == 0
    assert run.codes("C10") == {"multi.skipped_by_flag": "SKIP"}
    assert run.codes("C11") == {"multi.skipped_by_flag": "SKIP"}
    assert run.report["options"]["skip_multi_connection"] is True  # type: ignore[index]
    # one connection per port: nothing was opened for C10 or C11
    assert fake_robot.snapshot().connections_total["dashboard"] == 1
    assert fake_robot.snapshot().connections_total["feedback"] == 1
    assert run.status("C12") == "PASS"


def test_expect_robot_type(fake_robot_factory: FakeRobotFactory, tmp_path: Path) -> None:
    robot = fake_robot_factory(FakeRobotConfig(robot_type=5))
    run = run_preflight(
        robot, tmp_path / "a", "--expect-robot-type", "5", "--skip-multi-connection"
    )
    assert run.code == 0
    assert run.codes("C06") == {"robot_type.ok": "PASS"}
    assert run.finding("C06", "robot_type.ok")["message"] == "Robot type 5 (CR5)."
    assert run.report["options"]["expect_robot_type"] == 5  # type: ignore[index]
    run = run_preflight(robot, tmp_path / "b", "--skip-multi-connection")  # default expects 3
    assert run.code == 1
    assert run.codes("C06") == {"robot_type.unexpected": "FAIL"}
    assert run.finding("C06", "robot_type.unexpected")["message"] == (
        "The robot reports type 5 (CR5); 3 (CR3) was expected. "
        "This software is configured for a different robot."
    )


def test_capture_seconds_is_recorded_and_bounds_the_capture(
    fake_robot: FakeRobot, tmp_path: Path
) -> None:
    run = run_preflight(fake_robot, tmp_path, "--skip-multi-connection", capture_seconds=1.0)
    assert run.report["options"]["capture_seconds"] == 1.0  # type: ignore[index]
    packets = run.check("C05")["details"]["packets_valid"]
    assert 100 <= packets <= 140


@pytest.mark.parametrize(
    "bad",
    [
        ["--capture-seconds", "0.4"],
        ["--capture-seconds", "30.5"],
        ["--capture-seconds", "abc"],
        ["--label", "has space"],
        ["--label", "slash/name"],
        ["--label", "x" * 33],
        ["--dashboard-port", "notaport"],
        ["--feedback-port", "x"],
        ["--expect-robot-type", "x"],
        ["--bogus-option"],
    ],
)
def test_invalid_options_exit_2_before_any_connection(
    fake_robot: FakeRobot, tmp_path: Path, bad: list[str]
) -> None:
    argv = [
        "--host",
        fake_robot.host,
        "--dashboard-port",
        str(fake_robot.dashboard_port),
        "--feedback-port",
        str(fake_robot.feedback_port),
        "--no-notes",
        "--out",
        str(tmp_path),
        *bad,
    ]
    code, out, err = run_main(argv)
    assert code == 2
    assert "Traceback" not in out + err
    assert fake_robot.snapshot().connections_total == {"dashboard": 0, "motion": 0, "feedback": 0}
    assert list(tmp_path.iterdir()) == []


def test_boundary_values_are_accepted(fake_robot: FakeRobot, tmp_path: Path) -> None:
    run = run_preflight(
        fake_robot, tmp_path, "--label", "x" * 32, "--skip-multi-connection", "--skip-kinematics"
    )
    assert run.code == 0
    assert run.zip_path is not None
    assert run.zip_path.name.endswith("-" + "x" * 32 + ".zip")


class FakeTerminal(io.StringIO):
    """Standard input that claims to be a terminal."""

    def isatty(self) -> bool:
        return True


PROMPTS = [
    "Controller version shown in DobotStudio Pro: ",
    "Joint limits J1 to J6 from DobotStudio Pro (for example: J1 -360..360, J2 -135..135, ...): ",
    "Jog speed settings in DobotStudio Pro: ",
    "Playback speed settings in DobotStudio Pro: ",
    "Anything else worth recording: ",
]


def test_operator_notes_are_asked_and_recorded(
    fake_robot: FakeRobot, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    answers = ["  3.5.8  ", "J1 -360..360, J2 -135..135", "", "50 percent\t", "all fine"]
    stdin = FakeTerminal("\n".join(answers) + "\n")
    monkeypatch.setattr(sys, "stdin", stdin)
    run = run_preflight(fake_robot, tmp_path, "--skip-multi-connection", no_notes=False)
    assert run.code == 0
    assert run.report["options"]["notes"] is True  # type: ignore[index]
    assert run.report["notes"] == {  # type: ignore[index]
        "controller_version": "3.5.8",
        "joint_limits": "J1 -360..360, J2 -135..135",
        "jog_settings": "",
        "playback_settings": "50 percent",
        "other": "all fine",
    }
    assert run.codes("C15") == {"notes.recorded": "INFO"}
    assert "A few values only you can read. Press Enter to skip any of them." in run.stdout
    positions = [run.stdout.index(prompt) for prompt in PROMPTS]
    assert positions == sorted(positions)
    assert run.stdout.index("A few values") < positions[0]
    assert stdin.read() == ""  # exactly five lines were read


def test_notes_are_skipped_when_stdin_is_not_a_terminal(
    fake_robot: FakeRobot, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(sys, "stdin", io.StringIO("ignored\n" * 5))
    run = run_preflight(fake_robot, tmp_path, "--skip-multi-connection", no_notes=False)
    assert run.code == 0
    assert run.codes("C15") == {"notes.skipped": "INFO"}
    assert run.report["notes"] is None  # type: ignore[index]
    assert "A few values only you can read" not in run.stdout


def test_no_notes_flag_wins_over_a_terminal(
    fake_robot: FakeRobot, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(sys, "stdin", FakeTerminal("x\n" * 5))
    run = run_preflight(fake_robot, tmp_path, "--skip-multi-connection", no_notes=True)
    assert run.codes("C15") == {"notes.skipped": "INFO"}
    assert "A few values only you can read" not in run.stdout


def test_a_blank_notes_run_records_empty_strings(
    fake_robot: FakeRobot, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(sys, "stdin", FakeTerminal("\n" * 5))
    run = run_preflight(fake_robot, tmp_path, "--skip-multi-connection", no_notes=False)
    assert run.report["notes"] == {  # type: ignore[index]
        "controller_version": "",
        "joint_limits": "",
        "jog_settings": "",
        "playback_settings": "",
        "other": "",
    }
    assert json.dumps(run.report["notes"])  # serialisable
