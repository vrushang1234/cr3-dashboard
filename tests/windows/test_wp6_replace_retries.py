"""WP6 (`M7-hardening.md` 11.3): `os.replace` retries when another program holds the target.

`write_atomic` retries the replace five times, 50 ms apart (`core.md` 9). (a) a target held open
without sharing for 120 ms: the write succeeds; (b) held for 400 ms: `StorageError`, the old file
whole, no temporary file left; (c) 1,000 atomic writes of a points-sized file with nothing holding
it: none fails, and how many needed a retry is recorded (a write that needed one means something on
this PC, an antivirus or an indexing service, opens new files).

(c) runs everywhere. (a) and (b) need a file held without sharing, which only Windows has: they are
skipped elsewhere. Windows-only lines: `_hold` (three kernel32 calls).
"""

from __future__ import annotations

import json
import threading
import time
from pathlib import Path

import pytest

from backend.core.errors import StorageError
from backend.core.storage import write_atomic
from tests.windows.probeutil import WINDOWS, Probe, needs_windows

pytestmark = pytest.mark.serial  # b: measures a duration and reports it


class ReplaceCounter:
    """Counts the `Path.replace` calls of one `write_atomic` (the first plus its retries)."""

    def __init__(self, monkeypatch: pytest.MonkeyPatch) -> None:
        self.calls = 0
        original = Path.replace

        def counting(source: Path, target: Path | str) -> Path:
            self.calls += 1
            return original(source, target)

        monkeypatch.setattr(Path, "replace", counting)


def _hold(path: Path, seconds: float, held: threading.Event) -> None:  # Windows only
    """Open `path` without sharing, keep it open `seconds`, close it."""
    import ctypes  # noqa: PLC0415
    from ctypes import wintypes  # noqa: PLC0415

    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)  # type: ignore[attr-defined]
    kernel32.CreateFileW.restype = wintypes.HANDLE
    kernel32.CreateFileW.argtypes = [
        wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD, wintypes.LPVOID,
        wintypes.DWORD, wintypes.DWORD, wintypes.HANDLE,
    ]  # fmt: skip
    handle = kernel32.CreateFileW(str(path), 0x80000000, 0, None, 3, 0x80, None)
    if handle in (None, wintypes.HANDLE(-1).value):
        raise OSError(f"could not hold the file (error {ctypes.get_last_error()})")
    held.set()
    time.sleep(seconds)
    kernel32.CloseHandle(handle)


def _write_while_held(path: Path, hold_s: float) -> tuple[Exception | None, float]:
    held = threading.Event()
    holder = threading.Thread(target=_hold, args=(path, hold_s, held), daemon=True)
    holder.start()
    assert held.wait(5.0), "the file could not be held"
    begin = time.perf_counter()
    error: Exception | None = None
    try:
        write_atomic(path, b'{"format_version": 1, "new": true}')
    except Exception as exc:  # noqa: BLE001 - the probe reports and judges it
        error = exc
    seconds = time.perf_counter() - begin
    holder.join(5.0)
    return error, seconds


@needs_windows("another program can hold a file open without sharing (kernel32 CreateFileW)")
def test_a_target_held_for_120_ms_is_written_after_retries(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, probe: Probe
) -> None:
    target = tmp_path / "points.json"
    target.write_bytes(b'{"format_version": 1, "new": false}')
    counter = ReplaceCounter(monkeypatch)
    error, seconds = _write_while_held(target, 0.120)
    probe.record("held_120_ms_replace_attempts", counter.calls)
    probe.record("held_120_ms_write_s", round(seconds, 3))
    assert error is None, error
    assert json.loads(target.read_bytes())["new"] is True
    assert counter.calls >= 2, "the write did not meet the hold"


@needs_windows("another program can hold a file open without sharing (kernel32 CreateFileW)")
def test_a_target_held_for_400_ms_fails_whole(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, probe: Probe
) -> None:
    target = tmp_path / "points.json"
    old = b'{"format_version": 1, "new": false}'
    target.write_bytes(old)
    counter = ReplaceCounter(monkeypatch)
    error, seconds = _write_while_held(target, 0.400)
    left = sorted(p.name for p in tmp_path.iterdir())
    probe.record("held_400_ms_replace_attempts", counter.calls)
    probe.record("held_400_ms_write_s", round(seconds, 3))
    probe.record("held_400_ms_files_left", ", ".join(left))
    assert isinstance(error, StorageError), error
    assert target.read_bytes() == old
    assert left == ["points.json"], left  # no temporary file left


def test_a_thousand_atomic_writes_need_no_retry_or_say_so(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, probe: Probe
) -> None:
    target = tmp_path / "points.json"
    document = {
        "format_version": 1,
        "points": [{"name": f"p{i}", "joints_deg": [float(i)] * 6} for i in range(20)],
    }
    data = json.dumps(document).encode("utf-8")
    needed_retry = 0
    most = 0
    failed = 0
    counter = ReplaceCounter(monkeypatch)
    for _ in range(1000):
        counter.calls = 0
        try:
            write_atomic(target, data)
        except StorageError:
            failed += 1
        if counter.calls > 1:
            needed_retry += 1
            most = max(most, counter.calls - 1)
    probe.record("writes_that_needed_a_retry_count", needed_retry)
    probe.record("most_retries_one_write_needed_count", most)
    probe.record("writes_that_failed_count", failed)
    assert failed == 0
    assert target.read_bytes() == data
    assert sorted(p.name for p in tmp_path.iterdir()) == ["points.json"]
    if not WINDOWS:
        assert needed_retry == 0  # nothing on Linux ever holds the target
