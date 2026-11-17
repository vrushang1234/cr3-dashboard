"""T2.6 items 3 and 4: the new standalone options and the control line protocol."""

import itertools
import json
import math
import time
from collections.abc import Iterator

import pytest

from tests.simproc import SimProcess
from tests.support import (
    DEFAULT_JOINTS_DEG,
    check_reported_pid,
    connect,
    exchange,
    read_packets,
    read_to_eof,
    read_until,
    unpack_packet,
)


@pytest.fixture
def sim() -> Iterator[SimProcess]:
    process = SimProcess()
    yield process
    process.kill()


# -- command-line options ----------------------------------------------------------------------


def test_json_line_reports_bound_ports_and_pid() -> None:
    process = SimProcess()
    try:
        hello = process.hello
        assert set(hello) == {"host", "dashboard_port", "motion_port", "feedback_port", "pid"}
        ports = {hello["dashboard_port"], hello["motion_port"], hello["feedback_port"]}
        assert len(ports) == 3
        assert all(isinstance(p, int) and p > 0 for p in ports)
        check_reported_pid(hello["pid"], process.proc.pid)
        with connect("127.0.0.1", hello["dashboard_port"]) as sock:
            assert exchange(sock, "RobotMode()") == b"0,{4},RobotMode();"
    finally:
        process.kill()


def test_robot_type_period_speed_ratio_and_initial_enabled() -> None:
    process = SimProcess(
        "--robot-type",
        "5",
        "--feedback-period-s",
        "0.02",
        "--studio-speed-ratio",
        "30",
        "--initial-enabled",
    )
    try:
        with connect("127.0.0.1", process.feedback_port) as sock:
            packets = [unpack_packet(p) for p in read_packets(sock, 6)]
        assert {p["robot_type"] for p in packets} == {5}
        assert {p["enable_status"] for p in packets} == {1}
        assert {p["robot_mode"] for p in packets} == {5}
        assert {p["speed_scaling"] for p in packets} == {30.0}
        stamps = [int(p["timestamp_ms"]) for p in packets]  # type: ignore[call-overload]
        assert [b - a for a, b in itertools.pairwise(stamps)] == [20] * 5
    finally:
        process.kill()


def test_initial_powered_off_and_time_scale() -> None:
    process = SimProcess("--initial-powered-off", "--time-scale", "100")
    try:
        with connect("127.0.0.1", process.dashboard_port) as sock:
            assert exchange(sock, "RobotMode()") == b"0,{3},RobotMode();"
            # PowerOn is not modelled before M4, so the scale is only checked to be accepted.
    finally:
        process.kill()


def test_demo_motion_follows_the_sines() -> None:
    periods_s = (11.0, 13.0, 17.0, 19.0, 23.0, 29.0)
    process = SimProcess("--demo-motion")
    try:
        with connect("127.0.0.1", process.feedback_port) as sock:
            packets = [unpack_packet(p) for p in read_packets(sock, 400, timeout_s=10.0)]
        moving = [
            p
            for p in packets
            if tuple(p["q_actual_deg"]) != DEFAULT_JOINTS_DEG  # type: ignore[arg-type]
        ]
        assert len(moving) > 200
        # Fit the start of the sine from joint 1, then check every joint of every packet.
        first = moving[0]
        dev = first["q_actual_deg"][0] - DEFAULT_JOINTS_DEG[0]  # type: ignore[index]
        t0_ms = first["timestamp_ms"] - 1000 * periods_s[0] * math.asin(dev / 5.0) / (2 * math.pi)  # type: ignore[operator]
        for p in moving:
            t_s = (p["timestamp_ms"] - t0_ms) / 1000.0  # type: ignore[operator]
            for j, period in enumerate(periods_s):
                expected = DEFAULT_JOINTS_DEG[j] + 5.0 * math.sin(2 * math.pi * t_s / period)
                assert p["q_actual_deg"][j] == pytest.approx(expected, abs=2e-3)  # type: ignore[index]
        # The speeds are reported too.
        assert any(abs(p["qd_actual_deg_s"][0]) > 0.5 for p in moving)  # type: ignore[index]
    finally:
        process.kill()


