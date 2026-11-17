"""Shared test helpers: a literal copy of the feedback layout and small raw-socket tools.

The layout table below is transcribed from ``docs/architecture/protocol.md`` section 6.2 and is
deliberately independent of both ``backend.robot`` and ``backend.sim``. Each row is
``(field name, byte offset, struct code, count)``; every other byte of a packet is padding.
"""

from __future__ import annotations

import contextlib
import io
import json
import socket
import struct
import sys
import time
import zipfile
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from backend.tools import preflight

PACKET_SIZE = 1440
TEST_VALUE = 0x0123456789ABCDEF
TEST_VALUE_BYTES = bytes.fromhex("efcdab8967452301")
DEFAULT_JOINTS_DEG = (106.075073, 2.879166, 68.326088, 16.651398, -96.545937, 78.707039)

PACKET_FIELDS: tuple[tuple[str, int, str, int], ...] = (
    ("message_size", 0, "H", 1),
    ("digital_inputs", 8, "Q", 1),
    ("digital_outputs", 16, "Q", 1),
    ("robot_mode", 24, "Q", 1),
    ("timestamp_ms", 32, "Q", 1),
    ("test_value", 48, "Q", 1),
    ("speed_scaling", 64, "d", 1),
    ("v_main", 80, "d", 1),
    ("v_robot", 88, "d", 1),
    ("i_robot", 96, "d", 1),
    ("q_target_deg", 192, "d", 6),
    ("qd_target_deg_s", 240, "d", 6),
    ("qdd_target_deg_s2", 288, "d", 6),
    ("i_target", 336, "d", 6),
    ("m_target", 384, "d", 6),
    ("q_actual_deg", 432, "d", 6),
    ("qd_actual_deg_s", 480, "d", 6),
    ("i_actual", 528, "d", 6),
    ("tcp_sensor_force", 576, "d", 6),
    ("tool_vector_actual", 624, "d", 6),
    ("tcp_speed_actual", 672, "d", 6),
    ("tcp_force_estimated", 720, "d", 6),
    ("tool_vector_target", 768, "d", 6),
    ("tcp_speed_target", 816, "d", 6),
    ("motor_temperatures", 864, "d", 6),
    ("joint_modes", 912, "d", 6),
    ("v_actual", 960, "d", 6),
    ("hand_type", 1008, "b", 4),
    ("user_index", 1012, "B", 1),
    ("tool_index", 1013, "B", 1),
    ("run_queued_cmd", 1014, "B", 1),
    ("pause_cmd_flag", 1015, "B", 1),
    ("velocity_ratio", 1016, "B", 1),
    ("acceleration_ratio", 1017, "B", 1),
    ("jerk_ratio", 1018, "B", 1),
    ("xyz_velocity_ratio", 1019, "B", 1),
    ("r_velocity_ratio", 1020, "B", 1),
    ("xyz_acceleration_ratio", 1021, "B", 1),
    ("r_acceleration_ratio", 1022, "B", 1),
    ("xyz_jerk_ratio", 1023, "B", 1),
    ("r_jerk_ratio", 1024, "B", 1),
    ("brake_status", 1025, "B", 1),
    ("enable_status", 1026, "B", 1),
    ("drag_status", 1027, "B", 1),
    ("running_status", 1028, "B", 1),
    ("error_status", 1029, "B", 1),
    ("jog_status", 1030, "B", 1),
    ("robot_type", 1031, "B", 1),
    ("drag_button_signal", 1032, "B", 1),
    ("enable_button_signal", 1033, "B", 1),
    ("record_button_signal", 1034, "B", 1),
    ("reappear_button_signal", 1035, "B", 1),
    ("jaw_button_signal", 1036, "B", 1),
    ("six_force_online", 1037, "B", 1),
    ("m_actual", 1120, "d", 6),
    ("load_kg", 1168, "d", 1),
    ("center_x_mm", 1176, "d", 1),
    ("center_y_mm", 1184, "d", 1),
    ("center_z_mm", 1192, "d", 1),
    ("user_frame", 1200, "d", 6),
    ("tool_frame", 1248, "d", 6),
    ("trace_index", 1296, "d", 1),
    ("six_force_value", 1304, "d", 6),
    ("target_quaternion", 1352, "d", 4),
    ("actual_quaternion", 1384, "d", 4),
)

