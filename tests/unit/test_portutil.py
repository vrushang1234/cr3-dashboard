"""`tests/portutil.py`: the one allocator of ports for tests that hand a port to another process
(ruling 199(c), (d)). The main test starts eight processes that reserve 200 ports each at the same
time; it fails every time when the exclusive create of the claim file is removed."""

from __future__ import annotations

import json
import os
import socket
import subprocess
import sys
import time
from pathlib import Path

import pytest

from tests import portutil
from tests.portutil import free_port, free_ports, release_port

ROOT = Path(__file__).resolve().parents[2]
PROCESSES = 8
PORTS_EACH = 200


@pytest.fixture(autouse=True)
def claims(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """Every test of this file has claim files of its own (the claim folder is overridable)."""
    folder = tmp_path / "claims"
    monkeypatch.setenv(portutil.CLAIM_DIR_ENV, str(folder))
    return folder


def start_scan_at(monkeypatch: pytest.MonkeyPatch, port: int) -> None:
    """Make the next scan begin at `port`."""
    monkeypatch.setattr(portutil.random, "randrange", lambda _size: port - portutil.PORT_FIRST)


def test_a_port_lies_in_the_fixed_range_below_every_operating_system_range() -> None:
    first, last = portutil.usable_range()
    assert (portutil.PORT_FIRST, portutil.PORT_LAST) == (20000, 29999)
    assert portutil.PORT_LAST < 32768  # the Linux default for bind to 0 and outgoing connections
    assert portutil.PORT_LAST < 49152  # Windows and macOS
    ports = free_ports(50)
    assert all(first <= p <= last for p in ports)
    ephemeral = portutil.os_ephemeral_range()
    if ephemeral is not None:
        assert all(not ephemeral[0] <= p <= ephemeral[1] for p in ports)


def test_a_range_the_system_reaches_into_is_stayed_out_of(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(portutil, "os_ephemeral_range", lambda: (22000, 60999))
    assert portutil.usable_range() == (20000, 21999)
    monkeypatch.setattr(portutil, "os_ephemeral_range", lambda: (1024, 60999))
    with pytest.raises(RuntimeError, match="leaves no port"):
        portutil.usable_range()


def test_a_port_is_free_to_bind_when_it_is_handed_out_and_distinct() -> None:
    ports = free_ports(20)
    assert len(set(ports)) == 20
    for port in ports:
        with socket.socket() as probe:
            probe.bind(("127.0.0.1", port))


def test_a_port_something_foreign_holds_is_skipped(monkeypatch: pytest.MonkeyPatch) -> None:
    taken = free_port()
    release_port(taken)
    held = socket.socket()
    held.bind(("127.0.0.1", taken))
    held.listen(1)
    try:
        start_scan_at(monkeypatch, taken)  # the scan meets the held port first
        got = free_port()
        assert got == taken + 1
        assert not (portutil.claim_dir() / str(taken)).exists(), "a skipped port keeps no claim"
    finally:
        held.close()


def test_a_released_port_can_be_handed_out_again(monkeypatch: pytest.MonkeyPatch) -> None:
    port = free_port()
    assert (portutil.claim_dir() / str(port)).is_file()
    start_scan_at(monkeypatch, port)
    assert free_port() == port + 1  # claimed: skipped
    release_port(port)
    release_port(port)  # a second release is harmless
    assert not (portutil.claim_dir() / str(port)).exists()
    start_scan_at(monkeypatch, port)
    assert free_port() == port


def test_a_release_never_removes_the_claim_of_another_process() -> None:
    port = free_port()
    path = portutil.claim_dir() / str(port)
    path.write_text(f"{os.getpid() + 1} -\n", encoding="utf-8")  # another claimant took it over
    release_port(port)
    assert path.is_file()


def _dead_pid() -> int:
    child = subprocess.Popen([sys.executable, "-c", "pass"])
    child.wait()
    return child.pid


def test_a_claim_of_a_dead_process_is_reclaimed(monkeypatch: pytest.MonkeyPatch) -> None:
    port = portutil.PORT_FIRST + 123
    path = portutil.claim_dir() / str(port)
    path.write_text(f"{_dead_pid()} 12345\n", encoding="utf-8")
    assert portutil.claim_is_stale(path)
    start_scan_at(monkeypatch, port)
    assert free_port() == port
    assert path.read_text(encoding="utf-8").startswith(f"{os.getpid()} ")


def test_a_claim_of_a_live_process_is_not_reclaimed(monkeypatch: pytest.MonkeyPatch) -> None:
    port = portutil.PORT_FIRST + 321
    path = portutil.claim_dir() / str(port)
    token = portutil._start_token(os.getppid()) or "-"
    path.write_text(f"{os.getppid()} {token}\n", encoding="utf-8")
    assert not portutil.claim_is_stale(path)
    start_scan_at(monkeypatch, port)
    assert free_port() == port + 1


@pytest.mark.skipif(not sys.platform.startswith("linux"), reason="reads /proc for a start time")
def test_a_claim_whose_pid_was_reused_by_another_process_is_stale() -> None:
    path = portutil.claim_dir() / str(portutil.PORT_FIRST + 5)
    path.write_text(f"{os.getpid()} 1\n", encoding="utf-8")  # a live pid, another start time
    assert portutil.claim_is_stale(path)


def test_an_unreadable_claim_is_stale_only_when_it_is_old() -> None:
    path = portutil.claim_dir() / str(portutil.PORT_FIRST + 9)
    path.write_text("", encoding="utf-8")  # being written, or damaged
    assert not portutil.claim_is_stale(path)
    old = time.time() - portutil.UNREADABLE_CLAIM_AGE_S - 5
    os.utime(path, (old, old))
    assert portutil.claim_is_stale(path)


def test_a_stale_claim_under_another_reclaimer_is_left_alone() -> None:
    port = portutil.PORT_FIRST + 77
    folder = portutil.claim_dir()
    path = folder / str(port)
    text = f"{_dead_pid()} 1\n"
    path.write_text(text, encoding="utf-8")
    (folder / f"{port}.reclaim").write_text("", encoding="utf-8")  # a reclaimer is at work
    assert not portutil._try_claim(port, folder)
    assert path.read_text(encoding="utf-8") == text


CHILD = """
import json, sys, time
from tests.portutil import free_ports
go_at, count = float(sys.argv[1]), int(sys.argv[2])
while time.time() < go_at:
    time.sleep(0.001)
print(json.dumps(free_ports(count)), flush=True)
sys.stdin.read()  # the claims stand until the parent closes this
"""


def _reserve_in_processes(folder: Path) -> list[int]:
    env = {**os.environ, portutil.CLAIM_DIR_ENV: str(folder), "PYTHONPATH": str(ROOT)}
    go_at = time.time() + 3.0  # wall clock: shared with the children
    children = [
        subprocess.Popen(
            [sys.executable, "-c", CHILD, str(go_at), str(PORTS_EACH)],
            cwd=ROOT,
            env=env,
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            text=True,
            encoding="utf-8",
        )
        for _ in range(PROCESSES)
    ]
    handed: list[int] = []
    try:
        for child in children:
            assert child.stdout is not None
            line = child.stdout.readline()
            assert line, "a child printed nothing"
            handed += json.loads(line)
    finally:
        for child in children:
            if child.stdin is not None:
                child.stdin.close()
        for child in children:
            child.wait(timeout=60)
            if child.stdout is not None:
                child.stdout.close()
    return handed


def test_processes_that_reserve_at_the_same_time_are_handed_no_port_twice(claims: Path) -> None:
    handed = _reserve_in_processes(claims)
    assert len(handed) == PROCESSES * PORTS_EACH
    duplicates = sorted({p for p in handed if handed.count(p) > 1})
    assert not duplicates, f"{len(duplicates)} ports handed out twice, e.g. {duplicates[:5]}"
    left = [p.name for p in claims.iterdir() if not p.name.endswith(".reclaim")]
    assert not left, f"the claims of the ended processes are released: {left[:5]}"