def test_demo_motion_switch_at_run_time(sim: SimProcess) -> None:
    assert sim.ok("snapshot")["joint_speeds_deg_s"] == [0.0] * 6
    sim.ok("demo_motion", enabled=True)
    deadline = time.perf_counter() + 3.0
    while any(s == 0.0 for s in sim.ok("snapshot")["joint_speeds_deg_s"]):
        assert time.perf_counter() < deadline, "demo motion never started"
    sim.ok("demo_motion", enabled=False)
    time.sleep(0.1)  # a few ticks, to show the speeds stay at zero
    snap = sim.ok("snapshot")
    assert snap["joint_speeds_deg_s"] == [0.0] * 6
    assert sim.ok("snapshot")["joints_deg"] == snap["joints_deg"]


# -- the control line protocol -----------------------------------------------------------------


def test_exit_within_one_second_of_input_closing() -> None:
    process = SimProcess()
    assert process.proc.stdin is not None
    started = time.perf_counter()
    process.proc.stdin.close()
    code = process.proc.wait(timeout=5)
    elapsed = time.perf_counter() - started
    process.close()
    assert code == 0
    assert elapsed < 1.0
    # nothing listens any more
    with pytest.raises(OSError, match=r"."):
        connect("127.0.0.1", process.dashboard_port, timeout_s=0.5)


def test_without_control_stdin_standard_input_is_ignored() -> None:
    process = SimProcess(control=False)
    try:
        assert process.proc.stdin is not None
        process.proc.stdin.close()
        time.sleep(0.3)
        assert process.proc.poll() is None  # keeps serving
    finally:
        process.kill()


def test_replies_follow_requests_in_order_with_the_same_ids(sim: SimProcess) -> None:
    assert sim.proc.stdin is not None
    assert sim.proc.stdout is not None
    lines = [{"id": n, "op": "snapshot", "args": {}} for n in (7, 3, 99)]
    sim.proc.stdin.write("".join(json.dumps(x) + "\n" for x in lines))
    sim.proc.stdin.flush()
    ids = [json.loads(sim.proc.stdout.readline())["id"] for _ in lines]
    assert ids == [7, 3, 99]


@pytest.mark.parametrize(
    "line",
    [
        "not json",
        "[1, 2]",
        '"text"',
        "{}",
        '{"op": "snapshot"}',
        '{"id": 1}',
        '{"id": "a", "op": "x"}',
    ],
)
def test_a_line_that_is_not_a_request_gets_a_null_id_error(sim: SimProcess, line: str) -> None:
    reply = sim.send_raw(line)
    assert reply["id"] is None
    assert reply["ok"] is False
    assert isinstance(reply["error"], str)
    assert reply["error"]
    assert sim.ok("snapshot")  # and the process carries on


def test_unknown_op_is_an_error_with_its_id(sim: SimProcess) -> None:
    reply = sim.call("fly_to_the_moon")
    assert reply["ok"] is False
    assert isinstance(reply["error"], str)
    assert reply["id"] == 1


def test_snapshot_fields_and_hex_masks(sim: SimProcess) -> None:
    snap = sim.ok("snapshot")
    assert snap["joints_deg"] == pytest.approx(DEFAULT_JOINTS_DEG)
    assert snap["robot_mode"] == 4
    assert snap["powered"] is True
    assert snap["enabled"] is False
    assert snap["digital_inputs"] == "0000000000000000"
    assert snap["digital_outputs"] == "0000000000000000"
    assert snap["servo_alarms"] == [[]] * 6
    assert snap["controller_alarms"] == []
    assert snap["unmodelled_commands"] == []
    for key in ("tool_pose", "speed_ratio", "payload", "connections_open", "connections_total"):
        assert key in snap
    sim.ok("set_digital_inputs", mask_hex="ff")
    sim.ok("set_digital_outputs", mask_hex="8000000000000001")
    snap = sim.ok("snapshot")
    assert snap["digital_inputs"] == "00000000000000ff"
    assert snap["digital_outputs"] == "8000000000000001"


