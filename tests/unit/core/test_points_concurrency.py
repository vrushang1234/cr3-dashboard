"""T6.22 tests: the points store reads without a lock (ruling 129(b), M6 section 4).

`list` and `get` return one immutable snapshot and never wait for a write; a write is held open by
making the store's write step block on an event the test controls (no sleeps; the only timing
bound is 0.1 s, far above a read and far below a held write, which here lasts until the test lets
it go). Every thread is joined by the test.
"""

from __future__ import annotations

import dataclasses
import threading
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest

import backend.core.points as points_module
from backend.core.errors import StorageError
from backend.core.events import EventBus
from backend.core.points import PointCapture, PointError, PointStore, StoredPoint, points_path

ROBOT = "cr3"
HOST = "192.168.5.11"
JOINTS = (106.0751, 2.8792, 68.3261, 16.6514, -96.5459, 78.7070)
POSE = (209.4410, -304.9003, 382.4431, -172.8071, 0.7216, 117.3231)
ZEROS = (0.0,) * 6
WAIT_S = 20.0  # a safety net so that a broken test fails instead of hanging; never a pacing

READ_BOUND_S = 0.1  # "within a millisecond or so" with room for a loaded machine


def capture(joints: tuple[float, ...] = JOINTS) -> PointCapture:
    return PointCapture(
        joints_deg=joints,  # type: ignore[arg-type]
        pose=POSE,
        user_index=0,
        tool_index=0,
        user_frame=ZEROS,
        tool_frame=ZEROS,
    )


class HeldWrite:
    """Makes the store's write step block until `release()`; counts how many writes are inside it
    at once. `fail=True` makes a released write raise `StorageError` instead of writing."""

    def __init__(self, monkeypatch: pytest.MonkeyPatch, *, hold_first_only: bool = True) -> None:
        self.entered = threading.Event()
        self._release = threading.Event()
        self._real = points_module.write_versioned
        self._lock = threading.Lock()
        self._calls = 0
        self.inside = 0
        self.max_inside = 0
        self.fail = False
        self._hold_first_only = hold_first_only
        monkeypatch.setattr(points_module, "write_versioned", self._write)

    def _write(self, *args: Any, **kwargs: Any) -> Any:
        with self._lock:
            self._calls += 1
            hold = self._calls == 1 or not self._hold_first_only
            self.inside += 1
            self.max_inside = max(self.max_inside, self.inside)
        try:
            if hold:
                self.entered.set()
                assert self._release.wait(WAIT_S), "the test never released the write"
            if self.fail:
                raise StorageError("the disk is on fire", Path(args[0]))
            return self._real(*args, **kwargs)
        finally:
            with self._lock:
                self.inside -= 1

    def release(self) -> None:
        self._release.set()


class Worker:
    """A thread that runs `call` and keeps its result or its exception."""

    def __init__(self, call: Callable[[], Any]) -> None:
        self.result: Any = None
        self.error: BaseException | None = None
        self._call = call
        self._thread = threading.Thread(target=self._run)

    def _run(self) -> None:
        try:
            self.result = self._call()
        except BaseException as exc:  # noqa: BLE001
            self.error = exc

    def start(self) -> Worker:
        self._thread.start()
        return self

    def join(self) -> Worker:
        self._thread.join(WAIT_S)
        assert not self._thread.is_alive(), "a worker thread did not finish"
        return self


@pytest.fixture
def store(tmp_path: Path) -> PointStore:
    s = PointStore(points_path(tmp_path, simulated=False), events=EventBus())
    s.create(ROBOT, HOST, "alpha", capture())
    s.create(ROBOT, HOST, "beta", capture())
    return s


def names(store: PointStore) -> list[str]:
    return [p.name for p in store.list(ROBOT, HOST)]


OPERATIONS: dict[str, Callable[[PointStore, str], Any]] = {
    "create": lambda s, _first_id: s.create(ROBOT, HOST, "gamma", capture()),
    "rename": lambda s, first_id: s.update(ROBOT, HOST, first_id, name="renamed"),
    "reteach": lambda s, first_id: s.update(
        ROBOT, HOST, first_id, capture=capture((1.0, 2.0, 3.0, 4.0, 5.0, 6.0))
    ),
    "delete": lambda s, first_id: s.delete(ROBOT, HOST, first_id),
}


# -- a read never waits for a write ---------------------------------------------------------------


