"""WP14 (`M7-hardening.md` 11.3): the fake robot's three ports opened and closed 200 times.

Connections to 127.0.0.1 take another path on Windows than on Linux (and every test runs under the
network guard, `tests/netguard.py`). In each of 200 rounds a fake robot is started, a client
connects to each of its three ports, the fake robot must show the connection (the accept), the
client closes it, the fake robot must show it closed (the close), and the fake robot is stopped.
Recorded: the longest accept, the longest close, the longest start and the longest stop. None may
exceed 1.0 s. Runs on Linux too; no Windows-only line.
"""

from __future__ import annotations

import socket
import time

import pytest

from backend.sim import FakeRobot
from tests.windows.probeutil import Probe

pytestmark = pytest.mark.serial  # b: measures durations and reports them

ROUNDS = 200
LIMIT_S = 1.0
PORTS = ("dashboard", "motion", "feedback")


def _wait_open(robot: FakeRobot, port: str, count: int) -> float:
    begin = time.perf_counter()
    while robot.snapshot().connections_open[port] != count:
        if time.perf_counter() - begin > 5.0:
            raise AssertionError(f"the {port} port never showed {count} open connection(s)")
        time.sleep(0.0005)
    return time.perf_counter() - begin


def test_the_three_ports_open_and_close_200_times(probe: Probe) -> None:
    accept_s = close_s = start_s = stop_s = 0.0
    for _ in range(ROUNDS):
        robot = FakeRobot()
        begin = time.perf_counter()
        robot.start()
        start_s = max(start_s, time.perf_counter() - begin)
        try:
            ports = {
                "dashboard": robot.dashboard_port,
                "motion": robot.motion_port,
                "feedback": robot.feedback_port,
            }
            for name in PORTS:
                begin = time.perf_counter()
                client = socket.create_connection(("127.0.0.1", ports[name]), timeout=5.0)
                _wait_open(robot, name, 1)
                accept_s = max(accept_s, time.perf_counter() - begin)  # connect to shown
                begin = time.perf_counter()
                client.close()
                close_s = max(close_s, _wait_open(robot, name, 0))
        finally:
            begin = time.perf_counter()
            robot.stop()
            stop_s = max(stop_s, time.perf_counter() - begin)
    probe.record("longest_accept_s", round(accept_s, 4))
    probe.record("longest_close_s", round(close_s, 4))
    probe.record("longest_start_s", round(start_s, 4))
    probe.record("longest_stop_s", round(stop_s, 4))
    assert max(accept_s, close_s) <= LIMIT_S, (accept_s, close_s)
    assert max(start_s, stop_s) <= LIMIT_S, (start_s, stop_s)
