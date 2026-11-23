"""T1.2b criterion 12: ``python -m backend.sim`` prints one JSON line and serves until stopped."""

import json
import signal
import socket
import subprocess
import sys
from pathlib import Path

import pytest

from tests.support import check_reported_pid, connect, exchange, read_packets

REPO_ROOT = Path(__file__).resolve().parents[3]

pytestmark = pytest.mark.serial  # d: stops the simulator process with SIGINT


def free_ports(count: int) -> list[int]:
    socks = [socket.socket() for _ in range(count)]
    try:
        for sock in socks:
            sock.bind(("127.0.0.1", 0))
        return [sock.getsockname()[1] for sock in socks]
    finally:
        for sock in socks:
            sock.close()


def test_standalone_prints_one_json_line_and_serves() -> None:
    dashboard, motion, feedback = free_ports(3)
    proc = subprocess.Popen(
        [
            sys.executable,
            "-m",
            "backend.sim",
            "--dashboard-port",
            str(dashboard),
            "--motion-port",
            str(motion),
            "--feedback-port",
            str(feedback),
        ],
        cwd=REPO_ROOT,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        encoding="utf-8",
    )
    try:
        assert proc.stdout is not None
        line = proc.stdout.readline()
        assert line.endswith("\n")
        hello = json.loads(line)
        check_reported_pid(hello.pop("pid"), proc.pid)
        assert hello == {
            "host": "127.0.0.1",
            "dashboard_port": dashboard,
            "motion_port": motion,
            "feedback_port": feedback,
        }
        with connect("127.0.0.1", dashboard) as sock:
            assert exchange(sock, "RobotMode()") == b"0,{4},RobotMode();"
        with connect("127.0.0.1", feedback) as sock:
            assert len(read_packets(sock, 5)) == 5
        assert proc.poll() is None  # still running: it serves until interrupted
    finally:
        if sys.platform == "win32":
            proc.terminate()
        else:
            proc.send_signal(signal.SIGINT)
        try:
            out, err = proc.communicate(timeout=10)
        except subprocess.TimeoutExpired:
            proc.kill()
            out, err = proc.communicate()
            pytest.fail("the standalone fake robot did not stop on interrupt")
    assert out == ""  # exactly one line on standard output, and it was read above
    if sys.platform != "win32":
        assert proc.returncode == 0
        assert "Traceback" not in err
