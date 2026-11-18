"""Board task F3: the rulings after the Milestone 1 review and the finding codes without a test."""

from __future__ import annotations

import json
import math
import re
import socket
import threading
import time
import zipfile
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Any

import numpy as np
import pytest

from backend.robot.alarms import AlarmTable
from backend.robot.errors import AlarmTableError
from backend.robot.transport import Exchange, TextChannel
from backend.sim import FakeRobot, FakeRobotConfig, MultiClientPolicy
from tests.conftest import FakeRobotFactory
from tests.support import PreflightRun, run_main, run_preflight, wait_until

UNAVAILABLE = "Straight-line motion will be unavailable."
ALLOWED = {
    "robotmode",
    "getangle",
    "getpose",
    "geterrorid",
    "getterminal485",
    "positivesolution",
    "inversesolution",
}
FAST = ("--skip-multi-connection",)
Q_DEFAULT = (106.075073, 2.879166, 68.326088, 16.651398, -96.545937, 78.707039)


def only_allowed(fake: FakeRobot) -> None:
    names = {r.name for r in fake.received()}
    assert names <= ALLOWED, names - ALLOWED
    assert fake.snapshot().connections_total["motion"] == 0
    assert fake.snapshot().unmodelled_commands == ()


def no_traceback(run: PreflightRun) -> None:
    assert "Traceback" not in run.stdout + run.stderr
    assert run.stdout.isascii()


def sockets_closed(fake: FakeRobot) -> None:
    wait_until(
        lambda: sum(fake.snapshot().connections_open.values()) == 0, 5.0, "every socket closed"
    )


@contextmanager
def when_command_seen(fake: FakeRobot, name: str, action: Callable[[], None]) -> Iterator[None]:
    """Run `action` once, as soon as the fake robot has received a command called `name`."""
    stop = threading.Event()

    def watch() -> None:
        while not stop.is_set():
            if any(r.name == name for r in fake.received()):
                action()
                return
            stop.wait(0.001)

    thread = threading.Thread(target=watch, daemon=True)
    thread.start()
    try:
        yield
    finally:
        stop.set()
        thread.join(timeout=5)


# -- ruling: C12 near a joint limit ---------------------------------------------------------------

LIMITS = {1: 170.0, 2: 125.0, 3: 145.0, 4: 170.0, 5: 170.0, 6: 170.0}


def joints_with(joint: int, value: float) -> tuple[float, ...]:
    q = list(Q_DEFAULT)
    q[joint - 1] = value
    return tuple(q)


@pytest.mark.parametrize("joint", [1, 2, 3, 4, 5, 6])
def test_within_five_degrees_of_a_conservative_limit_skips_the_probe(
    fake_robot: FakeRobot, tmp_path: Path, joint: int
) -> None:
    limit = LIMITS[joint]
    fake_robot.set_joints(joints_with(joint, -(limit - 4.0)))  # |q| + 5 is above the limit
    run = run_preflight(fake_robot, tmp_path, *FAST)
    no_traceback(run)
    assert run.status("C12") == "INFO"
    assert run.codes("C12") == {"kinematics.skipped_near_limit": "INFO"}
    message = run.finding("C12", "kinematics.skipped_near_limit")["message"]
    assert message == (
        f"Skipped because joint {joint} is within 5 deg of a conservative limit "
        f"({limit:g} deg). Straight-line motion stays unknown until the probe is run from a pose "
        "away from the limits."
    )
    assert run.report["decision_32"] == "unknown"  # type: ignore[index]
    assert not [
        r for r in fake_robot.received() if r.name in ("positivesolution", "inversesolution")
    ]


@pytest.mark.parametrize("joint", [1, 2, 3, 4, 5, 6])
def test_exactly_five_degrees_inside_the_limit_still_runs_and_skips_no_neighbour(
    fake_robot: FakeRobot, tmp_path: Path, joint: int
) -> None:
    """`|q| + 5` equal to the limit is not above it; the edge rule must not drop inward or outward steps."""  # noqa: E501
    limit = LIMITS[joint]
    fake_robot.set_joints(joints_with(joint, limit - 5.0))
    run = run_preflight(fake_robot, tmp_path, *FAST)
    no_traceback(run)
    assert "kinematics.skipped_near_limit" not in run.codes("C12")
    assert run.report["decision_32"] == "usable"  # type: ignore[index]
    assert run.check("C12")["details"]["neighbours_skipped"] == 0
    sent = [r for r in fake_robot.received() if r.name in ("positivesolution", "inversesolution")]
    assert len(sent) == 2 + 4 * 12 * 3  # nothing was left out


