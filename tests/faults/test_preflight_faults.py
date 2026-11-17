"""The fault table of docs/tasks/M1-phase0.md section 5.4: the whole preflight under each fault.

Each test asserts the finding code, the check status, the exit code, an ASCII message, that no
traceback was printed and that the diagnostics zip was written (except where the zip cannot be).
Where `docs/architecture/preflight.md` "Orchestrator's rulings" differ from the task file, the
ruling is followed: the kinematics findings other than `alarm_raised` are warnings.
"""

import re
import sys
import threading
from collections import namedtuple
from pathlib import Path

import pytest

from backend.sim import (
    EchoStyle,
    FakeRobot,
    FakeRobotConfig,
    IkFailureMode,
    TcpModeFault,
)
from backend.sim.kinematics import EulerConvention
from tests.conftest import FakeRobotFactory
from tests.support import PreflightRun, run_preflight, wait_until

UNAVAILABLE = "Straight-line motion will be unavailable."
KINEMATICS = ("positivesolution", "inversesolution")
DEPENDENT_ON_DASHBOARD = ("C03", "C08", "C09", "C10", "C12", "C14")


def clean(run: PreflightRun, *, zip_written: bool = True) -> None:
    """The checks every run must pass, whatever went wrong."""
    assert "Traceback" not in run.stdout + run.stderr
    assert run.stdout.isascii()
    assert run.stderr.isascii()
    assert run.stdout.strip()
    if zip_written:
        assert run.zip_path is not None
        assert run.zip_path.is_file()
        assert run.report is not None
        for check in run.report["checks"]:
            for finding in check["findings"]:
                assert finding["message"].strip(), (check["id"], finding["code"])
                assert finding["message"].isascii() or check["id"] == "C09"
        assert len(run.report["checks"]) == 15
        assert run.report["exit_code"] == run.code


def expect(run: PreflightRun, check_id: str, status: str, *codes: str) -> None:
    assert run.status(check_id) == status, (check_id, run.codes(check_id))
    for code in codes:
        assert code in run.codes(check_id), (check_id, code, run.codes(check_id))


def kinematics_commands(robot: FakeRobot) -> list[str]:
    return [r.name for r in robot.received() if r.name in KINEMATICS]


# -- connection and TCP mode -------------------------------------------------------------------


def test_dashboard_port_closed(fake_robot: FakeRobot, tmp_path: Path) -> None:
    fake_robot.set_listening("dashboard", False)
    run = run_preflight(fake_robot, tmp_path)
    clean(run)
    assert run.code == 1
    accepted = (
        ("dashboard.refused", "dashboard.timeout")
        if sys.platform == "win32"
        else ("dashboard.refused",)
    )
    assert set(run.codes("C02")) <= set(accepted)
    expect(run, "C02", "FAIL")
    if "dashboard.refused" in run.codes("C02"):
        assert run.finding("C02", "dashboard.refused")["message"] == (
            f"The robot at {fake_robot.host} refused a connection on port "
            f"{fake_robot.dashboard_port}. Check that the robot is powered on and has finished "
            "starting."
        )
    for check_id in DEPENDENT_ON_DASHBOARD:
        expect(run, check_id, "SKIP", "skipped.dependency")
    # the feedback checks still run
    expect(run, "C04", "PASS")
    expect(run, "C05", "PASS")
    expect(run, "C06", "PASS")
    expect(run, "C07", "INFO")
    assert run.report["verdict"] == "FAIL"  # type: ignore[index]
    assert fake_robot.received() == ()


def test_close_on_connect_is_tcp_mode_closed(fake_robot: FakeRobot, tmp_path: Path) -> None:
    fake_robot.faults.tcp_mode = TcpModeFault.CLOSE_ON_CONNECT
    run = run_preflight(fake_robot, tmp_path)
    clean(run)
    assert run.code == 1
    expect(run, "C03", "FAIL", "tcp_mode.closed")
    assert run.finding("C03", "tcp_mode.closed")["message"] == (
        "The robot accepted the connection and closed it without answering. It is not in "
        "TCP/IP mode, or another program has control. In DobotStudio Pro switch the robot to "
        "TCP/IP secondary development mode, close DobotStudio Pro, and run this again."
    )
    for check_id in ("C08", "C09", "C10", "C12", "C14"):
        expect(run, check_id, "SKIP", "skipped.dependency")
    expect(run, "C05", "PASS")


