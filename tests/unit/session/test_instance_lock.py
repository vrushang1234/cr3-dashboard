"""T2.3 criteria 3 and 4: file locks and the single-instance locks, with real child processes."""

from __future__ import annotations

import json
import logging
import sys
import time
from pathlib import Path

import pytest

from backend.core.platform_support import FileLock, user_state_dir
from backend.session.instance_lock import InstanceLocks, ServerInfo, running_server
from tests.childproc import hold_file_lock, hold_instance
from tests.support import wait_until


@pytest.fixture(autouse=True)
def _redirect_robot_lock(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """Nothing here may touch the real user state directory."""
    path = tmp_path / "robot-lock-dir" / "robot.lock"
    monkeypatch.setenv("CR3_ROBOT_LOCK_PATH", str(path))
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "xdg"))
    return path


# -- FileLock -------------------------------------------------------------------------------------


def test_a_second_process_cannot_hold_the_lock_and_never_waits(tmp_path: Path) -> None:
    path = tmp_path / "x.lock"
    child = hold_file_lock(path)
    try:
        assert child.status == "held"
        lock = FileLock(path)
        started = time.perf_counter()
        assert lock.acquire() is False
        assert time.perf_counter() - started < 1.0
        assert lock.held is False
        other = hold_file_lock(path)
        try:
            assert other.status == "busy"
        finally:
            other.finish()
    finally:
        child.finish()


def test_killing_the_holder_frees_the_lock(tmp_path: Path) -> None:
    path = tmp_path / "x.lock"
    child = hold_file_lock(path)
    assert child.status == "held"
    lock = FileLock(path)
    assert lock.acquire() is False
    child.kill()
    # On Windows the child is the launcher's child: killing the launcher closes the pipe the real
    # interpreter reads, and it then exits and releases the lock a moment later.
    wait_until(lock.acquire, 10.0, "the killed holder's lock to become free")
    assert lock.held is True
    lock.release()
    assert lock.held is False


def test_a_released_lock_can_be_taken_by_a_child(tmp_path: Path) -> None:
    path = tmp_path / "sub" / "x.lock"
    path.parent.mkdir()
    lock = FileLock(path)
    assert lock.acquire() is True
    assert lock.path == path
    child = hold_file_lock(path)
    try:
        assert child.status == "busy"  # we hold it
    finally:
        child.finish()
    lock.release()
    again = hold_file_lock(path)
    try:
        assert again.status == "held"
    finally:
        again.finish()


def test_release_is_safe_to_repeat(tmp_path: Path) -> None:
    lock = FileLock(tmp_path / "x.lock")
    lock.release()  # never acquired
    assert lock.acquire()
    lock.release()
    lock.release()
    assert not lock.held


