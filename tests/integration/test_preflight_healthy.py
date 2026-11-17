"""T1.3 acceptance criteria 1 to 4 and 7 against a healthy fake robot."""

import json
import re
import struct
from itertools import pairwise
from pathlib import Path

import pytest

import backend
from backend.robot.feedback import Resynchroniser
from backend.sim import FakeRobot
from backend.sim.kinematics import ArmModel
from tests.support import DEFAULT_JOINTS_DEG, PreflightRun, run_preflight

URDF = Path(__file__).resolve().parents[2] / "third_party/dobot/ros-6axis/cr3_robot.urdf"
NUM = r"-?\d+\.\d{6}"
SIX = ",".join([NUM] * 6)
ALLOWED_PATTERNS = [
    r"RobotMode\(\)",
    r"GetAngle\(\)",
    r"GetPose\(\)",
    r"GetErrorID\(\)",
    r"GetTerminal485\(\)",
    rf"PositiveSolution\({SIX},\d,\d\)",
    rf"InverseSolution\({SIX},\d,\d,1,\{{{SIX}\}}\)",
]
CHECK_NAMES = [
    "environment",
    "dashboard_connect",
    "tcp_mode",
    "feedback_connect",
    "feedback_stream",
    "robot_type",
    "state",
    "cross_check",
    "alarms",
    "second_dashboard",
    "second_feedback",
    "kinematics_probe",
    "orientation_convention",
    "terminal485",
    "notes",
]
TITLES = [
    "Environment",
    "Dashboard connection",
    "TCP mode",
    "Feedback connection",
    "Feedback stream",
    "Robot type",
    "State",
    "Decoding cross-check",
    "Alarms",
    "Second dashboard connection",
    "Second feedback connection",
    "Kinematics probe",
    "Orientation convention",
    "Flange RS485 settings",
    "Operator notes",
]
TOP_LEVEL_KEYS = [
    "format_version",
    "tool",
    "started_utc",
    "duration_s",
    "environment",
    "target",
    "options",
    "verdict",
    "exit_code",
    "decision_32",
    "checks",
    "notes",
]


@pytest.fixture(scope="module")
def fake_robot(module_fake_robot: FakeRobot) -> FakeRobot:
    return module_fake_robot


@pytest.fixture(scope="module")
def healthy(fake_robot: FakeRobot, tmp_path_factory: pytest.TempPathFactory) -> PreflightRun:
    return run_preflight(fake_robot, tmp_path_factory.mktemp("healthy") / "out")


