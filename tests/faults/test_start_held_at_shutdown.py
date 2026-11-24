"""Ruling 191(b) and 192 (T7.19e): the first act of the shutdown waits for no lock that is held over
a disk write.

`Recorder.start` holds the recorder's lock over the creation of its two files and an `fsync`. The
shutdown's first act, `refuse_starts`, used to take that lock, and the halt of every robot came
after it: a slow or stalled disk held the robots' halt. Now the flag is set without the lock;
`start` reads it under its lock when it begins and again just before it publishes the session,
and removes its two files if it is set; `close()` ends whatever was published.

The start is held with no change to the product: a file-system call that `start` makes under its
lock (`shutil.disk_usage` at its first line under the lock, or `write_atomic` once both files are
on disk) is patched in the test's own process to wait for the test, for the thread that is
running that one `start` only. Nothing sleeps "long enough": the test waits for the event that
says the start is held, and asserts the order of events (the call returned before the start was
let go), never a duration.
"""

from __future__ import annotations

import shutil
import threading
import time
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Any

import pytest

from backend.core import recording
from backend.core.config import Config
from backend.core.events import EventBus
from backend.core.recording import Recorder, RecordingError, RecordingInfo
from backend.core.selftest import SelfTestError
from tests.conftest import ServerFactory
from tests.coreutil import config_document, make_config
from tests.integration.test_api_drag import Clients
from tests.motionutil import WIDE_LIMITS
from tests.shutdownutil import after
from tests.support import wait_until
from tests.wsmotion import enable_robot, server_extra, server_fake

HELD_THREAD = "held-start"
WAIT_S = 6.0
WHERES = ["first-line-under-the-lock", "both-files-on-disk"]


class HeldStart:
    """One `Recorder.start` held inside its lock, at a place of the test's choosing."""

    def __init__(self, recorder: Recorder, monkeypatch: pytest.MonkeyPatch, where: str) -> None:
        self.recorder = recorder
        self.entered = threading.Event()
        self._release = threading.Event()
        self.events: list[str] = []
        self.info: RecordingInfo | None = None
        self.error: BaseException | None = None
        self._where = where
        self._fired = False

        def hold() -> None:
            if threading.current_thread().name != HELD_THREAD or self._fired:
                return
            self._fired = True
            self.events.append("held")
            self.entered.set()
            deadline = time.perf_counter() + 20.0
            while not self._release.is_set():
                assert time.perf_counter() < deadline, "the held start was never released"
                time.sleep(0.001)

        real_usage = shutil.disk_usage
        real_write = recording.write_atomic

        def disk_usage(path: Any) -> Any:
            if where == WHERES[0]:
                hold()
            return real_usage(path)

        def write_atomic(path: Any, data: Any, *args: Any, **kwargs: Any) -> Any:
            result = real_write(path, data, *args, **kwargs)
            if where == WHERES[1]:
                hold()
            return result

        monkeypatch.setattr(recording.shutil, "disk_usage", disk_usage)
        monkeypatch.setattr(recording, "write_atomic", write_atomic)
        self.thread = threading.Thread(target=self._run, name=HELD_THREAD, daemon=True)

    def _run(self) -> None:
        try:
            self.info = self.recorder.start(label="held")
        except BaseException as exc:  # noqa: BLE001 - the test reads it
            self.error = exc

    def begin(self) -> None:
        self.thread.start()
        assert self.entered.wait(WAIT_S), f"not held: {self.error!r} {self.info!r}"

    def release(self) -> None:
        self.events.append("released")
        self._release.set()

    def finish(self) -> None:
        self.release()
        self.thread.join(WAIT_S)
        assert not self.thread.is_alive(), "the held start did not end"


def refuse_in_a_thread(
    refuse: Callable[[], None], events: list[str]
) -> tuple[threading.Thread, threading.Event]:
    """Call `refuse` in a thread, noting `refused` in `events` when it returns."""
    done = threading.Event()

    def run() -> None:
        refuse()
        events.append("refused")
        done.set()

    thread = threading.Thread(target=run, name="refuser", daemon=True)
    thread.start()
    return thread, done


@pytest.fixture
def recorder(tmp_path: Path) -> Iterator[Recorder]:
    config: Config = make_config(
        tmp_path / "cfg", config_document(recording={"max_duration_s": 10})
    )
    rec = Recorder(
        config.robots[0], config.recording, data_dir=tmp_path / "data", events=EventBus()
    )
    yield rec
    rec.close()


def files_of(root: Path) -> list[str]:
    return sorted(p.name for p in (root / "data" / "recordings").rglob("*") if p.is_file())