Value = float | int | Sequence[float | int]


def pack_packet(values: Mapping[str, Value] | None = None) -> bytes:
    """A valid packet: zero everywhere except the given fields, size and test value."""
    data = bytearray(PACKET_SIZE)
    merged: dict[str, Value] = {"message_size": PACKET_SIZE, "test_value": TEST_VALUE}
    merged.update(values or {})
    for name, offset, code, count in PACKET_FIELDS:
        if name in merged:
            value = merged[name]
            items = (value,) if count == 1 else tuple(value)  # type: ignore[arg-type]
            struct.pack_into(f"<{count}{code}", data, offset, *items)
    return bytes(data)


def unpack_packet(data: bytes) -> dict[str, int | float | tuple[int | float, ...]]:
    """Every field of a packet by name, read at the literal offsets (arrays as tuples)."""
    assert len(data) == PACKET_SIZE
    out: dict[str, int | float | tuple[int | float, ...]] = {}
    for name, offset, code, count in PACKET_FIELDS:
        items = struct.unpack_from(f"<{count}{code}", data, offset)
        out[name] = items[0] if count == 1 else items
    return out


def distinct_values() -> dict[str, Value]:
    """One different value in every field, including a byte above 127 and negative signed bytes."""
    values: dict[str, Value] = {}
    for index, (name, _offset, code, count) in enumerate(PACKET_FIELDS, 1):
        if name == "message_size":
            values[name] = PACKET_SIZE
        elif name == "test_value":
            values[name] = TEST_VALUE
        elif code == "Q":
            values[name] = 1000 * index + 7
        elif code == "H":
            values[name] = 777
        elif code == "b":
            values[name] = (1, -1, -1, 1)
        elif code == "B":
            values[name] = 200 if name == "record_button_signal" else 10 + index
        elif count == 1:
            values[name] = index + 0.25
        else:
            values[name] = tuple(index + 0.01 * k for k in range(count))
    return values


# -- raw sockets -------------------------------------------------------------------------------


def connect(host: str, port: int, timeout_s: float = 2.0) -> socket.socket:
    """A plain TCP connection with a receive timeout."""
    sock = socket.create_connection((host, port), timeout=timeout_s)
    sock.settimeout(timeout_s)
    return sock


def read_until(sock: socket.socket, terminator: bytes = b";", timeout_s: float = 2.0) -> bytes:
    """Read until `terminator` has arrived; the result ends with it. Raises on close or timeout."""
    deadline = time.perf_counter() + timeout_s
    data = b""
    while not data.endswith(terminator):
        remaining = deadline - time.perf_counter()
        if remaining <= 0:
            raise TimeoutError(f"no {terminator!r} after {data!r}")
        sock.settimeout(remaining)
        chunk = sock.recv(65536)
        if not chunk:
            raise ConnectionError(f"closed after {data!r}")
        data += chunk
    return data


def exchange(sock: socket.socket, command: bytes | str, timeout_s: float = 2.0) -> bytes:
    """Send one command and return the reply up to and including its semicolon."""
    sock.sendall(command.encode("ascii") if isinstance(command, str) else command)
    return read_until(sock, b";", timeout_s)


def read_packets(sock: socket.socket, count: int, timeout_s: float = 5.0) -> list[bytes]:
    """Read `count` consecutive 1440-byte packets from an aligned stream."""
    deadline = time.perf_counter() + timeout_s
    buffer = b""
    while len(buffer) < count * PACKET_SIZE:
        remaining = deadline - time.perf_counter()
        if remaining <= 0:
            raise TimeoutError(f"only {len(buffer)} bytes of {count * PACKET_SIZE}")
        sock.settimeout(remaining)
        chunk = sock.recv(65536)
        if not chunk:
            raise ConnectionError("feedback connection closed")
        buffer += chunk
    return [buffer[i * PACKET_SIZE : (i + 1) * PACKET_SIZE] for i in range(count)]


def read_to_eof(sock: socket.socket, timeout_s: float = 2.0) -> bytes:
    """Everything until the peer closes the connection."""
    deadline = time.perf_counter() + timeout_s
    data = b""
    while True:
        remaining = deadline - time.perf_counter()
        if remaining <= 0:
            raise TimeoutError(f"connection still open after {data!r}")
        sock.settimeout(remaining)
        try:
            chunk = sock.recv(65536)
        except ConnectionResetError, ConnectionAbortedError:
            return data
        if not chunk:
            return data
        data += chunk