@pytest.mark.skipif(sys.platform == "win32", reason="XDG paths are used off Windows")
def test_user_state_dir_off_windows(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state-home"))
    assert user_state_dir() == tmp_path / "state-home"
    monkeypatch.delenv("XDG_STATE_HOME")
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    assert user_state_dir() == tmp_path / "home" / ".local" / "state"


# -- InstanceLocks --------------------------------------------------------------------------------


def info(port: int = 8000, pid: int = 4242) -> ServerInfo:
    return ServerInfo(
        pid=pid,
        host="127.0.0.1",
        port=port,
        sim=False,
        server_version="0.1.0",
        instance_id="b0c4aa",
        started_utc="2026-11-17T18:15:00Z",
    )


def test_acquire_returns_none_on_success_and_server_json_is_written_and_removed(
    tmp_path: Path,
) -> None:
    data_dir = tmp_path / "data"
    locks = InstanceLocks(data_dir, need_robot_lock=False)
    assert locks.acquire() is None
    locks.write_info(info())
    path = data_dir / "state" / "server.json"
    document = json.loads(path.read_text(encoding="utf-8"))
    assert (
        document == {"format_version": 1, **json.loads(json.dumps(info().to_json()))}
        or document == info().to_json()
    )
    for key in (
        "format_version",
        "pid",
        "host",
        "port",
        "sim",
        "server_version",
        "instance_id",
        "started_utc",
    ):
        assert key in document
    assert document["pid"] == 4242
    assert document["port"] == 8000
    assert "token" not in json.dumps(document).lower()
    assert (data_dir / "state" / "server.lock").exists()
    locks.release()
    assert not path.exists()


def test_a_second_process_on_the_same_data_dir_gets_the_holders_info(tmp_path: Path) -> None:
    data_dir = tmp_path / "data"
    child = hold_instance(data_dir, need_robot_lock=False, pid=777, port=8123)
    try:
        assert child.status == "held"
        locks = InstanceLocks(data_dir, need_robot_lock=False)
        holder = locks.acquire()
        assert isinstance(holder, ServerInfo)
        assert (holder.pid, holder.port, holder.instance_id) == (777, 8123, "child-instance")
        assert running_server(data_dir) == holder
    finally:
        child.kill()
    # the crash left server.json behind; the lock decides, so a new server can start (on Windows
    # the real interpreter ends a moment after its launcher, so wait for the lock with a deadline)
    wait_until(lambda: running_server(data_dir) is None, 10.0, "the holder to be gone")
    locks = InstanceLocks(data_dir, need_robot_lock=False)
    wait_until(lambda: locks.acquire() is None, 10.0, "the instance lock")
    locks.release()


def test_running_server_takes_and_frees_the_lock(tmp_path: Path) -> None:
    data_dir = tmp_path / "data"
    assert running_server(data_dir) is None
    assert running_server(data_dir) is None
    locks = InstanceLocks(data_dir, need_robot_lock=False)
    assert locks.acquire() is None  # the probe did not leave it held
    locks.release()


def test_the_robot_lock_is_taken_only_when_asked(
    tmp_path: Path,
    _redirect_robot_lock: Path,  # noqa: PT019
) -> None:
    holder = hold_file_lock(_redirect_robot_lock)
    try:
        assert holder.status == "held"
        without = InstanceLocks(tmp_path / "d1", need_robot_lock=False)
        assert without.acquire() is None  # a robot is not involved: the robot lock is not needed
        without.release()
        wanting = InstanceLocks(tmp_path / "d2", need_robot_lock=True)
        result = wanting.acquire()
        assert isinstance(result, ServerInfo)  # the robot lock is taken by someone else
    finally:
        holder.finish()
    again = InstanceLocks(tmp_path / "d2", need_robot_lock=True)
    assert again.acquire() is None
    again.release()


def test_a_failed_robot_lock_does_not_leave_the_checkout_lock_held(
    tmp_path: Path,
    _redirect_robot_lock: Path,  # noqa: PT019
) -> None:
    holder = hold_file_lock(_redirect_robot_lock)
    try:
        locks = InstanceLocks(tmp_path / "d", need_robot_lock=True)
        assert locks.acquire() is not None
    finally:
        holder.finish()
    probe = hold_instance(tmp_path / "d", need_robot_lock=False)
    try:
        assert probe.status == "held"  # the checkout lock was free
    finally:
        probe.finish()


def test_the_robot_lock_is_shared_between_data_directories(tmp_path: Path) -> None:
    first = hold_instance(tmp_path / "a", need_robot_lock=True, port=8001)
    try:
        assert first.status == "held"
        second = InstanceLocks(tmp_path / "b", need_robot_lock=True)
        assert (
            second.acquire() is not None
        )  # two servers on one machine cannot both connect to a robot
        third = InstanceLocks(tmp_path / "c", need_robot_lock=False)
        assert third.acquire() is None  # simulated servers do not compete for it
        third.release()
    finally:
        first.kill()


def test_the_environment_variable_redirects_the_robot_lock_and_warns(
    tmp_path: Path,
    _redirect_robot_lock: Path,  # noqa: PT019
    caplog: pytest.LogCaptureFixture,
) -> None:
    with caplog.at_level(logging.DEBUG):
        locks = InstanceLocks(tmp_path / "d", need_robot_lock=True)
        assert locks.acquire() is None
    warnings = [r for r in caplog.records if r.levelno == logging.WARNING]
    assert any("CR3_ROBOT_LOCK_PATH" in r.getMessage() for r in warnings), caplog.text
    assert _redirect_robot_lock.exists()
    locks.release()


def test_without_the_variable_the_lock_goes_to_the_user_state_dir(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    if sys.platform == "win32":
        pytest.skip("uses XDG_STATE_HOME")
    monkeypatch.delenv("CR3_ROBOT_LOCK_PATH")
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "xdg2"))
    with caplog.at_level(logging.DEBUG):
        locks = InstanceLocks(tmp_path / "d", need_robot_lock=True)
        assert locks.acquire() is None
    assert (tmp_path / "xdg2" / "cr3-dashboard" / "robot.lock").exists()
    assert not [r for r in caplog.records if "CR3_ROBOT_LOCK_PATH" in r.getMessage()]
    locks.release()


def test_release_twice_and_before_acquire_are_harmless(tmp_path: Path) -> None:
    locks = InstanceLocks(tmp_path / "d", need_robot_lock=False)
    locks.release()
    assert locks.acquire() is None
    locks.release()
    locks.release()


def test_server_info_json_round_trip() -> None:
    document = info().to_json()
    assert document["pid"] == 4242
    assert document["sim"] is False
    assert json.loads(json.dumps(document)) == document