@pytest.mark.parametrize("operation", sorted(OPERATIONS))
def test_list_and_get_return_at_once_while_a_write_is_held_open(
    store: PointStore, monkeypatch: pytest.MonkeyPatch, operation: str
) -> None:
    first = store.list(ROBOT, HOST)[0]
    held = HeldWrite(monkeypatch)
    writer = Worker(lambda: OPERATIONS[operation](store, first.point_id)).start()
    try:
        assert held.entered.wait(WAIT_S), "the write never started"
        for _ in range(50):
            began = time.perf_counter()
            listed = store.list(ROBOT, HOST)
            got = store.get(ROBOT, HOST, first.point_id)
            took_s = time.perf_counter() - began
            assert took_s < READ_BOUND_S, f"a read waited {took_s:.4f} s for the write"
            assert [p.name for p in listed] == ["alpha", "beta"]  # the old entries
            assert got == first
        assert writer.error is None
        assert writer._thread.is_alive()  # still held
    finally:
        held.release()
        writer.join()
    assert writer.error is None


def test_a_read_that_misses_raises_not_found_at_once_during_a_held_write(
    store: PointStore, monkeypatch: pytest.MonkeyPatch
) -> None:
    held = HeldWrite(monkeypatch)
    writer = Worker(lambda: store.create(ROBOT, HOST, "gamma", capture())).start()
    try:
        assert held.entered.wait(WAIT_S)
        began = time.perf_counter()
        with pytest.raises(PointError) as raised:
            store.get(ROBOT, HOST, "no-such-id")
        assert time.perf_counter() - began < READ_BOUND_S
        assert raised.value.code == "not_found"
    finally:
        held.release()
        writer.join()


# -- readers see the whole old entries or the whole new ones, never a mixture ---------------------


@pytest.mark.parametrize("operation", sorted(OPERATIONS))
def test_every_snapshot_is_the_complete_old_entries_or_the_complete_new_ones(
    store: PointStore, monkeypatch: pytest.MonkeyPatch, operation: str
) -> None:
    first = store.list(ROBOT, HOST)[0]
    old = store.list(ROBOT, HOST)
    held = HeldWrite(monkeypatch)
    released = threading.Event()  # set just before the write is let go
    stop = threading.Event()
    readers = 8
    seen_while_held = [threading.Event() for _ in range(readers)]
    snapshots: list[list[tuple[bool, tuple[StoredPoint, ...]]]] = [[] for _ in range(readers)]

    def read(n: int) -> None:
        while True:
            after_release = released.is_set()
            during = held.entered.is_set() and not after_release
            snap = store.list(ROBOT, HOST)
            snapshots[n].append((after_release, snap))
            if during:
                seen_while_held[n].set()
            if stop.is_set():
                return
            time.sleep(0)  # yield the interpreter

    threads = [threading.Thread(target=read, args=(n,)) for n in range(readers)]
    for t in threads:
        t.start()
    writer = Worker(lambda: OPERATIONS[operation](store, first.point_id)).start()
    try:
        assert held.entered.wait(WAIT_S), "the write never started"
        for flag in seen_while_held:
            assert flag.wait(WAIT_S), "a reader never read during the held write"
    finally:
        released.set()
        held.release()
        writer.join()
        stop.set()
        for t in threads:
            t.join(WAIT_S)
            assert not t.is_alive()
    assert writer.error is None, writer.error
    new = store.list(ROBOT, HOST)
    assert new != old
    for per_reader in snapshots:
        assert per_reader
        for after_release, snap in per_reader:
            assert snap in (old, new), "a snapshot that is neither the old nor the new"
            if not after_release:
                assert snap == old, "the new entries were visible before the write was done"
        assert per_reader[-1][1] == new  # the last read, after everything, is the new entries


@pytest.mark.parametrize("operation", sorted(OPERATIONS))
def test_a_write_that_fails_leaves_readers_exactly_the_old_entries(
    store: PointStore, monkeypatch: pytest.MonkeyPatch, tmp_path: Path, operation: str
) -> None:
    first = store.list(ROBOT, HOST)[0]
    old = store.list(ROBOT, HOST)
    file_before = (tmp_path / "points.json").read_bytes()
    held = HeldWrite(monkeypatch)
    held.fail = True
    writer = Worker(lambda: OPERATIONS[operation](store, first.point_id)).start()
    try:
        assert held.entered.wait(WAIT_S)
        assert store.list(ROBOT, HOST) == old
    finally:
        held.release()
        writer.join()
    assert isinstance(writer.error, StorageError)
    assert store.list(ROBOT, HOST) == old
    assert store.get(ROBOT, HOST, first.point_id) == first
    assert (tmp_path / "points.json").read_bytes() == file_before
    monkeypatch.undo()
    store.create(ROBOT, HOST, "after the failure", capture())  # the store still works
    assert names(store) == ["alpha", "beta", "after the failure"]