def test_state_setting_operations(sim: SimProcess) -> None:
    joints = [100.0, 1.0, 60.0, 10.0, -90.0, 70.0]
    sim.ok("set_joints", joints_deg=joints)
    assert sim.ok("snapshot")["joints_deg"] == joints
    sim.ok("set_joint_speeds", speeds_deg_s=[0.0, 0.0, 0.0, 0.0, 0.0, 0.0])
    sim.ok("set_power", powered=True, enabled=True)
    snap = sim.ok("snapshot")
    assert snap["enabled"] is True
    assert snap["robot_mode"] == 5
    sim.ok("set_alarms", controller=[17], servo={"2": [3, 4]})
    snap = sim.ok("snapshot")
    assert snap["controller_alarms"] == [17]
    assert snap["servo_alarms"][1] == [3, 4]
    assert snap["servo_alarms"][0] == []
    assert snap["robot_mode"] == 9
    sim.ok("set_alarms")
    assert sim.ok("snapshot")["controller_alarms"] == []
    sim.ok("set_speed_ratio", percent=42)
    assert sim.ok("snapshot")["speed_ratio"] == 42
    sim.ok("set_payload", load_kg=1.5, center_x_mm=1, center_y_mm=2, center_z_mm=3)
    assert sim.ok("snapshot")["payload"] == [1.5, 1, 2, 3]
    before = sim.ok("snapshot")["tool_pose"]
    sim.ok("define_frame", kind="tool", index=2, pose=[0, 0, 100, 0, 0, 0])
    sim.ok("select_frames", user_index=0, tool_index=2)
    snap = sim.ok("snapshot")
    assert snap["tool_index"] == 2
    assert snap["user_index"] == 0
    assert snap["tool_pose"] != before


@pytest.mark.parametrize(
    ("op", "args"),
    [
        ("set_joints", {"joints_deg": [999, 0, 0, 0, 0, 0]}),  # outside the limits
        ("set_joints", {"joints_deg": [1, 2, 3]}),  # wrong length
        ("set_joints", {"joints_deg": "abc"}),  # wrong type
        ("set_joints", {}),  # missing
        ("set_power", {"powered": False, "enabled": True}),
        ("set_power", {"powered": "yes", "enabled": False}),
        ("set_speed_ratio", {"percent": 101}),
        ("set_speed_ratio", {"percent": "fast"}),
        ("set_digital_inputs", {"mask_hex": "zz"}),
        ("set_digital_inputs", {"mask_hex": "1" + "0" * 16}),  # does not fit 64 bits
        ("set_alarms", {"controller": [1], "servo": {"7": [1]}}),
        ("set_alarms", {"controller": ["x"]}),
        ("select_frames", {"user_index": 10, "tool_index": 0}),
        ("define_frame", {"kind": "world", "index": 1, "pose": [0] * 6}),
        ("define_frame", {"kind": "tool", "index": 0, "pose": [0] * 6}),
        ("set_listening", {"port": "serial", "listening": False}),
        ("set_fault", {"name": "no_such_fault", "value": 1}),
        ("set_fault", {"name": "feedback_silent", "value": "yes"}),
        ("set_fault", {"name": "tcp_mode", "value": "sideways"}),
        ("set_fault", {"name": "feedback_delay_s", "value": "long"}),
        ("set_fault", {"name": "reset", "value": 1}),
    ],
)
def test_a_bad_request_is_an_error_and_changes_nothing(
    sim: SimProcess, op: str, args: dict[str, object]
) -> None:
    before = sim.ok("snapshot")
    reply = sim.call(op, **args)
    assert reply["ok"] is False
    assert isinstance(reply["error"], str)
    assert reply["error"]
    assert sim.ok("snapshot") == before
    # a rejected fault leaves the dashboard behaving normally
    with connect("127.0.0.1", sim.dashboard_port) as sock:
        assert exchange(sock, "RobotMode()") == b"0,{4},RobotMode();"