@pytest.mark.parametrize("fault", [TcpModeFault.ERROR_REPLY, TcpModeFault.ERROR_REPLY_BARE])
def test_error_reply_is_refused_by_controller(
    fake_robot: FakeRobot, tmp_path: Path, fault: TcpModeFault
) -> None:
    fake_robot.faults.tcp_mode = fault
    run = run_preflight(fake_robot, tmp_path)
    clean(run)
    assert run.code == 1
    expect(run, "C03", "FAIL", "tcp_mode.refused_by_controller")
    assert run.finding("C03", "tcp_mode.refused_by_controller")["message"] == (
        "The robot answered that it is not in TCP mode or is still starting. In DobotStudio Pro "
        "switch the robot to TCP/IP secondary development mode, close DobotStudio Pro, and run "
        "this again."
    )
    for check_id in ("C08", "C09", "C10", "C12", "C14"):
        expect(run, check_id, "SKIP")
    expect(run, "C05", "PASS")


def test_silent_robot_mode_is_no_reply(fake_robot: FakeRobot, tmp_path: Path) -> None:
    fake_robot.faults.silent_commands = frozenset({"robotmode"})
    run = run_preflight(fake_robot, tmp_path)
    clean(run)
    assert run.code == 1
    expect(run, "C03", "FAIL", "tcp_mode.no_reply")
    assert run.finding("C03", "tcp_mode.no_reply")["message"] == (
        "The robot did not answer within 2 seconds."
    )


def test_garbage_reply_is_bad_reply(fake_robot: FakeRobot, tmp_path: Path) -> None:
    fake_robot.faults.raw_reply_by_command = {"robotmode": b"hello;"}
    run = run_preflight(fake_robot, tmp_path)
    clean(run)
    assert run.code == 1
    expect(run, "C03", "FAIL", "tcp_mode.bad_reply")
    assert run.finding("C03", "tcp_mode.bad_reply")["message"].startswith(
        "The robot's answer could not be understood: "
    )


def test_unknown_mode_value(fake_robot: FakeRobot, tmp_path: Path) -> None:
    fake_robot.faults.raw_reply_by_command = {"robotmode": b"0,{42},RobotMode();"}
    run = run_preflight(fake_robot, tmp_path)
    clean(run)
    assert run.code == 1
    expect(run, "C03", "FAIL", "tcp_mode.unexpected_value")
    assert run.finding("C03", "tcp_mode.unexpected_value")["message"] == (
        "The robot reported mode 42, which is not a known mode."
    )


# -- feedback ------------------------------------------------------------------------------------


def test_feedback_port_closed(fake_robot: FakeRobot, tmp_path: Path) -> None:
    fake_robot.set_listening("feedback", False)
    run = run_preflight(fake_robot, tmp_path)
    clean(run)
    assert run.code == 1
    expect(run, "C04", "FAIL", "feedback.refused")
    assert run.finding("C04", "feedback.refused")["message"] == (
        f"The robot at {fake_robot.host} refused a connection on port {fake_robot.feedback_port}. "
        "Check that the robot is powered on and has finished starting."
    )
    for check_id in ("C05", "C06", "C07", "C08", "C11", "C12", "C13"):
        expect(run, check_id, "SKIP")
    # the dashboard checks that do not need feedback still run
    expect(run, "C03", "PASS")
    expect(run, "C09", "PASS")
    expect(run, "C10", "INFO")
    expect(run, "C14", "INFO")


def test_feedback_silent(fake_robot: FakeRobot, tmp_path: Path) -> None:
    fake_robot.faults.feedback_silent = True
    run = run_preflight(fake_robot, tmp_path)
    clean(run)
    assert run.code == 1
    assert run.codes("C05") == {"feedback.silent": "FAIL"}
    assert run.finding("C05", "feedback.silent")["message"] == (
        f"Port {fake_robot.feedback_port} accepted the connection but sent nothing. Close "
        "DobotStudio Pro and any other program connected to the robot, then run this again."
    )
    for check_id in ("C06", "C07", "C08", "C11", "C12", "C13"):
        expect(run, check_id, "SKIP")
    expect(run, "C03", "PASS")
    expect(run, "C09", "PASS")


def test_feedback_stalls_after_twenty_packets(fake_robot: FakeRobot, tmp_path: Path) -> None:
    fake_robot.faults.feedback_stop_after_packets = 20
    run = run_preflight(fake_robot, tmp_path, capture_seconds=1.0)
    clean(run)
    assert run.code == 1
    expect(run, "C05", "FAIL", "feedback.stalled")
    assert run.finding("C05", "feedback.stalled")["message"] == (
        "Status packets stopped after 20 packets."
    )
    assert run.check("C05")["details"]["packets_valid"] == 20


