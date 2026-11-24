"""BOARD.md rulings 192(c) and 193 (T7.19e, item 8): what `Recorder.start` leaves behind when it
fails or is refused after it made a file.

Every failure is made by patching one file-system call in the test's own process (`Path.open` of
the CSV, a write of the handle, `write_atomic` of the meta file, `Path.unlink`, the start of the
writer thread). Each case asserts the exception that is raised, what the folder holds afterwards,
what a FRESH `Recorder` on that folder lists (the next start-up), that the recorder's lock is
free, that nothing is published as recording (`active()` is `None`) and that no handle stays open
(the handles are wrapped, and each one's real file is shown closed: on Linux a file can be removed
while it is open, so the removal alone proves nothing).

What a start leaves when it cannot remove a file (ruling 193(a)): either both files are gone, or a
whole recording stays, which the next start-up lists as `interrupted` and which is deleted like any
other; never a CSV that nothing lists and never a meta file without its CSV. The one remainder
that is known and pinned here: the meta's write failing and the CSV's removal failing too.
"""

from __future__ import annotations

import errno
import logging
import pathlib
import threading
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest

from backend.core import recording
from backend.core.config import Config
from backend.core.errors import StorageError
from backend.core.events import EventBus
from backend.core.recording import CSV_COLUMNS, Recorder, RecordingError
from tests.coreutil import config_document, make_config

HEADER = ",".join(name for name, _ in CSV_COLUMNS) + "\n"
FOLDER = ("data", "recordings", "cr3")


class Handle:
    """A CSV handle that can be made to fail; its real file shows whether it was closed."""

    def __init__(self, real: Any, plan: Plan) -> None:
        self.real = real
        self._plan = plan

    def write(self, data: str) -> int:
        if self._plan.write_fails:
            raise OSError(errno.ENOSPC, "no space left on device")
        return int(self.real.write(data))

    def close(self) -> None:
        self.real.close()
        if self._plan.close_raises:
            raise OSError(errno.EIO, "close failed")

    def __enter__(self) -> Handle:
        return self

    def __exit__(self, *_exc: object) -> None:
        self.real.close()

    def __getattr__(self, name: str) -> Any:
        return getattr(self.real, name)


class Plan:
    """What the patched calls do; the test sets these before `start`."""

    def __init__(self) -> None:
        self.write_fails = False
        self.close_raises = False
        self.csv_unlink_fails = False
        self.meta_unlink_fails = False
        self.csv_create_exists = False
        self.handles: list[Handle] = []


@pytest.fixture
def plan(monkeypatch: pytest.MonkeyPatch) -> Plan:
    plan = Plan()
    real_open = pathlib.Path.open
    real_unlink = pathlib.Path.unlink

    def open_(self: Path, mode: str = "r", *args: Any, **kwargs: Any) -> Any:
        if self.suffix == ".csv" and mode == "x":
            if plan.csv_create_exists:
                self.write_text("someone else's file\n", encoding="utf-8")
                raise FileExistsError(errno.EEXIST, "File exists", str(self))
            handle = Handle(real_open(self, mode, *args, **kwargs), plan)
            plan.handles.append(handle)
            return handle
        return real_open(self, mode, *args, **kwargs)

    def unlink(self: Path, *args: Any, **kwargs: Any) -> None:
        if (plan.csv_unlink_fails and self.name.endswith(".csv")) or (
            plan.meta_unlink_fails and self.name.endswith(".meta.json")
        ):
            raise PermissionError(errno.EACCES, "permission denied", str(self))
        real_unlink(self, *args, **kwargs)

    monkeypatch.setattr(pathlib.Path, "open", open_)
    monkeypatch.setattr(pathlib.Path, "unlink", unlink)
    return plan


@pytest.fixture
def config(tmp_path: Path) -> Config:
    return make_config(tmp_path / "cfg", config_document(recording={"max_duration_s": 10}))


@pytest.fixture
def recorder(config: Config, tmp_path: Path) -> Iterator[Recorder]:
    rec = Recorder(
        config.robots[0], config.recording, data_dir=tmp_path / "data", events=EventBus()
    )
    yield rec
    rec.close()