@pytest.mark.parametrize("where", WHERES)
def test_refuse_starts_returns_while_a_start_is_held_and_the_held_start_is_refused(
    recorder: Recorder, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, where: str
) -> None:
    """Proven by breaking the product: `refuse_starts` made to take the recorder's lock (B229)
    leaves the call waiting for the held start, and the halt of the robots with it; the second
    reading of the flag removed from `start` (B230) lets the held start publish a recording after
    the shutdown began.
    """
    held = HeldStart(recorder, monkeypatch, where)
    held.begin()
    try:
        thread, done = refuse_in_a_thread(recorder.refuse_starts, held.events)
        returned = done.wait(WAIT_S)
        assert returned, "refuse_starts did not return while a start was held inside the lock"
        assert held.events == ["held", "refused"], "it must return before the start is let go"
        assert held.thread.is_alive(), "the start is still held when the call has returned"
    finally:
        held.finish()
    thread.join(WAIT_S)
    assert held.events == ["held", "refused", "released"]
    # the held start was refused, left no file, and nothing is marked as recording
    assert held.info is None
    assert isinstance(held.error, RecordingError), held.error
    assert held.error.code == "shutting_down"
    assert files_of(tmp_path) == []
    assert recorder.active() is None
    assert recorder.list() == ()
    with pytest.raises(RecordingError) as again:
        recorder.start()
    assert again.value.code == "shutting_down"


def test_a_recording_published_before_the_flag_is_stopped_by_close_with_reason_shutdown(
    recorder: Recorder,
) -> None:
    info = recorder.start(label="before")
    assert recorder.active() is not None
    recorder.refuse_starts()
    assert recorder.active() is not None, "the flag does not end a recording that was published"
    recorder.close()
    assert recorder.active() is None
    (final,) = recorder.list()
    assert final.name == info.name
    assert (final.status, final.stop_reason) == ("complete", "shutdown")


def test_the_selftests_refuse_starts_returns_with_its_lock_held_and_the_start_is_then_refused(
    server_factory: ServerFactory,
) -> None:
    """The self-test's lock is held by the test (nothing in the product holds it for long): the
    call must not wait for it, and a start after it is refused."""
    rig = server_factory(robots=1, serve=False)
    selftest: Any = rig.runtime.selftest
    events: list[str] = []
    with selftest._lock:
        events.append("held")
        thread, done = refuse_in_a_thread(selftest.refuse_starts, events)
        returned = done.wait(WAIT_S)
        events.append("released")
    thread.join(WAIT_S)
    assert returned, "refuse_starts of the self-test waited for its lock"
    assert events == ["held", "refused", "released"]
    with pytest.raises(SelfTestError) as refused:
        selftest.start()
    assert refused.value.code == "shutting_down"
    assert rig.runtime.selftest.status().running is False


@pytest.mark.serial  # a: the halt and disable must arrive while the start is still held
@pytest.mark.parametrize("where", WHERES)
def test_the_halt_of_the_robots_is_not_held_up_by_a_start_held_in_its_disk_write(
    server_factory: ServerFactory, monkeypatch: pytest.MonkeyPatch, where: str, tmp_path: Path
) -> None:
    """The real shutdown sequence, an arm enabled, a recording start held inside the recorder's
    lock when the shutdown begins: the fake robot receives `DisableRobot()` while the start is
    still held (the sequence's step 1 did not wait for it), and once the start is let go it is
    refused `shutting_down`, leaving no file and nothing marked as recording."""
    rig = server_factory(
        robots=1, robot_extra=server_extra(WIDE_LIMITS), fake_config=server_fake(WIDE_LIMITS)
    )
    clients = Clients()
    try:
        tab = clients.tab(rig)
        wait_until(tab.holds, 4.0, "A holds the lock")
        enable_robot(rig, tab.client_id)
        recorder = rig.runtime.registry.unit("r0").recorder()
        held = HeldStart(recorder, monkeypatch, where)
        held.begin()
        t_request_ns = time.perf_counter_ns()
        rig.runtime.request_shutdown("test")
        try:
            wait_until(
                lambda: any(r.name == "disablerobot" for r in after(rig.fakes[0], t_request_ns)),
                WAIT_S,
                "DisableRobot() at the fake robot while the start is held",
            )
            assert held.thread.is_alive(), "the start was let go before the disable arrived"
            assert "released" not in held.events
        finally:
            held.finish()
        assert rig.runtime.wait_shutdown(10.0), "the shutdown did not finish"
    finally:
        clients.close()
    assert held.info is None
    assert isinstance(held.error, RecordingError), held.error
    assert held.error.code == "shutting_down"
    assert files_of(tmp_path / "server0") == []