def test_feedback_connection_dropped_during_the_capture(
    fake_robot: FakeRobot, tmp_path: Path
) -> None:
    def drop_once_streaming() -> None:
        wait_until(
            lambda: (
                fake_robot.snapshot().connections_open["feedback"] == 1
                and fake_robot.snapshot().packets_sent_total >= 8
            ),
            timeout_s=10.0,
            what="a streaming feedback connection",
        )
        fake_robot.drop_connections("feedback")

    dropper = threading.Thread(target=drop_once_streaming, name="test-feedback-dropper")
    dropper.start()
    run = run_preflight(fake_robot, tmp_path, capture_seconds=2.0)
    dropper.join(10.0)
    clean(run)
    assert run.code == 1
    expect(run, "C05", "FAIL", "feedback.closed")
    assert run.finding("C05", "feedback.closed")["message"].startswith(
        "The robot closed the status connection after "
    )
    assert run.finding("C05", "feedback.closed")["message"].endswith(
        "Close DobotStudio Pro and any other program connected to the robot, then run this again."
    )


def test_junk_prefix_is_a_warning(fake_robot: FakeRobot, tmp_path: Path) -> None:
    fake_robot.faults.feedback_junk_prefix_bytes = 100
    run = run_preflight(fake_robot, tmp_path)
    clean(run)
    assert run.code == 0
    expect(run, "C05", "WARN", "feedback.misaligned_start")
    assert run.finding("C05", "feedback.misaligned_start")["message"] == (
        "The status stream started in the middle of a packet (100 bytes skipped)."
    )
    assert run.check("C05")["details"]["bytes_discarded_before_first_packet"] == 100
    assert run.report["verdict"] == "PASS_WITH_WARNINGS"  # type: ignore[index]


def test_corrupt_every_second_packet_fails(fake_robot: FakeRobot, tmp_path: Path) -> None:
    fake_robot.faults.feedback_corrupt_every = 2
    run = run_preflight(fake_robot, tmp_path)
    clean(run)
    assert run.code == 1
    expect(run, "C05", "FAIL", "feedback.corrupt")
    assert re.fullmatch(
        r"\d+ bytes of the status stream were not valid packets\.",
        run.finding("C05", "feedback.corrupt")["message"],
    )
    details = run.check("C05")["details"]
    assert details["bytes_discarded_later"] > 0.01 * details["bytes_received"]


def test_a_single_corrupt_packet_in_three_seconds_is_a_warning(
    fake_robot: FakeRobot, tmp_path: Path
) -> None:
    fake_robot.faults.feedback_corrupt_every = 200
    run = run_preflight(fake_robot, tmp_path, "--skip-multi-connection", capture_seconds=3.0)
    clean(run)
    assert run.code == 0
    expect(run, "C05", "WARN", "feedback.resynced")
    assert re.fullmatch(
        r"The status stream lost alignment \d+ time\(s\) and recovered\.",
        run.finding("C05", "feedback.resynced")["message"],
    )
    details = run.check("C05")["details"]
    assert 0 < details["bytes_discarded_later"] <= 0.01 * details["bytes_received"]
    assert details["resync_events"] >= 1


def test_every_packet_has_a_bad_size(fake_robot: FakeRobot, tmp_path: Path) -> None:
    fake_robot.faults.feedback_bad_size_every = 1
    run = run_preflight(fake_robot, tmp_path)
    clean(run)
    assert run.code == 1
    assert run.codes("C05") == {"feedback.no_valid_packet": "FAIL"}
    assert re.fullmatch(
        r"Received \d+ bytes but no valid status packet\. "
        r"The packet format is not the one this software expects\.",
        run.finding("C05", "feedback.no_valid_packet")["message"],
    )
    for check_id in ("C06", "C07", "C08", "C11", "C12", "C13"):
        expect(run, check_id, "SKIP")


# -- state ---------------------------------------------------------------------------------------


def test_wrong_robot_type(fake_robot_factory: FakeRobotFactory, tmp_path: Path) -> None:
    robot = fake_robot_factory(FakeRobotConfig(robot_type=5))
    run = run_preflight(robot, tmp_path)
    clean(run)
    assert run.code == 1
    expect(run, "C06", "FAIL", "robot_type.unexpected")
    expect(run, "C03", "PASS")
    expect(run, "C08", "PASS")