def folder_of(tmp_path: Path) -> Path:
    return tmp_path.joinpath(*FOLDER)


def names_in(tmp_path: Path) -> list[str]:
    return sorted(p.name for p in folder_of(tmp_path).glob("*") if p.is_file())


def fresh(config: Config, tmp_path: Path) -> Recorder:
    """A new recorder on the same folder: what the next start-up sees."""
    return Recorder(
        config.robots[0], config.recording, data_dir=tmp_path / "data", events=EventBus()
    )


def nothing_is_left_running(recorder: Recorder, plan: Plan) -> None:
    lock: Any = recorder._lock  # no interface shows the lock
    assert not lock.locked(), "the recorder's lock is still held"
    assert recorder.active() is None
    assert all(h.real.closed for h in plan.handles), "a handle stays open"


def refuse_after_the_meta(recorder: Recorder, monkeypatch: pytest.MonkeyPatch) -> None:
    """The shutdown begins while the files are made: the flag is set once the meta is on disk."""
    real = recording.write_atomic

    def write_atomic(path: Any, data: Any, *args: Any, **kwargs: Any) -> Any:
        result = real(path, data, *args, **kwargs)
        recorder.refuse_starts()
        return result

    monkeypatch.setattr(recording, "write_atomic", write_atomic)


# -- a failure leaves nothing ------------------------------------------------------------------


