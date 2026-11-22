"""WP8 (`M7-hardening.md` 11.3): connecting to a closed port.

On Windows a connection to a closed port can take about 2 s and end as a timeout instead of a
refusal (`CLAUDE.md`). Measured here, on Windows and on Linux:

1. five connections to a closed port on 127.0.0.1: the seconds and the outcome of each;
2. a core whose robot is not there: the dashboard link's reason and message after its first
   attempts (they must be one of `core.md` 4.2's three connect-failure texts);
3. the fake robot then appears on those ports: the seconds until the dashboard link is up. The
   limit is the retry schedule's longest wait (2.0 s) plus 2.5 s.

No Windows-only line: the outcome is recorded as `refused` or `timeout` whichever the system gives
(a connection attempt here is cut off at 5 s).
"""

from __future__ import annotations

import socket
import time
from types import SimpleNamespace

import pytest

from backend.core.snapshot import link_message
from backend.sim import FakeRobotConfig
from tests.conftest import CoreFactory, FakeRobotFactory
from tests.serverutil import free_port
from tests.support import wait_until
from tests.windows.probeutil import Probe

pytestmark = pytest.mark.serial  # b: measures a duration and reports it

CONNECT_REASONS = ("refused", "timeout", "unreachable")
RETRY_LONGEST_WAIT_S = 2.0
EXTRA_S = 2.5


def _try(port: int) -> tuple[float, str]:
    begin = time.perf_counter()
    try:
        with socket.create_connection(("127.0.0.1", port), timeout=5.0):
            outcome = "connected"
    except ConnectionRefusedError:
        outcome = "refused"
    except TimeoutError:
        outcome = "timeout"
    except OSError as exc:
        outcome = f"error {exc.errno}"
    return time.perf_counter() - begin, outcome


def test_five_connections_to_a_closed_port(probe: Probe) -> None:
    port = free_port()
    outcomes = []
    for index in range(1, 6):
        seconds, outcome = _try(port)
        probe.record(f"closed_port_{index}_s", round(seconds, 4))
        probe.record(f"closed_port_{index}_outcome", outcome)
        outcomes.append(outcome)
    assert all(o in ("refused", "timeout") for o in outcomes), outcomes


def test_a_robot_that_is_not_there_and_then_appears(
    core_factory: CoreFactory, fake_robot_factory: FakeRobotFactory, probe: Probe
) -> None:
    ports = SimpleNamespace(
        dashboard_port=free_port(), motion_port=free_port(), feedback_port=free_port()
    )
    rig = core_factory(fake=ports)  # type: ignore[arg-type]
    wait_until(lambda: rig.core.snapshot().dashboard.reason in CONNECT_REASONS, 10.0, "a failure")
    snapshot = rig.core.snapshot()
    reason = snapshot.dashboard.reason
    expected = link_message(reason, host="127.0.0.1", port=ports.dashboard_port)
    probe.record("link_reason", str(reason))
    probe.record("link_message", snapshot.message)
    probe.record("dashboard_attempts_count", snapshot.dashboard.attempts)
    assert expected in snapshot.message or snapshot.message == expected, snapshot.message

    begin = time.perf_counter()
    fake_robot_factory(
        FakeRobotConfig(
            dashboard_port=ports.dashboard_port,
            motion_port=ports.motion_port,
            feedback_port=ports.feedback_port,
            time_scale=20.0,
        )
    )
    wait_until(
        lambda: rig.core.snapshot().dashboard.state.value == "up",
        RETRY_LONGEST_WAIT_S + EXTRA_S + 3.0,
        "the dashboard link",
    )
    seconds = time.perf_counter() - begin
    probe.record("first_connection_after_the_robot_appears_s", round(seconds, 3))
    assert seconds <= RETRY_LONGEST_WAIT_S + EXTRA_S, seconds