def test_the_edge_skip_rule_is_not_inverted(fake_robot: FakeRobot, tmp_path: Path) -> None:
    """Every neighbour that moves a joint outward above the limit is never asked about, every
    other neighbour is. An inverted rule would skip the inward steps and send the outward ones."""
    fake_robot.set_joints(joints_with(1, 165.0))  # five degrees below the J1 entry of the table
    run = run_preflight(fake_robot, tmp_path, *FAST)
    no_traceback(run)
    forward = [
        r.text for r in fake_robot.received() if r.name == "positivesolution" and "{" not in r.text
    ]
    joints_sent = [tuple(float(v) for v in re.findall(r"-?\d+\.\d+", t)[:6]) for t in forward]
    outward = [q for q in joints_sent if abs(q[0]) > 165.0 + 1e-6]
    inward = [q for q in joints_sent if abs(q[0]) < 165.0 - 1e-6]
    assert outward, "outward steps within the limit must be probed"  # 166 ... 170 are fine
    assert inward, "inward steps must be probed"
    assert all(abs(q[0]) <= 170.0 + 1e-6 for q in joints_sent)  # none beyond the table's 170
    assert run.check("C12")["details"]["neighbours_skipped"] == 0


# -- ruling: state unknown after the probe --------------------------------------------------------


def test_state_unreadable_after_the_probe(fake_robot: FakeRobot, tmp_path: Path) -> None:
    def break_state_queries() -> None:
        fake_robot.faults.error_id_by_command = {"robotmode": -1, "geterrorid": -1}

    with when_command_seen(fake_robot, "inversesolution", break_state_queries):
        run = run_preflight(fake_robot, tmp_path, *FAST)
    no_traceback(run)
    codes = run.codes("C12")
    assert codes["kinematics.state_unknown"] == "WARN"
    assert "kinematics.ok" not in codes
    assert run.finding("C12", "kinematics.state_unknown")["message"] == (
        "The robot's state after the probe could not be read. Check DobotStudio Pro for alarms. "
        "Straight-line motion will be unavailable."
    )
    assert run.report["decision_32"] == "not_usable"  # type: ignore[index]
    only_allowed(fake_robot)
    sockets_closed(fake_robot)


# -- ruling: port usage errors --------------------------------------------------------------------


@pytest.mark.parametrize("flag", ["--dashboard-port", "--feedback-port"])
def test_port_30003_is_a_usage_error_before_any_connection(
    fake_robot: FakeRobot, tmp_path: Path, flag: str
) -> None:
    argv = ["--host", fake_robot.host, "--out", str(tmp_path), "--no-notes", flag, "30003"]
    if flag == "--dashboard-port":
        argv += ["--feedback-port", str(fake_robot.feedback_port)]
    else:
        argv += ["--dashboard-port", str(fake_robot.dashboard_port)]
    code, out, err = run_main(argv)
    assert code == 2
    assert "Traceback" not in out + err
    assert fake_robot.snapshot().connections_total == {"dashboard": 0, "motion": 0, "feedback": 0}
    assert list(tmp_path.glob("preflight-*.zip")) == []


def test_equal_dashboard_and_feedback_ports_are_a_usage_error(
    fake_robot: FakeRobot, tmp_path: Path
) -> None:
    port = str(fake_robot.dashboard_port)
    code, out, err = run_main(
        ["--host", fake_robot.host, "--dashboard-port", port, "--feedback-port", port,
         "--out", str(tmp_path), "--no-notes"]
    )  # fmt: skip
    assert code == 2
    assert "Traceback" not in out + err
    assert fake_robot.snapshot().connections_total == {"dashboard": 0, "motion": 0, "feedback": 0}


# -- ruling: send_failed in the transcript ---------------------------------------------------------


def break_sends_to(port: int, monkeypatch: pytest.MonkeyPatch) -> None:
    real_sendall = socket.socket.sendall
    real_send = socket.socket.send

    def peer_is_target(sock: socket.socket) -> bool:
        try:
            return bool(sock.getpeername()[1] == port)
        except OSError:
            return False

    def sendall(self: socket.socket, data: Any, *args: Any) -> Any:
        if peer_is_target(self):
            raise BrokenPipeError(32, "Broken pipe")
        return real_sendall(self, data, *args)

    def send(self: socket.socket, data: Any, *args: Any) -> Any:
        if peer_is_target(self):
            raise BrokenPipeError(32, "Broken pipe")
        return real_send(self, data, *args)

    monkeypatch.setattr(socket.socket, "sendall", sendall)
    monkeypatch.setattr(socket.socket, "send", send)