def test_quaternion_not_reported(fake_robot_factory: FakeRobotFactory, tmp_path: Path) -> None:
    robot = fake_robot_factory(FakeRobotConfig(quaternion_populated=False))
    run = run_preflight(robot, tmp_path)
    clean(run)
    assert run.code == 0
    expect(run, "C07", "INFO", "state.quaternion_missing")
    assert run.finding("C07", "state.quaternion_missing")["message"] == (
        "This controller does not report the orientation quaternion."
    )
    expect(run, "C13", "INFO", "orientation.quaternion_missing")
    assert run.report["verdict"] == "PASS"  # type: ignore[index]


def test_alarms_present(fake_robot: FakeRobot, tmp_path: Path) -> None:
    fake_robot.set_alarms(controller=[17, -2], servo={3: [10]})
    run = run_preflight(fake_robot, tmp_path)
    clean(run)
    assert run.code == 0
    expect(run, "C07", "WARN", "state.alarm")
    assert run.finding("C07", "state.alarm")["message"] == "The robot has an alarm. See check C09."
    expect(run, "C09", "WARN", "alarms.present")
    present = run.finding("C09", "alarms.present")
    assert present["message"] == "The robot has 3 alarm(s):"
    assert len(present["lines"]) == 3
    assert present["lines"][0].startswith(
        "controller 17: Inverse kinematics error with no solution"
    )
    assert "Reselect the movement points" in present["lines"][0]  # the vendor's solution
    assert present["lines"][1].startswith("controller -2: Collision detected")
    assert present["lines"][2].startswith("joint 3 servo 10: ")
    assert run.check("C09")["details"] == {
        "controller": [17, -2],
        "servo": [[], [], [10], [], [], []],
        "error_status": 1,
    }
    expect(run, "C12", "SKIP", "kinematics.skipped_alarm")
    assert run.report["verdict"] == "PASS_WITH_WARNINGS"  # type: ignore[index]
    assert run.report["decision_32"] == "unknown"  # type: ignore[index]
    assert kinematics_commands(fake_robot) == []
    assert "clearerror" not in [r.name for r in fake_robot.received()]
    # the console shows the alarm lines indented by six spaces
    assert any(line.startswith("      controller 17: ") for line in run.stdout.splitlines())


# -- cross-check ---------------------------------------------------------------------------------


def test_joint_angles_off_by_one_degree(fake_robot: FakeRobot, tmp_path: Path) -> None:
    fake_robot.faults.raw_reply_by_command = {
        "getangle": b"0,{107.075073,2.879166,68.326088,16.651398,-96.545937,78.707039},GetAngle();"
    }
    run = run_preflight(fake_robot, tmp_path)
    clean(run)
    assert run.code == 1
    expect(run, "C08", "FAIL", "cross_check.joints_differ")
    assert re.fullmatch(
        r"Decoded joint angles differ from the robot's own answer by [0-9.]+ deg\. "
        r"The packet layout is not the one this software expects\. "
        r"Do not go on to the next phase\.",
        run.finding("C08", "cross_check.joints_differ")["message"],
    )
    assert run.check("C08")["details"]["joint_error_deg"] == pytest.approx(1.0, abs=1e-3)
    expect(run, "C12", "SKIP", "skipped.dependency")


def test_pose_query_unanswered_then_the_tool_carries_on(
    fake_robot: FakeRobot, tmp_path: Path
) -> None:
    fake_robot.faults.silent_commands = frozenset({"getpose"})
    run = run_preflight(fake_robot, tmp_path)
    clean(run)
    assert run.code == 1
    expect(run, "C08", "FAIL", "cross_check.query_failed")
    assert run.finding("C08", "cross_check.query_failed")["message"].startswith(
        "The robot did not answer GetPose(): "
    )
    # later dashboard checks run on a new connection
    expect(run, "C09", "PASS", "alarms.none")
    expect(run, "C14", "INFO", "terminal485.ok")
    assert fake_robot.snapshot().connections_total["dashboard"] >= 2
    expect(run, "C12", "SKIP", "skipped.dependency")


# -- kinematics ----------------------------------------------------------------------------------