def test_connection_operations(sim: SimProcess) -> None:
    sim.ok("set_listening", port="feedback", listening=False)
    with pytest.raises(OSError, match=r"."):
        connect("127.0.0.1", sim.feedback_port, timeout_s=0.5)
    sim.ok("set_listening", port="feedback", listening=True)
    with connect("127.0.0.1", sim.feedback_port) as feedback:
        assert len(read_packets(feedback, 2)) == 2
        sim.ok("drop_connections", port="feedback")
        with pytest.raises(ConnectionError, match=r"."):
            read_packets(feedback, 5000, timeout_s=3.0)


def test_received_and_clear_received(sim: SimProcess) -> None:
    assert sim.ok("received") == []
    with connect("127.0.0.1", sim.dashboard_port) as sock:
        exchange(sock, "RobotMode()")
        exchange(sock, "GetAngle()")
    got = sim.ok("received")
    assert [(r["port"], r["connection_id"], r["text"], r["name"]) for r in got] == [
        ("dashboard", 1, "RobotMode()", "robotmode"),
        ("dashboard", 1, "GetAngle()", "getangle"),
    ]
    assert sim.ok("clear_received") is None
    assert sim.ok("received") == []


def test_set_fault_converts_each_kind_of_value(sim: SimProcess) -> None:
    # enum by its string value
    sim.ok("set_fault", name="tcp_mode", value="close_on_connect")
    with connect("127.0.0.1", sim.dashboard_port) as sock:
        assert read_to_eof(sock) == b""
    sim.ok("set_fault", name="tcp_mode", value="none")
    # set as an array
    sim.ok("set_fault", name="silent_commands", value=["RobotMode"])
    with connect("127.0.0.1", sim.dashboard_port) as sock:
        sock.sendall(b"RobotMode()")
        with pytest.raises(TimeoutError, match=r"."):
            read_until(sock, b";", timeout_s=0.3)
        assert exchange(sock, "GetAngle()").startswith(b"0,{")
    # dict with bytes as Latin-1 strings
    sim.ok("set_fault", name="silent_commands", value=[])
    sim.ok("set_fault", name="raw_reply_by_command", value={"robotmode": "oké;"})
    with connect("127.0.0.1", sim.dashboard_port) as sock:
        assert exchange(sock, "RobotMode()") == b"ok\xe9;"
    sim.ok("set_fault", name="raw_reply_by_command", value={})
    # bytes, tuple, float, int-or-null, bool
    sim.ok("set_fault", name="reply_suffix", value="é")
    sim.ok("set_fault", name="reply_suffix", value="")
    sim.ok("set_fault", name="fk_offset_mm", value=[1, 2, 3])
    sim.ok("set_fault", name="reply_delay_s", value=0.01)
    sim.ok("set_fault", name="feedback_stop_after_packets", value=3)
    with connect("127.0.0.1", sim.feedback_port) as sock:
        assert len(read_packets(sock, 3)) == 3
        with pytest.raises(TimeoutError, match=r"."):
            read_packets(sock, 1, timeout_s=0.3)
    sim.ok("set_fault", name="feedback_stop_after_packets", value=None)
    sim.ok("set_fault", name="feedback_silent", value=True)
    with connect("127.0.0.1", sim.feedback_port) as sock, pytest.raises(TimeoutError, match=r"."):
        read_packets(sock, 1, timeout_s=0.3)


def test_reset_faults_restores_every_default(sim: SimProcess) -> None:
    sim.ok("set_fault", name="feedback_silent", value=True)
    sim.ok("set_fault", name="tcp_mode", value="close_on_connect")
    sim.ok("set_fault", name="raw_reply_by_command", value={"robotmode": "x;"})
    sim.ok("reset_faults")
    with connect("127.0.0.1", sim.dashboard_port) as sock:
        assert exchange(sock, "RobotMode()") == b"0,{4},RobotMode();"
    with connect("127.0.0.1", sim.feedback_port) as sock:
        assert len(read_packets(sock, 2)) == 2