def test_a_meta_write_that_fails_with_storage_error_leaves_no_file_and_no_open_handle(
    recorder: Recorder,
    config: Config,
    plan: Plan,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Proven by breaking the product: a `StorageError` from the meta's write no longer leading to
    the discard (B233) leaves the CSV on disk and its handle open.
    """
    injected = StorageError("could not write the meta file", tmp_path / "x.meta.json")

    def write_atomic(*_args: Any, **_kwargs: Any) -> None:
        raise injected

    monkeypatch.setattr(recording, "write_atomic", write_atomic)
    with pytest.raises(StorageError) as raised:
        recorder.start()
    assert raised.value is injected
    assert len(plan.handles) == 1
    assert names_in(tmp_path) == []
    assert fresh(config, tmp_path).list() == ()
    nothing_is_left_running(recorder, plan)


def test_a_csv_write_that_fails_with_oserror_is_a_storage_error_and_leaves_no_file(
    recorder: Recorder, config: Config, plan: Plan, tmp_path: Path
) -> None:
    plan.write_fails = True
    with pytest.raises(StorageError) as raised:
        recorder.start()
    assert isinstance(raised.value.__cause__, OSError)
    assert len(plan.handles) == 1
    assert names_in(tmp_path) == []
    assert fresh(config, tmp_path).list() == ()
    nothing_is_left_running(recorder, plan)


def test_a_writer_thread_that_cannot_be_started_leaves_no_file_and_publishes_nothing(
    recorder: Recorder,
    config: Config,
    plan: Plan,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    real_start = threading.Thread.start
    injected = RuntimeError("can't start new thread")

    def start(self: threading.Thread) -> None:
        if self.name.startswith("cr3-recorder-"):
            raise injected
        real_start(self)

    monkeypatch.setattr(threading.Thread, "start", start)
    with pytest.raises(RuntimeError) as raised:
        recorder.start()
    assert raised.value is injected
    assert names_in(tmp_path) == []
    assert fresh(config, tmp_path).list() == ()
    nothing_is_left_running(recorder, plan)


@pytest.mark.parametrize("close_raises", [False, True], ids=["close-ok", "close-raises"])
def test_a_start_refused_at_the_second_reading_of_the_flag_leaves_no_file(
    recorder: Recorder,
    config: Config,
    plan: Plan,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    close_raises: bool,
) -> None:
    """Proven by breaking the product: the handle not closed before the files are removed (B234)
    leaves it open, which the wrapped handle shows (Linux removes a file that is open).
    """
    plan.close_raises = close_raises
    refuse_after_the_meta(recorder, monkeypatch)
    with pytest.raises(RecordingError) as raised:
        recorder.start()
    assert raised.value.code == "shutting_down"
    assert len(plan.handles) == 1
    assert names_in(tmp_path) == []
    assert fresh(config, tmp_path).list() == ()
    nothing_is_left_running(recorder, plan)


# -- a file that cannot be removed ----------------------------------------------------------------


def test_a_refused_start_whose_csv_cannot_be_removed_leaves_a_recording_listed_as_interrupted(
    recorder: Recorder,
    config: Config,
    plan: Plan,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Proven by breaking the product: the meta file removed although the CSV could not be (B235)
    leaves a CSV that nothing lists.
    """
    plan.csv_unlink_fails = True
    refuse_after_the_meta(recorder, monkeypatch)
    with pytest.raises(RecordingError) as raised:
        recorder.start()
    assert raised.value.code == "shutting_down"
    files = names_in(tmp_path)
    assert sorted(n.endswith(".csv") for n in files) == [False, True]
    nothing_is_left_running(recorder, plan)
    (listed,) = fresh(config, tmp_path).list()
    assert listed.status == "interrupted"
    # it is deleted like any other recording
    plan.csv_unlink_fails = False
    fresh(config, tmp_path).delete(listed.name)
    assert names_in(tmp_path) == []


def test_a_refused_start_whose_meta_cannot_be_removed_makes_the_csv_again_and_both_stay(
    recorder: Recorder,
    config: Config,
    plan: Plan,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    plan.meta_unlink_fails = True
    refuse_after_the_meta(recorder, monkeypatch)
    with pytest.raises(RecordingError) as raised:
        recorder.start()
    assert raised.value.code == "shutting_down"
    files = names_in(tmp_path)
    assert sorted(n.endswith(".csv") for n in files) == [False, True]
    (csv_file,) = [n for n in files if n.endswith(".csv")]
    assert (folder_of(tmp_path) / csv_file).read_text(encoding="utf-8") == HEADER
    nothing_is_left_running(recorder, plan)
    (listed,) = fresh(config, tmp_path).list()
    assert listed.status == "interrupted"
    assert listed.name == csv_file
    plan.meta_unlink_fails = False
    fresh(config, tmp_path).delete(listed.name)
    assert names_in(tmp_path) == []


def test_a_csv_that_exists_already_is_someone_elses_and_is_not_removed(
    recorder: Recorder, config: Config, plan: Plan, tmp_path: Path
) -> None:
    plan.csv_create_exists = True
    with pytest.raises(StorageError) as raised:
        recorder.start()
    assert isinstance(raised.value.__cause__, FileExistsError)
    (kept,) = names_in(tmp_path)
    assert kept.endswith(".csv"), "no meta file was made"
    assert (folder_of(tmp_path) / kept).read_text(encoding="utf-8") == "someone else's file\n"
    assert plan.handles == []
    nothing_is_left_running(recorder, plan)
    assert fresh(config, tmp_path).list() == (), "a CSV with no meta file is listed by nothing"


# -- the known remainder -------------------------------------------------------------------------


def test_the_double_fault_leaves_a_lone_csv_and_a_warning_the_known_remainder(
    recorder: Recorder,
    config: Config,
    plan: Plan,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Pinned, not wished: the meta's write fails AND the CSV cannot be removed, so no meta file
    can be made either. A lone CSV stays, a warning says so, and nothing lists it (ruling 193(a)
    names no remedy: a start that cannot write a file cannot write another beside it)."""
    injected = StorageError("could not write the meta file", tmp_path / "x.meta.json")

    def write_atomic(*_args: Any, **_kwargs: Any) -> None:
        raise injected

    monkeypatch.setattr(recording, "write_atomic", write_atomic)
    plan.csv_unlink_fails = True
    with caplog.at_level(logging.WARNING), pytest.raises(StorageError) as raised:
        recorder.start()
    assert raised.value is injected
    (lone,) = names_in(tmp_path)
    assert lone.endswith(".csv")
    assert any(r.levelno == logging.WARNING and lone in r.getMessage() for r in caplog.records)
    nothing_is_left_running(recorder, plan)
    assert fresh(config, tmp_path).list() == ()