def test_forward_kinematics_offset(fake_robot: FakeRobot, tmp_path: Path) -> None:
    fake_robot.faults.fk_offset_mm = (1.0, 0.0, 0.0)
    run = run_preflight(fake_robot, tmp_path, "--skip-multi-connection")
    clean(run)
    assert run.code == 0  # a warning, by the orchestrator's ruling
    assert run.status("C12") == "WARN"
    assert run.codes("C12")["kinematics.fk_mismatch"] == "WARN"
    assert "kinematics.ok" not in run.codes("C12")
    message = run.finding("C12", "kinematics.fk_mismatch")["message"]
    assert message.startswith(
        "PositiveSolution for the current joint angles differs from the reported pose by "
    )
    assert message.endswith(UNAVAILABLE)
    assert run.report["decision_32"] == "not_usable"  # type: ignore[index]
    assert run.report["verdict"] == "PASS_WITH_WARNINGS"  # type: ignore[index]
    assert run.check("C12")["details"]["fk_position_error_mm"] == pytest.approx(1.0, abs=1e-3)


def test_inverse_kinematics_offset(fake_robot: FakeRobot, tmp_path: Path) -> None:
    fake_robot.faults.ik_joint_offset_deg = 0.5
    run = run_preflight(fake_robot, tmp_path, "--skip-multi-connection")
    clean(run)
    assert run.code == 0
    assert run.codes("C12")["kinematics.ik_mismatch"] == "WARN"
    assert run.finding("C12", "kinematics.ik_mismatch")["message"].endswith(UNAVAILABLE)
    assert run.report["decision_32"] == "not_usable"  # type: ignore[index]
    assert run.check("C12")["details"]["ik_joint_error_deg"] == pytest.approx(0.5, abs=1e-3)


def test_inverse_kinematics_fails_on_the_fifth_call(fake_robot: FakeRobot, tmp_path: Path) -> None:
    fake_robot.faults.ik_fail_after_calls = 5
    fake_robot.faults.ik_failure = IkFailureMode.ERROR_ONLY
    run = run_preflight(fake_robot, tmp_path, "--skip-multi-connection")
    clean(run)
    assert run.code == 0
    expect(run, "C12", "WARN", "kinematics.command_error")
    assert "kinematics.alarm_raised" not in run.codes("C12")
    assert "kinematics.ok" not in run.codes("C12")
    message = run.finding("C12", "kinematics.command_error")["message"]
    assert message.startswith("The probe stopped at its first error: InverseSolution")
    assert message.endswith(UNAVAILABLE)
    assert run.report["decision_32"] == "not_usable"  # type: ignore[index]
    commands = kinematics_commands(fake_robot)
    assert commands.count("inversesolution") == 5
    assert commands[-1] == "inversesolution"  # nothing kinematic after the failing command
    received = [r.name for r in fake_robot.received()]
    last_kinematic = max(i for i, name in enumerate(received) if name in KINEMATICS)
    assert received[last_kinematic + 1 : last_kinematic + 3] == ["robotmode", "geterrorid"]
    details = run.check("C12")["details"]
    assert details["stopped_early"] is True
    assert details["commands_sent"] == len(commands)
    assert fake_robot.snapshot().controller_alarms == ()


def test_inverse_kinematics_failure_that_raises_an_alarm(
    fake_robot: FakeRobot, tmp_path: Path
) -> None:
    fake_robot.faults.ik_fail_after_calls = 5
    fake_robot.faults.ik_failure = IkFailureMode.ERROR_AND_ALARM
    run = run_preflight(fake_robot, tmp_path, "--skip-multi-connection")
    clean(run)
    assert run.code == 1
    assert run.status("C12") == "FAIL"
    assert run.codes("C12")["kinematics.command_error"] == "WARN"
    assert run.codes("C12")["kinematics.alarm_raised"] == "FAIL"
    message = run.finding("C12", "kinematics.alarm_raised")["message"]
    assert message.startswith("The robot raised an alarm during the probe: ")
    assert message.endswith("It has not been cleared, because this tool never changes the robot.")
    assert run.report["decision_32"] == "not_usable"  # type: ignore[index]
    commands = kinematics_commands(fake_robot)
    assert commands.count("inversesolution") == 5
    assert commands[-1] == "inversesolution"
    assert "clearerror" not in [r.name for r in fake_robot.received()]
    details = run.check("C12")["details"]
    assert details["mode_before"] == 4
    assert details["mode_after"] == 9
    assert "17" in str(details["alarms_after"])
    assert "17" not in str(details["alarms_before"])
    assert fake_robot.snapshot().controller_alarms == (17,)  # left exactly as the probe found it
    expect(run, "C13", "INFO")
    expect(run, "C14", "INFO")