def test_exit_code_zero_and_the_expected_statuses(healthy: PreflightRun) -> None:
    assert healthy.code == 0
    assert healthy.stderr == ""
    expected = {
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
    assert {c["id"]: c["status"] for c in healthy.report["checks"]} == expected  # type: ignore[index]
    assert healthy.report["verdict"] == "PASS"  # type: ignore[index]
    assert healthy.report["decision_32"] == "usable"  # type: ignore[index]
    assert healthy.report["exit_code"] == 0  # type: ignore[index]


def test_finding_codes_of_a_healthy_run(healthy: PreflightRun) -> None:
    assert healthy.codes("C01") == {"env.ok": "INFO"}
    assert healthy.codes("C02") == {"dashboard.connected": "PASS"}
    assert healthy.codes("C03") == {"tcp_mode.ok": "PASS"}
    assert healthy.codes("C04") == {"feedback.connected": "PASS"}
    assert healthy.codes("C05") == {"feedback.ok": "PASS"}
    assert healthy.codes("C06") == {"robot_type.ok": "PASS"}
    assert healthy.codes("C07") == {"state.snapshot": "INFO"}
    assert healthy.codes("C08") == {"cross_check.ok": "PASS"}
    assert healthy.codes("C09") == {"alarms.none": "PASS"}
    assert healthy.codes("C10") == {"multi.dashboard.both_work": "INFO"}
    assert healthy.codes("C11") == {"multi.feedback.both_work": "INFO"}
    assert healthy.codes("C12") == {"kinematics.ok": "PASS"}
    assert healthy.codes("C13") == {"orientation.xyz_fixed": "INFO"}
    assert healthy.codes("C14") == {"terminal485.ok": "INFO"}
    assert list(healthy.codes("C15")) == ["notes.skipped"]


def test_messages_use_the_specified_wording(healthy: PreflightRun, fake_robot: FakeRobot) -> None:
    host, port = fake_robot.host, fake_robot.dashboard_port
    assert (
        healthy.finding("C02", "dashboard.connected")["message"] == f"Connected to {host}:{port}."
    )
    assert healthy.finding("C03", "tcp_mode.ok")["message"] == (
        "The robot is in TCP/IP mode. Robot mode 4 (disabled)."
    )
    assert healthy.finding("C06", "robot_type.ok")["message"] == "Robot type 3 (CR3)."
    assert healthy.finding("C09", "alarms.none")["message"] == "No alarms."
    assert healthy.finding("C07", "state.snapshot")["message"] == (
        "Mode 4 (disabled), enabled 0, alarm 0, speed ratio 50%."
    )
    assert healthy.finding("C14", "terminal485.ok")["message"] == (
        "Flange RS485: 115200 baud, no parity, 1 stop bit, as the gripper expects."
    )
    assert healthy.finding("C10", "multi.dashboard.both_work")["message"] == (
        "The robot serves two dashboard connections at once."
    )
    assert healthy.finding("C11", "multi.feedback.both_work")["message"] == (
        "The robot serves two status connections at once."
    )
    assert healthy.finding("C13", "orientation.xyz_fixed")["message"] == (
        "The reported angles are consistent with rotations about fixed X, then Y, then Z."
    )


def test_console_layout(healthy: PreflightRun, fake_robot: FakeRobot) -> None:
    lines = healthy.stdout.splitlines()
    assert lines[0] == f"cr3-dashboard preflight {backend.__version__}"
    assert lines[1] == "This tool only reads. It never enables, moves or changes the robot."
    assert lines[2] == (
        f"Target {fake_robot.host}  dashboard port {fake_robot.dashboard_port}  "
        f"feedback port {fake_robot.feedback_port}"
    )
    for check_id, title in zip((f"C{n:02d}" for n in range(1, 16)), TITLES, strict=True):
        if check_id != "C01":
            assert f"... {check_id} {title}" in lines, check_id
        assert any(
            re.match(rf"\[(PASS|INFO|WARN|FAIL|SKIP)\] {check_id} {re.escape(title)}: ", line)
            for line in lines
        ), check_id
    assert "[PASS] C03 TCP mode: The robot is in TCP/IP mode. Robot mode 4 (disabled)." in lines
    assert "Result: PASS  (0 failed, 0 warning(s))" in lines
    assert "Straight-line motion through the stream (decision 32): usable" in lines
    assert lines[-1] == "Please upload this file so the results can be reviewed."
    assert lines[-2] == f"Diagnostics file: {healthy.zip_path}"
    assert Path(lines[-2].removeprefix("Diagnostics file: ")).is_absolute()
    # the report lines come after every progress line
    last_progress = max(i for i, line in enumerate(lines) if line.startswith("... "))
    first_result = min(i for i, line in enumerate(lines) if re.match(r"\[[A-Z]+\] C01", line))
    assert last_progress < first_result
    # extra lines of a finding are indented by six spaces
    state_lines = [line for line in lines if line.startswith("      ")]
    assert len(state_lines) >= 8


def test_console_is_ascii_and_has_no_traceback(healthy: PreflightRun) -> None:
    assert healthy.stdout.isascii()
    assert healthy.stderr.isascii()
    assert "Traceback" not in healthy.stdout + healthy.stderr


def test_the_zip_name_and_members(healthy: PreflightRun) -> None:
    assert healthy.zip_path is not None
    assert re.fullmatch(r"preflight-\d{8}T\d{6}Z-robot\.zip", healthy.zip_path.name)
    assert set(healthy.members) == {
        "report.txt",
        "report.json",
        "feedback_raw.bin",
        "feedback_chunks.json",
        "transcript.jsonl",
        "preflight.log",
    }
    assert [p.name for p in healthy.zip_path.parent.iterdir()] == [healthy.zip_path.name]


def test_report_txt_is_the_summary_block(healthy: PreflightRun) -> None:
    text = healthy.members["report.txt"].decode("utf-8")
    assert "\r" not in text
    assert text.splitlines()[0] == f"cr3-dashboard preflight {backend.__version__}"
    assert "[PASS] C03 TCP mode:" in text
    assert "Result: PASS  (0 failed, 0 warning(s))" in text
    assert "... C05 Feedback stream" not in text  # no progress lines in the file


def test_report_json_structure(healthy: PreflightRun, fake_robot: FakeRobot) -> None:
    raw = healthy.members["report.json"].decode("utf-8")
    assert raw.startswith('{\n  "format_version": 1,\n')
    assert "\r" not in raw
    report = json.loads(raw, object_pairs_hook=dict)
    assert list(report) == TOP_LEVEL_KEYS
    assert report["format_version"] == 1
    assert report["tool"] == {"name": "cr3-dashboard preflight", "version": backend.__version__}
    assert re.fullmatch(r"\d{4}-\d\d-\d\dT\d\d:\d\d:\d\dZ", report["started_utc"])
    assert isinstance(report["duration_s"], int | float)
    assert report["duration_s"] > 0.5
    assert set(report["environment"]) == {"python", "platform"}
    assert report["target"] == {
        "host": fake_robot.host,
        "dashboard_port": fake_robot.dashboard_port,
        "feedback_port": fake_robot.feedback_port,
        "label": "robot",
    }
    assert report["options"] == {
        "capture_seconds": 0.5,
        "expect_robot_type": 3,
        "notes": False,
        "skip_kinematics": False,
        "skip_multi_connection": False,
    }
    assert report["notes"] is None
    checks = report["checks"]
    assert [c["id"] for c in checks] == [f"C{n:02d}" for n in range(1, 16)]
    assert [c["name"] for c in checks] == CHECK_NAMES
    assert [c["title"] for c in checks] == TITLES
    for check in checks:
        assert list(check) == ["id", "name", "title", "status", "findings", "details"]
        assert check["findings"], check["id"]
        for finding in check["findings"]:
            assert list(finding) == ["code", "status", "message", "lines"]
            assert finding["message"].strip()
            assert isinstance(finding["lines"], list)


def test_report_json_contains_no_nan_or_infinity(healthy: PreflightRun) -> None:
    def refuse(constant: str) -> None:
        pytest.fail(f"report.json contains {constant}")

    json.loads(healthy.members["report.json"].decode("utf-8"), parse_constant=refuse)


def test_report_details_keys(healthy: PreflightRun) -> None:
    assert set(healthy.check("C03")["details"]) == {"robot_mode"}
    assert healthy.check("C03")["details"]["robot_mode"] == 4
    c05 = healthy.check("C05")["details"]
    assert {
        "bytes_received",
        "chunks",
        "packets_valid",
        "bytes_discarded_before_first_packet",
        "bytes_discarded_later",
        "resync_events",
        "host_rate_hz",
        "controller_delta_ms",
        "host_gap_ms_max",
        "clock_drift_ms",
    } <= set(c05)
    assert set(c05["controller_delta_ms"]) == {"min", "median", "max", "count_not_8"}
    assert c05["controller_delta_ms"]["median"] == 8
    assert c05["controller_delta_ms"]["count_not_8"] == 0
    assert c05["bytes_discarded_before_first_packet"] == 0
    assert c05["bytes_discarded_later"] == 0
    assert 112.5 <= c05["host_rate_hz"] <= 137.5
    assert c05["bytes_received"] >= c05["packets_valid"] * 1440
    assert set(healthy.check("C06")["details"]) == {"robot_type", "expected"}
    assert healthy.check("C06")["details"] == {"robot_type": 3, "expected": 3}
    c07 = healthy.check("C07")["details"]
    assert set(c07) == {"packet", "status_bytes_hex", "moving"}
    assert c07["moving"] is False
    assert re.fullmatch(r"[0-9a-f]{64}", c07["status_bytes_hex"])
    assert c07["status_bytes_hex"][:8] == "0101ff01"  # hand_type 1, 1, -1, 1
    assert c07["packet"]["robot_type"] == 3
    assert c07["packet"]["q_actual_deg"] == pytest.approx(DEFAULT_JOINTS_DEG, abs=1e-9)
    assert len(c07["packet"]) == 65
    c08 = healthy.check("C08")["details"]
    assert set(c08) == {
        "moving",
        "get_angle",
        "packet_joints",
        "joint_error_deg",
        "get_pose",
        "packet_pose",
        "position_error_mm",
        "angle_error_deg",
    }
    assert c08["moving"] is False
    assert c08["joint_error_deg"] < 1e-5
    assert c08["position_error_mm"] < 1e-5
    c09 = healthy.check("C09")["details"]
    assert c09 == {"controller": [], "servo": [[], [], [], [], [], []], "error_status": 0}
    c10 = healthy.check("C10")["details"]
    assert set(c10) == {
        "second_connected",
        "second_answered",
        "first_answered_after",
        "reconnected",
    }
    assert c10["second_connected"] is True
    assert c10["second_answered"] is True
    assert c10["first_answered_after"] is True
    c11 = healthy.check("C11")["details"]
    assert set(c11) == {"first_packets", "second_packets", "second_connected"}
    assert c11["first_packets"] >= 10
    assert c11["second_packets"] >= 10
    assert c11["second_connected"] is True
    c13 = healthy.check("C13")["details"]
    assert set(c13) == {
        "reported_angles",
        "reported_quaternion",
        "error_xyz_fixed",
        "error_zyx_fixed",
    }
    assert c13["error_xyz_fixed"] <= 0.001 < c13["error_zyx_fixed"]
    assert healthy.check("C14")["details"] == {"baud_rate": 115200, "parity": "N", "stop_bits": 1}


def test_kinematics_details(healthy: PreflightRun) -> None:
    d = healthy.check("C12")["details"]
    assert {
        "q0",
        "reported_pose",
        "user_index",
        "tool_index",
        "fk_position_error_mm",
        "fk_angle_error_deg",
        "ik_joint_error_deg",
        "neighbours",
        "neighbours_skipped",
        "commands_sent",
        "fk_ms",
        "ik_ms",
        "mode_before",
        "mode_after",
        "alarms_before",
        "alarms_after",
        "stopped_early",
    } <= set(d)
    assert d["commands_sent"] == 146
    assert len(d["neighbours"]) == 48
    assert d["neighbours_skipped"] == 0
    assert d["stopped_early"] is False
    assert (d["mode_before"], d["mode_after"]) == (4, 4)
    assert d["q0"] == pytest.approx(DEFAULT_JOINTS_DEG, abs=1e-5)
    assert (d["user_index"], d["tool_index"]) == (0, 0)
    for key in ("fk_ms", "ik_ms"):
        assert set(d[key]) == {"count", "median", "p95", "max"}
    assert d["fk_ms"]["count"] == 1 + 48 * 2  # P0, then P' and P'' for each neighbour
    assert d["ik_ms"]["count"] == 1 + 48
    assert set(d["neighbours"][0]) == {
        "step_deg",
        "joint",
        "sign",
        "roundtrip_position_error_mm",
        "roundtrip_angle_error_deg",
        "joint_error_deg",
        "distance_mm",
    }
    signs = {1: "+", "+": "+", -1: "-", "-": "-"}
    assert [(n["step_deg"], n["joint"], signs[n["sign"]]) for n in d["neighbours"][:4]] == [
        (0.5, 1, "+"),
        (0.5, 1, "-"),
        (0.5, 2, "+"),
        (0.5, 2, "-"),
    ]


@pytest.mark.usefixtures("healthy")
def test_every_command_sent_is_one_of_the_seven_in_the_specified_format(
    fake_robot: FakeRobot,
) -> None:
    received = fake_robot.received()
    assert received
    assert {r.port for r in received} == {"dashboard"}
    for command in received:
        assert any(re.fullmatch(p, command.text) for p in ALLOWED_PATTERNS), command.text
    assert fake_robot.snapshot().connections_total["motion"] == 0
    assert fake_robot.snapshot().unmodelled_commands == ()
    # the tool connects only to the two ports it was given
    assert fake_robot.snapshot().connections_total["dashboard"] >= 1
    assert fake_robot.snapshot().connections_total["feedback"] >= 1


def test_the_transcript_records_every_dashboard_exchange(
    healthy: PreflightRun, fake_robot: FakeRobot
) -> None:
    rows = [json.loads(line) for line in healthy.members["transcript.jsonl"].decode().splitlines()]
    received = fake_robot.received()
    assert [r["command"] for r in rows] == [r.text for r in received]
    assert [r["seq"] for r in rows] == list(range(1, len(rows) + 1))
    assert {r["connection"] for r in rows} <= {"dashboard-1", "dashboard-2", "dashboard-3"}
    assert rows[0]["connection"] == "dashboard-1"
    assert rows[0]["command"] == "RobotMode()"
    assert rows[0]["reply"] == "0,{4},RobotMode()"
    assert rows[0]["outcome"] == "reply"
    assert rows[0]["error_id"] == 0
    assert rows[0]["echo"] == "exact"
    assert rows[0]["stale"] == ""
    for row in rows:
        assert list(row) == [
            "seq",
            "connection",
            "t_send_ns",
            "t_done_ns",
            "command",
            "outcome",
            "reply",
            "stale",
            "error_id",
            "echo",
        ]
        assert 0 <= row["t_send_ns"] <= row["t_done_ns"]


def test_feedback_capture_replays_to_the_reported_packet_count(healthy: PreflightRun) -> None:
    raw = healthy.members["feedback_raw.bin"]
    chunks = json.loads(healthy.members["feedback_chunks.json"].decode("utf-8"))
    assert chunks["format_version"] == 1
    assert sum(n for _, n in chunks["chunks"]) == len(raw)
    sync = Resynchroniser()
    position = 0
    packets = 0
    for _t_ns, size in chunks["chunks"]:
        packets += len(sync.feed(raw[position : position + size]))
        position += size
    c05 = healthy.check("C05")["details"]
    assert packets == c05["packets_valid"] >= 50
    assert sync.bytes_received == c05["bytes_received"] == len(raw)
    assert len(chunks["chunks"]) == c05["chunks"]
    stamps = [struct.unpack_from("<Q", raw, i * 1440 + 32)[0] for i in range(packets)]
    assert {b - a for a, b in pairwise(stamps)} == {8}


@pytest.mark.usefixtures("healthy")
def test_kinematics_probe_is_limited_and_asks_only_reachable_poses(fake_robot: FakeRobot) -> None:
    model = ArmModel.from_urdf(URDF)
    q0 = DEFAULT_JOINTS_DEG
    numbers = re.compile(NUM)
    kinematics = [
        r for r in fake_robot.received() if r.name in ("positivesolution", "inversesolution")
    ]
    assert len(kinematics) <= 146
    forward_poses: list[tuple[float, ...]] = []
    for command in kinematics:
        values = [float(v) for v in numbers.findall(command.text)]
        if command.name == "positivesolution":
            joints = values[:6]
            changed = [j for j in range(6) if abs(joints[j] - q0[j]) > 1e-5]
            assert len(changed) <= 1, command.text
            assert all(abs(joints[j] - q0[j]) <= 5.0 + 1e-5 for j in changed)
            forward_poses.append(model.fk(joints).as_tuple())
        else:
            pose, seed = values[:6], values[6:12]
            assert seed == pytest.approx(q0, abs=1e-5)
            assert any(pose == pytest.approx(p, abs=2e-6) for p in forward_poses), command.text


@pytest.mark.usefixtures("healthy")
def test_the_robot_state_is_never_changed(fake_robot: FakeRobot) -> None:
    snap = fake_robot.snapshot()
    assert snap.joints_deg == DEFAULT_JOINTS_DEG
    assert (snap.powered, snap.enabled) == (True, False)
    assert snap.controller_alarms == ()
    assert snap.robot_mode == 4