def test_a_request_that_was_never_written_is_send_failed_not_closed(
    fake_robot: FakeRobot, monkeypatch: pytest.MonkeyPatch
) -> None:
    seen: list[Exchange] = []
    channel = TextChannel(fake_robot.host, fake_robot.dashboard_port, observer=seen.append)
    channel.connect()
    break_sends_to(fake_robot.dashboard_port, monkeypatch)
    try:
        with pytest.raises(Exception, match=r"."):
            channel.request("RobotMode()")
    finally:
        channel.close()
    assert [e.outcome for e in seen] == ["send_failed"]
    assert fake_robot.received() == ()


def test_send_failed_appears_in_the_transcript_of_a_whole_run(
    fake_robot: FakeRobot, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    break_sends_to(fake_robot.dashboard_port, monkeypatch)
    run = run_preflight(fake_robot, tmp_path)
    no_traceback(run)
    rows = [json.loads(line) for line in run.members["transcript.jsonl"].decode().splitlines()]
    assert rows
    assert rows[0]["command"] == "RobotMode()"
    assert rows[0]["outcome"] == "send_failed"
    assert all(r["outcome"] != "closed" for r in rows)
    assert fake_robot.received() == ()
    sockets_closed(fake_robot)


# -- ruling: orientations are compared as rotations -----------------------------------------------


def rotation(rx: float, ry: float, rz: float) -> np.ndarray:
    a, b, c = (math.radians(v) for v in (rx, ry, rz))
    rot_x = np.array([[1, 0, 0], [0, math.cos(a), -math.sin(a)], [0, math.sin(a), math.cos(a)]])
    rot_y = np.array([[math.cos(b), 0, math.sin(b)], [0, 1, 0], [-math.sin(b), 0, math.cos(b)]])
    rot_z = np.array([[math.cos(c), -math.sin(c), 0], [math.sin(c), math.cos(c), 0], [0, 0, 1]])
    return rot_z @ rot_y @ rot_x


def same_rotation_other_angles(rx: float, rz: float) -> tuple[float, float]:
    """At ry = +90 deg the rotation Rz(rz) Ry(90) Rx(rx) depends on rx - rz only."""
    return rx + 40.0, rz + 40.0


def test_two_descriptions_of_one_rotation_near_ry_90_agree(
    fake_robot: FakeRobot, tmp_path: Path
) -> None:
    rx, rz = 10.0, 20.0
    rx2, rz2 = same_rotation_other_angles(rx, rz)
    assert np.allclose(rotation(rx, 90.0, rz), rotation(rx2, 90.0, rz2), atol=1e-12)
    # The status packet says one thing, the robot's own GetPose another: the same rotation.
    fake_robot.faults.feedback_field_overrides = {
        "tool_vector_actual": (100.0, 200.0, 300.0, rx, 90.0, rz)
    }
    fake_robot.faults.raw_reply_by_command = {
        "getpose": f"0,{{100.000000,200.000000,300.000000,{rx2:.6f},90.000000,{rz2:.6f}}},GetPose();".encode()  # noqa: E501
    }
    run = run_preflight(fake_robot, tmp_path, "--skip-kinematics", "--skip-multi-connection")
    no_traceback(run)
    assert run.status("C08") == "PASS"
    assert "cross_check.ok" in run.codes("C08")


def test_different_rotations_are_still_told_apart(fake_robot: FakeRobot, tmp_path: Path) -> None:
    fake_robot.faults.feedback_field_overrides = {
        "tool_vector_actual": (100.0, 200.0, 300.0, 10.0, 90.0, 20.0)
    }
    fake_robot.faults.raw_reply_by_command = {
        "getpose": b"0,{100.000000,200.000000,300.000000,10.000000,90.000000,25.000000},GetPose();"
    }
    run = run_preflight(fake_robot, tmp_path, "--skip-kinematics", "--skip-multi-connection")
    assert run.status("C08") == "FAIL"
    assert "cross_check.pose_differs" in run.codes("C08")


# -- exit codes 70 and 130, sockets after every exit path -----------------------------------------


@pytest.mark.parametrize(
    ("raised", "code"), [(RuntimeError("boom"), 70), (KeyboardInterrupt(), 130)]
)
def test_unexpected_error_exits_70_and_ctrl_c_exits_130(
    fake_robot: FakeRobot,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    raised: BaseException,
    code: int,
) -> None:
    real_request = TextChannel.request
    calls = []

    def request(self: TextChannel, command: str, **kwargs: Any) -> str:
        calls.append(command)
        if len(calls) == 3:
            raise raised
        return real_request(self, command, **kwargs)

    monkeypatch.setattr(TextChannel, "request", request)
    run = run_preflight(fake_robot, tmp_path)
    assert run.code == code
    assert "Traceback" not in run.stdout + run.stderr
    assert run.stdout.isascii()
    assert run.stderr.isascii()
    assert len(calls) == 3
    sockets_closed(fake_robot)
    only_allowed(fake_robot)
    if code == 130:
        assert run.zip_path is None  # no diagnostics file after Ctrl+C
        assert list(tmp_path.glob("*.zip")) == []
    else:
        assert len(run.stdout.strip().splitlines()) >= 1
        if run.zip_path is not None:
            with zipfile.ZipFile(run.zip_path) as archive:
                text = "".join(
                    archive.read(n).decode("utf-8", "replace") for n in archive.namelist()
                )
            assert "boom" in text


@pytest.mark.parametrize(
    "setup",
    ["healthy", "dashboard_closed", "feedback_silent", "wrong_type", "alarm", "ik_fails"],
)
def test_every_socket_is_closed_after_every_exit_path(
    fake_robot_factory: FakeRobotFactory, tmp_path: Path, setup: str
) -> None:
    fake = fake_robot_factory(FakeRobotConfig(robot_type=5) if setup == "wrong_type" else None)
    if setup == "dashboard_closed":
        fake.set_listening("dashboard", False)
    elif setup == "feedback_silent":
        fake.faults.feedback_silent = True
    elif setup == "alarm":
        fake.set_alarms(controller=[17])
    elif setup == "ik_fails":
        fake.faults.ik_fail_after_calls = 3
    run = run_preflight(fake, tmp_path, *FAST)
    no_traceback(run)
    sockets_closed(fake)
    only_allowed(fake)


def test_unwritable_output_directory_closes_sockets_and_exits_4(
    fake_robot: FakeRobot, tmp_path: Path
) -> None:
    blocker = tmp_path / "file"
    blocker.write_text("x", encoding="utf-8")
    run = run_preflight(fake_robot, blocker / "inside", *FAST)
    assert run.code == 4
    sockets_closed(fake_robot)


# -- only allowed commands on reconnect and fault paths -------------------------------------------


def test_reconnect_after_a_kinematics_error_sends_only_allowed_commands(
    fake_robot: FakeRobot, tmp_path: Path
) -> None:
    fake_robot.faults.close_on_commands = frozenset({"inversesolution"})
    run = run_preflight(fake_robot, tmp_path, *FAST)
    no_traceback(run)
    assert "kinematics.command_error" in run.codes("C12")
    assert fake_robot.snapshot().connections_total["dashboard"] >= 2  # it reconnected
    only_allowed(fake_robot)
    sockets_closed(fake_robot)


def test_a_dropped_first_dashboard_connection_is_replaced_with_allowed_commands_only(
    fake_robot: FakeRobot, tmp_path: Path
) -> None:
    fake_robot.faults.dashboard_multi_client = MultiClientPolicy.DROP_OLD
    run = run_preflight(fake_robot, tmp_path)
    no_traceback(run)
    assert run.codes("C10") == {"multi.dashboard.first_dropped": "WARN"}
    only_allowed(fake_robot)
    sockets_closed(fake_robot)


# -- finding codes that had no test ---------------------------------------------------------------


def test_multi_dashboard_lost(fake_robot: FakeRobot, tmp_path: Path) -> None:
    fake_robot.faults.dashboard_multi_client = MultiClientPolicy.DROP_OLD
    # Every RobotMode() answer is held for 0.5 s. C10 touches A and reopens only after B's
    # answer, so the listener is closed well before the reopening; without the hold this was a
    # race between this thread's polling and the preflight's reconnect.
    fake_robot.faults.reply_delay_by_command = {"robotmode": 0.5}

    def stop_listening() -> None:
        deadline_s = time.perf_counter() + 20.0
        while fake_robot.snapshot().connections_total["dashboard"] < 2:
            assert time.perf_counter() < deadline_s, "second dashboard connection never came"
            time.sleep(0.001)
        fake_robot.set_listening("dashboard", False)

    with when_command_seen(fake_robot, "robotmode", lambda: None):
        thread = threading.Thread(target=stop_listening, daemon=True)
        thread.start()
        run = run_preflight(fake_robot, tmp_path)
        thread.join(timeout=10)
    no_traceback(run)
    assert run.code == 1
    assert run.codes("C10") == {"multi.dashboard.lost": "FAIL"}
    assert run.finding("C10", "multi.dashboard.lost")["message"] == (
        "The dashboard connection was lost and could not be reopened."
    )
    for check_id in ("C12", "C14"):
        assert run.status(check_id) == "SKIP"
        assert "skipped.no_dashboard" in run.codes(check_id)
    only_allowed(fake_robot)
    sockets_closed(fake_robot)


def test_kinematics_skipped_frames(fake_robot: FakeRobot, tmp_path: Path) -> None:
    fake_robot.faults.feedback_field_overrides = {"user_index": 12}
    run = run_preflight(fake_robot, tmp_path, *FAST)
    no_traceback(run)
    assert run.status("C12") == "SKIP"
    assert "kinematics.skipped_frames" in run.codes("C12")
    assert run.report["decision_32"] == "unknown"  # type: ignore[index]
    assert not [
        r for r in fake_robot.received() if r.name in ("positivesolution", "inversesolution")
    ]


def test_alarm_flag_mismatch(fake_robot: FakeRobot, tmp_path: Path) -> None:
    fake_robot.set_alarms(controller=[17])
    fake_robot.faults.feedback_field_overrides = {"error_status": 0, "robot_mode": 5}
    run = run_preflight(fake_robot, tmp_path, *FAST)
    no_traceback(run)
    assert run.codes("C09")["alarms.flag_mismatch"] == "WARN"
    assert run.finding("C09", "alarms.flag_mismatch")["message"] == (
        "The alarm list and the status packet disagree about whether there is an alarm."
    )


def test_the_reverse_flag_mismatch(fake_robot: FakeRobot, tmp_path: Path) -> None:
    fake_robot.faults.feedback_field_overrides = {"error_status": 1}
    run = run_preflight(fake_robot, tmp_path, *FAST)
    no_traceback(run)
    assert "alarms.flag_mismatch" in run.codes("C09")


def test_alarm_table_missing(
    fake_robot: FakeRobot, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    fake_robot.set_alarms(controller=[17])

    def broken(cls: type[AlarmTable], directory: Path | None = None) -> AlarmTable:  # noqa: ARG001
        raise AlarmTableError("the tables are not there")

    monkeypatch.setattr(AlarmTable, "load", classmethod(broken))
    run = run_preflight(fake_robot, tmp_path, "--skip-kinematics", *FAST)
    no_traceback(run)
    assert run.codes("C09")["alarms.table_missing"] == "WARN"
    assert run.finding("C09", "alarms.table_missing")["message"] == (
        "The alarm tables could not be read; alarms are shown as numbers only."
    )


def test_orientation_none(fake_robot: FakeRobot, tmp_path: Path) -> None:
    fake_robot.faults.feedback_field_overrides = {"actual_quaternion": (0.5, 0.5, 0.5, 0.5)}
    run = run_preflight(fake_robot, tmp_path, *FAST)
    no_traceback(run)
    assert run.codes("C13") == {"orientation.none": "WARN"}
    assert run.finding("C13", "orientation.none")["message"] == (
        "The reported angles match neither expected convention."
    )


def test_state_quaternion_invalid(fake_robot: FakeRobot, tmp_path: Path) -> None:
    fake_robot.faults.feedback_field_overrides = {"actual_quaternion": (2.0, 0.0, 0.0, 0.0)}
    run = run_preflight(fake_robot, tmp_path, *FAST)
    no_traceback(run)
    assert run.codes("C07")["state.quaternion_invalid"] == "WARN"
    assert run.finding("C07", "state.quaternion_invalid")["message"] == (
        "The reported orientation quaternion is not a unit quaternion."
    )


def test_terminal485_unexpected(fake_robot: FakeRobot, tmp_path: Path) -> None:
    fake_robot.faults.raw_reply_by_command = {"getterminal485": b"0,{9600,E,2},GetTerminal485();"}
    run = run_preflight(fake_robot, tmp_path, *FAST)
    no_traceback(run)
    assert run.codes("C14") == {"terminal485.unexpected": "WARN"}
    assert run.finding("C14", "terminal485.unexpected")["message"] == (
        "Flange RS485 is set to 9600 baud, parity E, 2 stop bit(s). The gripper expects 115200, N, 1."  # noqa: E501
    )


def test_terminal485_query_failed(fake_robot: FakeRobot, tmp_path: Path) -> None:
    fake_robot.faults.error_id_by_command = {"getterminal485": -1}
    run = run_preflight(fake_robot, tmp_path, *FAST)
    no_traceback(run)
    assert run.codes("C14") == {"terminal485.query_failed": "WARN"}
    assert run.finding("C14", "terminal485.query_failed")["message"].startswith(
        "The robot did not answer GetTerminal485(): "
    )


def test_cross_check_pose_differs(fake_robot: FakeRobot, tmp_path: Path) -> None:
    pose = (209.059334, -305.371429, 376.152870, -173.16266, 0.823417, 117.294183)
    shifted = (pose[0] + 5.0, *pose[1:])
    fake_robot.faults.feedback_field_overrides = {"tool_vector_actual": shifted}
    run = run_preflight(fake_robot, tmp_path, "--skip-kinematics", *FAST)
    no_traceback(run)
    assert run.status("C08") == "FAIL"
    assert "cross_check.pose_differs" in run.codes("C08")
    assert "cross_check.joints_differ" not in run.codes("C08")
    assert run.finding("C08", "cross_check.pose_differs")["message"].startswith(
        "The decoded tool pose differs from the robot's own answer by "
    )
    assert run.finding("C08", "cross_check.pose_differs")["message"].endswith(
        "Do not go on to the next phase."
    )


def test_cross_check_no_packet(fake_robot: FakeRobot, tmp_path: Path) -> None:
    def pause_feedback() -> None:
        fake_robot.faults.feedback_pause_s = 1.0

    with when_command_seen(fake_robot, "getangle", pause_feedback):
        run = run_preflight(fake_robot, tmp_path, "--skip-kinematics", *FAST)
    no_traceback(run)
    assert run.status("C08") == "FAIL"
    assert run.codes("C08").get("cross_check.no_packet") == "FAIL"
    assert run.finding("C08", "cross_check.no_packet")["message"] == (
        "No status packet arrived to compare with the robot's answer."
    )


def test_kinematics_roundtrip_mismatch(fake_robot: FakeRobot, tmp_path: Path) -> None:
    fake_robot.faults.ik_joint_offset_deg = 0.5
    run = run_preflight(fake_robot, tmp_path, *FAST)
    no_traceback(run)
    assert run.codes("C12")["kinematics.roundtrip_mismatch"] == "WARN"
    message = run.finding("C12", "kinematics.roundtrip_mismatch")["message"]
    assert re.fullmatch(
        r"Inverse then forward kinematics does not return to the same pose: worst error "
        r"[\d.]+ mm and [\d.]+ deg over \d+ poses\. Straight-line motion will be unavailable\.",
        message,
    ), message
    assert run.report["decision_32"] == "not_usable"  # type: ignore[index]


def test_kinematics_other_branch(fake_robot: FakeRobot, tmp_path: Path) -> None:
    fake_robot.faults.ik_other_branch = True
    run = run_preflight(fake_robot, tmp_path, *FAST)
    no_traceback(run)
    codes = run.codes("C12")
    assert codes["kinematics.other_branch"] == "WARN"
    assert "kinematics.ok" in codes  # other_branch does not make the kinematics unusable
    assert run.report["decision_32"] == "usable"  # type: ignore[index]
    assert re.fullmatch(
        r"InverseSolution returned a different arm configuration from the one asked for in \d+ of \d+ cases\.",  # noqa: E501
        run.finding("C12", "kinematics.other_branch")["message"],
    )


def test_feedback_rate_and_period_off(fake_robot_factory: FakeRobotFactory, tmp_path: Path) -> None:
    fake = fake_robot_factory(FakeRobotConfig(feedback_period_s=0.02))
    run = run_preflight(fake, tmp_path, "--skip-kinematics", *FAST)
    no_traceback(run)
    codes = run.codes("C05")
    assert codes["feedback.rate_off"] == "WARN"
    assert codes["feedback.period_off"] == "WARN"
    assert "feedback.ok" not in codes
    assert re.fullmatch(
        r"Status packets arrive at [\d.]+ per second; 125 was expected\.",
        run.finding("C05", "feedback.rate_off")["message"],
    )
    assert run.finding("C05", "feedback.period_off")["message"] == (
        "The robot's packet timestamps advance by 20 ms; 8 was expected."
    )