def test_slow_kinematics(fake_robot: FakeRobot, tmp_path: Path) -> None:
    fake_robot.faults.kinematics_delay_s = 0.03
    run = run_preflight(fake_robot, tmp_path, "--skip-multi-connection")
    clean(run)
    assert run.code == 0
    expect(run, "C12", "WARN", "kinematics.too_slow")
    message = run.finding("C12", "kinematics.too_slow")["message"]
    assert re.match(
        r"The kinematics commands are too slow for planning: median [0-9.]+ ms forward and "
        r"[0-9.]+ ms inverse \(10 ms allowed\)\.",
        message,
    )
    assert message.endswith(UNAVAILABLE)
    assert run.report["decision_32"] == "not_usable"  # type: ignore[index]
    details = run.check("C12")["details"]
    assert details["fk_ms"]["median"] >= 30.0
    assert details["ik_ms"]["median"] >= 30.0


# -- tolerated differences -----------------------------------------------------------------------


def test_terminal485_unsupported(fake_robot: FakeRobot, tmp_path: Path) -> None:
    fake_robot.faults.error_id_by_command = {"getterminal485": -10000}
    run = run_preflight(fake_robot, tmp_path, "--skip-multi-connection")
    clean(run)
    assert run.code == 0
    expect(run, "C14", "INFO", "terminal485.unsupported")
    assert run.finding("C14", "terminal485.unsupported")["message"] == (
        "This controller does not support GetTerminal485 (it needs version 3.5.7)."
    )


def test_normalised_echo_crlf_and_spaced_error_lists_together(
    fake_robot: FakeRobot, tmp_path: Path
) -> None:
    fake_robot.faults.echo_style = EchoStyle.NORMALISED
    fake_robot.faults.reply_suffix = b"\r\n"
    fake_robot.faults.error_id_list_spaces = True
    run = run_preflight(fake_robot, tmp_path)
    clean(run)
    assert run.code == 0
    assert run.report["verdict"] == "PASS"  # type: ignore[index]
    assert run.report["decision_32"] == "usable"  # type: ignore[index]
    assert {c["id"]: c["status"] for c in run.report["checks"]} == {  # type: ignore[index]
        "C01": "INFO",
        "C02": "PASS",
        "C03": "PASS",
        "C04": "PASS",
        "C05": "PASS",
        "C06": "PASS",
        "C07": "INFO",
        "C08": "PASS",
        "C09": "PASS",
        "C10": "INFO",
        "C11": "INFO",
        "C12": "PASS",
        "C13": "INFO",
        "C14": "INFO",
        "C15": "INFO",
    }


def test_zyx_orientation_convention(fake_robot_factory: FakeRobotFactory, tmp_path: Path) -> None:
    robot = fake_robot_factory(FakeRobotConfig(euler_convention=EulerConvention.ZYX_FIXED))
    run = run_preflight(robot, tmp_path)
    clean(run)
    assert run.code == 0
    assert run.status("C13") == "INFO"
    assert set(run.codes("C13")) <= {"orientation.zyx_fixed", "orientation.ambiguous"}
    assert run.report["verdict"] == "PASS"  # type: ignore[index]
    for check_id in ("C05", "C08", "C12"):
        expect(run, check_id, "PASS")
    assert run.report["decision_32"] == "usable"  # type: ignore[index]


# -- the tool's own failures ---------------------------------------------------------------------


def test_output_directory_that_cannot_be_created(fake_robot: FakeRobot, tmp_path: Path) -> None:
    blocker = tmp_path / "a-file"
    blocker.write_text("not a directory", encoding="utf-8")
    run = run_preflight(fake_robot, blocker / "sub", "--skip-multi-connection")
    clean(run, zip_written=False)
    assert run.code == 4
    assert run.zip_path is None
    # the report is still printed
    assert "Result: PASS" in run.stdout
    assert "[PASS] C03 TCP mode:" in run.stdout
    assert blocker.read_text(encoding="utf-8") == "not a directory"


def test_wrong_python_version_exits_3_before_any_connection(
    fake_robot: FakeRobot, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    old_style = namedtuple("old_style", "major minor micro releaselevel serial")
    monkeypatch.setattr(sys, "version_info", old_style(3, 13, 5, "final", 0))
    run = run_preflight(fake_robot, tmp_path)
    monkeypatch.undo()
    assert run.code == 3
    assert run.stdout.startswith("This tool needs Python 3.14. Found ")
    assert run.stdout.isascii()
    assert "Traceback" not in run.stdout + run.stderr
    assert run.zip_path is None
    assert fake_robot.snapshot().connections_total == {"dashboard": 0, "motion": 0, "feedback": 0}
    assert fake_robot.received() == ()
