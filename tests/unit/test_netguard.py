"""The network guard of test runs (`tests/netguard.py`)."""

from __future__ import annotations

import os
import socket
import subprocess
import sys
import time
from pathlib import Path

import pytest

from tests import netguard

ROOT = Path(__file__).resolve().parents[2]
# TEST-NET-1 (RFC 5737): never routed. If the guard failed, the connect would hang, not succeed.
UNROUTABLE = "192.0.2.1"


@pytest.fixture(autouse=True)
def _no_guard_log(monkeypatch: pytest.MonkeyPatch) -> None:
    """The refusals provoked here are expected; they must not count in a run's guard log."""
    monkeypatch.delenv(netguard.ENV_LOG, raising=False)


@pytest.mark.parametrize(
    ("host", "local"),
    [
        ("127.0.0.1", True),
        ("127.5.6.7", True),
        ("::1", True),
        ("::ffff:127.0.0.1", True),
        ("localhost", True),
        ("0.0.0.0", True),
        ("192.168.5.11", False),
        (UNROUTABLE, False),
        ("example.com", False),
        ("2001:db8::1", False),
    ],
)
def test_is_local_host(host: str, local: bool) -> None:
    assert netguard.is_local_host(host) is local


def test_connect_to_a_non_loopback_address_is_refused_before_any_packet() -> None:
    started = time.perf_counter()
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        with pytest.raises(netguard.NetworkGuardError, match="NETWORK GUARD"):
            sock.connect((UNROUTABLE, 29999))
        with pytest.raises(netguard.NetworkGuardError):
            sock.connect_ex((UNROUTABLE, 29999))
    with (
        socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sock,
        pytest.raises(netguard.NetworkGuardError),
    ):
        sock.sendto(b"x", (UNROUTABLE, 9))
    with pytest.raises(netguard.NetworkGuardError):
        socket.create_connection((UNROUTABLE, 29999), timeout=5.0)
    with pytest.raises(netguard.NetworkGuardError):
        socket.getaddrinfo("robot.invalid", 29999)
    # A real attempt would wait for a timeout; a refusal by the guard is immediate.
    assert time.perf_counter() - started < 1.0


def test_it_is_not_an_oserror() -> None:
    assert not issubclass(netguard.NetworkGuardError, OSError)


def test_loopback_still_works() -> None:
    with socket.create_server(("127.0.0.1", 0)) as server:
        port = server.getsockname()[1]
        with socket.create_connection(("127.0.0.1", port), timeout=5.0):
            pass


def test_refusals_are_logged_when_a_log_is_set(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    log = tmp_path / "guard.log"
    monkeypatch.setenv(netguard.ENV_LOG, str(log))
    with socket.socket() as sock, pytest.raises(netguard.NetworkGuardError):
        sock.connect((UNROUTABLE, 1))
    assert UNROUTABLE in log.read_text(encoding="utf-8")


def test_the_conftest_prepares_the_environment_of_child_processes() -> None:
    assert os.environ[netguard.ENV_ENABLE] == "1"
    assert str(ROOT / "tests" / "netguard_site") in os.environ["PYTHONPATH"].split(os.pathsep)


def test_a_python_child_process_is_guarded_too() -> None:
    code = (
        "import socket, sys\n"
        "s = socket.socket()\n"
        f"try:\n    s.connect(({UNROUTABLE!r}, 29999))\n"
        "except RuntimeError as error:\n    print(error); sys.exit(0)\n"
        "sys.exit(9)\n"
    )
    started = time.perf_counter()
    done = subprocess.run(
        [sys.executable, "-c", code],
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=30,
        check=False,
    )
    assert done.returncode == 0, done.stdout + done.stderr
    assert "NETWORK GUARD" in done.stdout
    assert time.perf_counter() - started < 10.0