def connect_refused(host: str, port: int, timeout_s: float = 5.0) -> bool:
    """True if a connection to the port fails because nothing listens there.

    On Windows a connect to a closed port can take about 2 s and surface as a timeout, so a
    timeout counts as a refusal here (CLAUDE.md, Conventions).
    """
    try:
        socket.create_connection((host, port), timeout=timeout_s).close()
    except ConnectionRefusedError, TimeoutError:
        return True
    except OSError as exc:
        return getattr(exc, "winerror", None) in (10060, 10061)
    return False


def wait_until(
    predicate: Callable[[], bool], timeout_s: float = 3.0, what: str = "condition"
) -> None:
    """Poll `predicate` until it is true; used to observe state changed by another thread."""
    deadline = time.perf_counter() + timeout_s
    while not predicate():
        if time.perf_counter() > deadline:
            raise AssertionError(f"timed out waiting for {what}")
        time.sleep(0.002)


# -- running the preflight tool ----------------------------------------------------------------


@dataclass
class PreflightRun:
    """Everything one run of the preflight tool produced."""

    code: int
    stdout: str
    stderr: str
    zip_path: Path | None
    report: dict[str, Any] | None
    members: dict[str, bytes]

    def check(self, check_id: str) -> dict[str, Any]:
        assert self.report is not None, "no report.json"
        for check in self.report["checks"]:
            if check["id"] == check_id:
                return check
        raise AssertionError(f"no check {check_id}")

    def status(self, check_id: str) -> str:
        return str(self.check(check_id)["status"])

    def codes(self, check_id: str) -> dict[str, str]:
        """Finding code -> status for one check."""
        return {f["code"]: f["status"] for f in self.check(check_id)["findings"]}

    def finding(self, check_id: str, code: str) -> dict[str, Any]:
        for finding in self.check(check_id)["findings"]:
            if finding["code"] == code:
                return finding
        raise AssertionError(f"{check_id} has no finding {code}: {self.codes(check_id)}")


def run_main(argv: list[str]) -> tuple[int, str, str]:
    """Call the preflight `main`; an argparse `SystemExit` becomes its exit code."""
    out, err = io.StringIO(), io.StringIO()
    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
        try:
            code = preflight.main(argv)
        except SystemExit as exit_:
            code = int(exit_.code) if isinstance(exit_.code, int) else 1
    return code, out.getvalue(), err.getvalue()


def run_preflight(
    robot: Any,
    out_dir: Path,
    *extra: str,
    capture_seconds: float = 0.5,
    no_notes: bool = True,
) -> PreflightRun:
    """Run the whole tool against a fake robot and load its diagnostics zip."""
    argv = [
        "--host",
        robot.host,
        "--dashboard-port",
        str(robot.dashboard_port),
        "--feedback-port",
        str(robot.feedback_port),
        "--capture-seconds",
        str(capture_seconds),
        "--out",
        str(out_dir),
    ]
    if no_notes:
        argv.append("--no-notes")
    code, out, err = run_main([*argv, *extra])
    zips = sorted(Path(out_dir).glob("preflight-*.zip")) if Path(out_dir).is_dir() else []
    members: dict[str, bytes] = {}
    report = None
    zip_path = zips[-1] if zips else None
    if zip_path is not None:
        with zipfile.ZipFile(zip_path) as archive:
            members = {name: archive.read(name) for name in archive.namelist()}
        if "report.json" in members:
            report = json.loads(members["report.json"].decode("utf-8"))
    return PreflightRun(code, out, err, zip_path, report, members)


def check_reported_pid(reported: object, popen_pid: int) -> None:
    """The pid a child program reports about itself.

    On Windows a virtual environment's `python.exe` is a launcher that starts the real
    interpreter as its own child, so the pid the program reports is not `Popen.pid`. There the
    value is only checked to be a positive integer (the listening ports it reports are proof that
    its process is alive); elsewhere it must be exactly `Popen.pid`.
    """
    assert isinstance(reported, int)
    assert not isinstance(reported, bool)
    assert reported > 0
    if sys.platform != "win32":
        assert reported == popen_pid