# -- writers are serialised -----------------------------------------------------------------------


def test_two_writers_at_once_are_serialised_and_both_results_are_stored(
    store: PointStore, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    held = HeldWrite(monkeypatch)
    one = Worker(lambda: store.create(ROBOT, HOST, "one", capture())).start()
    try:
        assert held.entered.wait(WAIT_S)
        two = Worker(lambda: store.create(ROBOT, HOST, "two", capture())).start()
    finally:
        held.release()
    one.join()
    two.join()
    assert one.error is None
    assert two.error is None
    assert held.max_inside == 1, "two writes were inside the write step at once"
    assert sorted(names(store)) == ["alpha", "beta", "one", "two"]
    reloaded = PointStore(points_path(tmp_path, simulated=False), events=EventBus())
    assert sorted(p.name for p in reloaded.list(ROBOT, HOST)) == ["alpha", "beta", "one", "two"]
    assert {p.name: p.revision for p in store.list(ROBOT, HOST)}["one"] == 1


def test_two_writers_of_one_name_make_one_point_and_one_taken(
    store: PointStore, monkeypatch: pytest.MonkeyPatch
) -> None:
    held = HeldWrite(monkeypatch)
    one = Worker(lambda: store.create(ROBOT, HOST, "same", capture())).start()
    try:
        assert held.entered.wait(WAIT_S)
        two = Worker(lambda: store.create(ROBOT, HOST, "SAME", capture())).start()
    finally:
        held.release()
    one.join()
    two.join()
    assert held.max_inside == 1
    assert one.error is None
    assert isinstance(two.error, PointError)
    assert two.error.code == "name_taken"
    assert two.error.problem == "taken"
    assert names(store) == ["alpha", "beta", "same"]


def test_two_updates_of_one_point_at_once_lose_no_revision(
    store: PointStore, monkeypatch: pytest.MonkeyPatch
) -> None:
    first = store.list(ROBOT, HOST)[0]
    held = HeldWrite(monkeypatch)
    one = Worker(lambda: store.update(ROBOT, HOST, first.point_id, name="renamed")).start()
    try:
        assert held.entered.wait(WAIT_S)
        two = Worker(
            lambda: store.update(ROBOT, HOST, first.point_id, capture=capture((9.0,) * 6))
        ).start()
    finally:
        held.release()
    one.join()
    two.join()
    assert one.error is None
    assert two.error is None
    final = store.get(ROBOT, HOST, first.point_id)
    assert final.revision == first.revision + 2
    assert final.name == "renamed"  # neither change overwrote the other
    assert final.joints_deg == (9.0,) * 6


# -- the snapshot cannot be changed by the caller -------------------------------------------------


def test_the_returned_snapshot_cannot_be_changed_by_the_caller(store: PointStore) -> None:
    listed = store.list(ROBOT, HOST)
    assert isinstance(listed, tuple)
    point = listed[0]
    with pytest.raises(dataclasses.FrozenInstanceError):
        point.name = "hacked"  # type: ignore[misc]
    with pytest.raises(dataclasses.FrozenInstanceError):
        point.revision = 99  # type: ignore[misc]
    assert isinstance(point.joints_deg, tuple)
    assert isinstance(point.pose, tuple)
    with pytest.raises(TypeError):
        point.joints_deg[0] = 0.0  # type: ignore[index]
    # whatever the caller does with what it was given, the store's answer is unchanged
    scratch = list(listed)
    scratch.clear()
    assert names(store) == ["alpha", "beta"]
    assert store.get(ROBOT, HOST, point.point_id) == point


def test_a_snapshot_taken_before_a_write_is_not_changed_by_it(store: PointStore) -> None:
    before = store.list(ROBOT, HOST)
    first = before[0]
    store.update(ROBOT, HOST, first.point_id, name="renamed")
    store.create(ROBOT, HOST, "gamma", capture())
    assert [p.name for p in before] == ["alpha", "beta"]
    assert before[0] == first
    assert names(store) == ["renamed", "beta", "gamma"]
