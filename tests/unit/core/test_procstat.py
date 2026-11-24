"""The server's own process figures (M7 section 12.2, T7.6), written from the specification.

Section 12.2 criteria: (1) `server/process.json` is in every export with one sample at least;
(2) the thread does no work when no sample is due and a sample costs under 1 ms; (3) a figure
that cannot be read is null with one warning, once; (4) the ring never grows; (5) the figures
agree with an outside reading within 5 %. `docs/development.md` adds what the specification
leaves open: slices of at most 0.25 s, and the thread ends on the flag that shutdown step 6 sets.

What waits for the bench run: the Windows reads (`test_windows_reads_every_figure`, skipped
here) and the 5 % agreement against Task Manager or `Get-Process` there.

Proven by breaking the product (each break was made, seen to fail and reverted):

* the ring (`test_ring_never_grows_and_keeps_the_newest`): the overwrite
  `self._ring[self._written % len(self._ring)] = sample` replaced by an append;
* the shutdown (`test_a_hanging_read_does_not_delay_the_shutdown`): `_stop_threads` made to join
  the `cr3-procstat` thread.
"""

from __future__ import annotations

import ast
import gc
import json
import logging
import statistics
import subprocess
import sys
import threading
import time
import tracemalloc
import zipfile
from pathlib import Path
from typing import Any

import pytest

from backend.core import procstat
from backend.core.procstat import CAPACITY, ProcessSampler, read_figures
from tests.serverutil import build_server, request, stop_server
from tests.shutdownutil import shut_down

REPO_ROOT = Path(__file__).resolve().parents[3]
LINUX = sys.platform.startswith("linux")
WINDOWS = sys.platform == "win32"
needs_linux = pytest.mark.skipif(not LINUX, reason="reads /proc")

OS_FIGURES = ("rss_bytes", "peak_rss_bytes", "private_bytes", "threads", "open_handles", "open_fds")
SAMPLE_KEYS = {
    "t_utc",
    "uptime_s",
    *OS_FIGURES,
    "python_threads",
    "gc_collections",
    "gc_pending",
    "sample_cpu_ms",
    "sample_ms",
}


def new_sampler(**kwargs: Any) -> ProcessSampler:
    return ProcessSampler(start_ns=time.perf_counter_ns(), **kwargs)


class Records(logging.Handler):
    def __init__(self) -> None:
        super().__init__(logging.WARNING)
        self.messages: list[str] = []

    def emit(self, record: logging.LogRecord) -> None:
        self.messages.append(record.getMessage())


@pytest.fixture
def warnings_seen(monkeypatch: pytest.MonkeyPatch):
    """The warnings of `cr3.procstat`, with the once-only memory emptied for this test."""
    monkeypatch.setattr(procstat, "_warned", set())
    handler = Records()
    logger = logging.getLogger("cr3.procstat")
    logger.addHandler(handler)
    yield handler.messages
    logger.removeHandler(handler)


# ------------------------------------------------------------------ the figures on this platform


@needs_linux
def test_linux_reads_each_figure_and_nulls_the_windows_ones() -> None:
    figures = read_figures()
    assert set(figures) == set(OS_FIGURES)
    assert figures["rss_bytes"]
    assert figures["rss_bytes"] > 1_000_000
    assert figures["peak_rss_bytes"]
    assert figures["peak_rss_bytes"] >= figures["rss_bytes"]
    assert figures["threads"]
    assert figures["threads"] >= 1
    assert figures["open_fds"]
    assert figures["open_fds"] >= 3
    # Windows-only figures: null here, never a guess.
    assert figures["private_bytes"] is None
    assert figures["open_handles"] is None


@needs_linux
def test_open_fds_follows_the_process() -> None:
    before = read_figures()["open_fds"]
    handles = [Path("/dev/null").open("rb") for _ in range(20)]  # noqa: SIM115
    try:
        during = read_figures()["open_fds"]
    finally:
        for handle in handles:
            handle.close()
    after = read_figures()["open_fds"]
    assert before is not None
    assert during is not None
    assert after is not None
    assert during - before == 20
    assert after == before


@needs_linux
def test_a_sample_has_every_field_with_the_right_types() -> None:
    sample = new_sampler().sample()
    assert set(sample) == SAMPLE_KEYS
    assert isinstance(sample["t_utc"], str)
    assert sample["t_utc"].endswith("Z")
    assert sample["uptime_s"] >= 0
    assert sample["python_threads"] == threading.active_count()
    assert len(sample["gc_collections"]) == 3
    assert len(sample["gc_pending"]) == 3
    assert all(isinstance(n, int) for n in sample["gc_collections"])
    assert sample["sample_ms"] >= 0
    assert sample["sample_cpu_ms"] >= 0


def test_uptime_counts_from_the_start_given() -> None:
    sampler = ProcessSampler(start_ns=time.perf_counter_ns() - 5_000_000_000)
    assert 5.0 <= sampler.sample()["uptime_s"] < 6.0


# ------------------------------------------------------------------ a figure that cannot be read


def _deny(monkeypatch: pytest.MonkeyPatch, *, listing_only: bool = False) -> None:
    """Make reads under /proc/self fail with PermissionError, wherever the product reads them
    from (`pathlib.Path.open` and `Path.iterdir`; other paths behave as usual)."""
    real_open, real_iterdir = Path.open, Path.iterdir

    def fake_open(self: Path, *args: Any, **kwargs: Any) -> Any:
        if not listing_only and str(self).startswith("/proc/self"):
            raise PermissionError("denied (test)")
        return real_open(self, *args, **kwargs)

    def fake_iterdir(self: Path) -> Any:
        if str(self).startswith("/proc/self"):
            raise PermissionError("denied (test)")
        return real_iterdir(self)

    monkeypatch.setattr(Path, "open", fake_open)
    monkeypatch.setattr(Path, "iterdir", fake_iterdir)


@needs_linux
def test_unreadable_figures_are_null_with_one_warning_each(
    monkeypatch: pytest.MonkeyPatch, warnings_seen: list[str]
) -> None:
    _deny(monkeypatch)
    for _ in range(4):
        figures = read_figures()
        assert all(value is None for value in figures.values())
    for name in ("rss_bytes", "peak_rss_bytes", "threads", "open_fds"):
        mine = [m for m in warnings_seen if f"figure {name} " in m]
        assert len(mine) == 1, f"{name}: {len(mine)} warnings in {warnings_seen}"
    assert len(warnings_seen) == 4, warnings_seen


@needs_linux
def test_one_unreadable_figure_does_not_blank_the_others(
    monkeypatch: pytest.MonkeyPatch, warnings_seen: list[str]
) -> None:
    _deny(monkeypatch, listing_only=True)
    figures = read_figures()
    assert figures["open_fds"] is None
    assert figures["rss_bytes"]
    assert figures["threads"]
    assert len(warnings_seen) == 1
    assert "open_fds" in warnings_seen[0]
    read_figures()
    assert len(warnings_seen) == 1  # once


def test_a_failing_read_never_stops_the_thread(monkeypatch: pytest.MonkeyPatch) -> None:
    def boom() -> dict[str, int | None]:
        raise RuntimeError("read failed (test)")

    monkeypatch.setattr(procstat, "read_figures", boom)
    sampler = new_sampler(interval_s=0.05)
    stop = threading.Event()
    thread = threading.Thread(target=sampler.run, args=(stop,), name="test-procstat", daemon=True)
    thread.start()
    time.sleep(0.2)
    alive = thread.is_alive()
    stop.set()
    thread.join(2.0)
    assert alive
    assert not thread.is_alive()


# ------------------------------------------------------------------ the ring


def test_the_ring_holds_1440_samples() -> None:
    assert CAPACITY == 1440
    assert new_sampler().capacity == 1440
    assert new_sampler().document()["capacity"] == 1440


def test_ring_never_grows_and_keeps_the_newest() -> None:
    """After 5,000 samples the ring still holds 1,440, the newest, oldest first, and neither the
    retained memory nor the object's own size has grown since the ring first filled.

    Proven by breaking the product: the overwrite of a slot replaced by an append to the list
    (`self._ring.append(sample)`): the count, the order and the memory all fail.
    """
    sampler = new_sampler()
    gc.collect()
    tracemalloc.start()
    try:
        for _ in range(CAPACITY + 100):
            sampler.sample()
        gc.collect()
        assert len(sampler.samples()) == CAPACITY
        baseline_bytes, _ = tracemalloc.get_traced_memory()
        for _ in range(5000 - CAPACITY - 100):
            sampler.sample()
        gc.collect()
        grown_bytes, _ = tracemalloc.get_traced_memory()
    finally:
        tracemalloc.stop()
    document = sampler.document()
    assert document["samples_taken"] == 5000
    rows = document["samples"]
    assert len(rows) == 1440 == document["capacity"] == sampler.capacity
    uptimes = [row["uptime_s"] for row in rows]
    assert uptimes == sorted(uptimes)
    assert uptimes[-1] > uptimes[0]
    # A slot is replaced by a sample of the same size: a few kilobytes of noise at most, where an
    # appended ring would add 3,460 samples (about 2 MB).
    assert grown_bytes - baseline_bytes < 100_000, grown_bytes - baseline_bytes
    # The sampler's own pointer table did not grow.
    assert sys.getsizeof(sampler.__dict__) < 1000
    assert sys.getsizeof(vars(sampler).get("_ring", [])) <= sys.getsizeof([None] * 1440) + 64


def test_a_partly_filled_ring_lists_what_it_has_oldest_first() -> None:
    sampler = new_sampler()
    for _ in range(7):
        sampler.sample()
    rows = sampler.samples()
    assert len(rows) == 7
    assert [r["uptime_s"] for r in rows] == sorted(r["uptime_s"] for r in rows)


def test_a_small_ring_overwrites_its_oldest() -> None:
    sampler = new_sampler(capacity=4)
    taken = [sampler.sample() for _ in range(10)]
    assert sampler.samples() == taken[-4:]


# ------------------------------------------------------------------ the cost of a sample


@pytest.mark.serial  # a: a sample under 5 ms at the median
@needs_linux
def test_a_sample_costs_little(record_property: pytest.RecordProperty) -> None:
    """The specification says under 1 ms per sample; the bound asserted is generous (5 ms of the
    median) because a loaded machine stalls a clock read, and the measured values are recorded."""
    sampler = new_sampler()
    sampler.sample()  # the cold first read is not the cost of a sample (the thread does the same)
    wall_ms: list[float] = []
    cpu_ms: list[float] = []
    for _ in range(300):
        began = time.perf_counter()
        row = sampler.sample()
        wall_ms.append((time.perf_counter() - began) * 1000)
        cpu_ms.append(row["sample_cpu_ms"])
    median_ms = statistics.median(wall_ms)
    record_property("sample_wall_median_ms", round(median_ms, 4))
    record_property("sample_wall_max_ms", round(max(wall_ms), 4))
    record_property("sample_cpu_median_ms", round(statistics.median(cpu_ms), 4))
    print(f"sample cost: median {median_ms:.4f} ms, max {max(wall_ms):.4f} ms")
    assert median_ms < 5.0
    assert statistics.median(cpu_ms) < 5.0


# ------------------------------------------------------------------ the thread


def run_in_thread(sampler: ProcessSampler) -> tuple[threading.Thread, threading.Event]:
    stop = threading.Event()
    thread = threading.Thread(target=sampler.run, args=(stop,), name="test-procstat", daemon=True)
    thread.start()
    return thread, stop


@pytest.mark.serial  # a: one sample in 1.2 s, none before it is due
def test_the_thread_takes_a_sample_at_once_and_then_does_no_work_until_due() -> None:
    sampler = new_sampler(interval_s=60.0)
    thread, stop = run_in_thread(sampler)
    try:
        time.sleep(1.2)  # many wake-ups of at most 0.25 s each
        taken = sampler.document()["samples_taken"]
    finally:
        stop.set()
        thread.join(2.0)
    assert taken == 1, "one sample at the start, none while none is due"


@pytest.mark.serial  # a: a rate: the samples of an absolute schedule over 2 s
def test_the_thread_keeps_an_absolute_schedule() -> None:
    """Samples are due at start + n * interval: after 2.0 s at 0.25 s that is 9 samples (the one
    at the start and 8 more), not the fewer a drifting sleep-then-work loop would give."""
    sampler = new_sampler(interval_s=0.25)
    thread, stop = run_in_thread(sampler)
    began = time.perf_counter()
    try:
        time.sleep(2.0)
        taken = sampler.document()["samples_taken"]
        elapsed = time.perf_counter() - began
    finally:
        stop.set()
        thread.join(2.0)
    expected = int(elapsed / 0.25) + 1
    assert expected - 1 <= taken <= expected, (taken, expected)


@pytest.mark.serial  # a: the thread ends within 0.40 s of the flag
def test_the_thread_ends_soon_after_the_flag_is_set() -> None:
    """`development.md`: slices of at most 0.25 s, so the flag is seen within 0.25 s (plus 0.15 s
    of wake-up and scheduling)."""
    worst_s = 0.0
    for _ in range(5):
        sampler = new_sampler(interval_s=60.0)
        thread, stop = run_in_thread(sampler)
        time.sleep(0.12 + 0.05 * _)  # at different phases of the slice
        began = time.perf_counter()
        stop.set()
        thread.join(2.0)
        assert not thread.is_alive()
        worst_s = max(worst_s, time.perf_counter() - began)
    assert worst_s < 0.40, worst_s


def test_the_thread_uses_time_sleep_not_a_timed_wait() -> None:
    tree = ast.parse((REPO_ROOT / "backend/core/procstat.py").read_text(encoding="utf-8"))
    names = {
        node.func.attr
        for node in ast.walk(tree)
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute)
    }
    assert "sleep" in names
    assert not {"wait", "get"} & names
    assert "monotonic" not in (REPO_ROOT / "backend/core/procstat.py").read_text(encoding="utf-8")


@pytest.mark.serial  # a: the shutdown within 0.5 s of its usual time, under 4.3 s
def test_a_hanging_read_does_not_delay_the_shutdown(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A read that never returns (the module's `read_figures` made to block on an event, which is
    how a test slows the read without editing the product) must not hold the shutdown: nobody
    waits for the thread. The shutdown takes what an ordinary one does.

    Proven by breaking the product: `_stop_threads` made to `join` the `cr3-procstat` thread
    (`self._threads[-1].join()`): the shutdown then does not finish in time.
    """
    ordinary = build_server(tmp_path / "a", serve=False)
    try:
        usual_s = shut_down(ordinary).total_s
    finally:
        stop_server(ordinary)
    release = threading.Event()
    entered = threading.Event()

    def hang() -> dict[str, int | None]:
        entered.set()
        while not release.is_set():
            time.sleep(0.01)  # only the test's own wait: the product's read "hangs" here
        return dict.fromkeys(OS_FIGURES)

    monkeypatch.setattr(procstat, "read_figures", hang)
    rig = build_server(tmp_path / "b", serve=False)
    try:
        assert entered.wait(5.0), "the sampler thread never reached its read"
        hung_s = shut_down(rig).total_s
    finally:
        release.set()
        stop_server(rig)
    assert hung_s < usual_s + 0.5, (
        f"shutdown {hung_s:.3f} s with a hanging read, {usual_s:.3f} s usual"
    )
    assert hung_s < 4.3


# ------------------------------------------------------------------ the diagnostics export


def export_member(rig: Any) -> dict[str, Any]:
    response = request(rig, "POST", "/diagnostics", json={"note": "procstat test"})
    assert response.status_code == 201, response.text
    name = response.json()["name"]
    path = rig.data_dir / "diagnostics" / name
    with zipfile.ZipFile(path) as archive:
        assert "server/process.json" in archive.namelist()
        return json.loads(archive.read("server/process.json"))


def check_document(document: dict[str, Any]) -> None:
    assert document["format_version"] == 1
    assert document["interval_s"] == 60.0
    assert document["capacity"] == 1440
    assert document["platform"] == sys.platform
    assert document["samples_taken"] >= 1
    assert isinstance(document["figures"], dict)
    samples = document["samples"]
    assert len(samples) >= 1
    for sample in samples:
        assert set(sample) >= SAMPLE_KEYS, SAMPLE_KEYS - set(sample)
        assert isinstance(sample["uptime_s"], int | float)
        assert len(sample["gc_collections"]) == 3


def test_every_export_has_process_json_with_a_sample(tmp_path: Path) -> None:
    rig = build_server(tmp_path, serve=False)
    try:
        check_document(export_member(rig))
    finally:
        stop_server(rig)


def test_the_export_has_a_sample_when_the_sampler_has_taken_none(tmp_path: Path) -> None:
    rig = build_server(tmp_path, serve=False)
    try:
        fresh = new_sampler()  # never started, never sampled
        assert fresh.samples() == []
        rig.runtime.procstat = fresh
        document = export_member(rig)
    finally:
        stop_server(rig)
    check_document(document)
    assert document["samples_taken"] == 1


@needs_linux
def test_the_exported_nulls_are_json_null(tmp_path: Path) -> None:
    rig = build_server(tmp_path, serve=False)
    try:
        sample = export_member(rig)["samples"][-1]
    finally:
        stop_server(rig)
    assert sample["private_bytes"] is None
    assert sample["open_handles"] is None
    assert sample["rss_bytes"] > 0


# ------------------------------------------------------------------ against an outside reading

CHILD = """
import json, sys, threading, time
sys.path.insert(0, {root!r})
from backend.core.procstat import ProcessSampler
extra = [threading.Thread(target=time.sleep, args=(30,), daemon=True) for _ in range(6)]
for t in extra:
    t.start()
ballast = [bytearray(1_000_000) for _ in range(20)]
for b in ballast:
    b[::4096] = b"x" * len(b[::4096])
row = ProcessSampler(start_ns=time.perf_counter_ns()).sample()
print(json.dumps(row), flush=True)
sys.stdin.read()
"""


def _proc_status(pid: int) -> dict[str, int]:
    out: dict[str, int] = {}
    for line in Path(f"/proc/{pid}/status").read_text(encoding="utf-8").splitlines():
        key, _, rest = line.partition(":")
        if key in {"VmRSS", "VmHWM", "Threads"}:
            out[key] = int(rest.split()[0])
    return out


@needs_linux
def test_the_figures_agree_with_an_outside_reading_within_5_percent() -> None:
    process = subprocess.Popen(
        [sys.executable, "-c", CHILD.format(root=str(REPO_ROOT))],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        text=True,
        encoding="utf-8",
    )
    try:
        assert process.stdout is not None
        row = json.loads(process.stdout.readline())
        outside = _proc_status(process.pid)
        fds_outside = len(list(Path(f"/proc/{process.pid}/fd").iterdir()))
    finally:
        if process.stdin is not None:
            process.stdin.close()
        process.wait(10.0)
        if process.stdout is not None:
            process.stdout.close()
    assert row["rss_bytes"] == pytest.approx(outside["VmRSS"] * 1024, rel=0.05)
    assert row["peak_rss_bytes"] == pytest.approx(outside["VmHWM"] * 1024, rel=0.05)
    assert row["threads"] == pytest.approx(outside["Threads"], rel=0.05)
    assert outside["Threads"] == 7  # the main thread and the six the child started
    assert row["python_threads"] == 7  # threading's own count, the other source
    assert row["threads"] == row["python_threads"]
    assert row["open_fds"] == pytest.approx(fds_outside, abs=2)


# ------------------------------------------------------------------ the Windows code, read as text

ALLOWED_WINDOWS_CALLS = {
    "GetCurrentProcess",
    "GetCurrentProcessId",
    "K32GetProcessMemoryInfo",
    "GetProcessHandleCount",
    "CreateToolhelp32Snapshot",
    "Thread32First",
    "Thread32Next",
    "CloseHandle",
    "NtQueryTimerResolution",
}
PLATFORM_LIBRARIES = {"kernel32", "ntdll"}
LAYERED = {"ctypes", "msvcrt", "fcntl"}  # only the platform module may import these (M2 layering)
FORBIDDEN_PACKAGES = {
    "subprocess",
    "winreg",
    "psutil",
    "pywin32",
    "win32api",
    "win32process",
    "wmi",
}


def _tree(relative: str) -> ast.Module:
    return ast.parse((REPO_ROOT / relative).read_text(encoding="utf-8"))


def _imports(tree: ast.Module) -> set[str]:
    found: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            found |= {a.name.split(".")[0] for a in node.names}
        elif isinstance(node, ast.ImportFrom) and node.module and node.level == 0:
            found.add(node.module.split(".")[0])
    return found


def test_procstat_imports_no_ctypes_msvcrt_or_fcntl() -> None:
    """The layering rule: the operating-system calls live in `platform_support.py`."""
    assert not LAYERED & _imports(_tree("backend/core/procstat.py"))


def test_procstat_imports_only_the_standard_library_and_the_project() -> None:
    imported = _imports(_tree("backend/core/procstat.py"))
    assert imported - {"backend"} <= set(sys.stdlib_module_names), imported
    assert not FORBIDDEN_PACKAGES & imported


def test_the_windows_reads_use_only_ctypes_against_kernel32_and_ntdll() -> None:
    """`platform_support.py` imports only the standard library, loads only kernel32 and ntdll."""
    tree = _tree("backend/core/platform_support.py")
    imported = _imports(tree)
    assert imported - {"backend"} <= set(sys.stdlib_module_names), imported
    assert not FORBIDDEN_PACKAGES & imported
    libraries = {
        node.args[0].value.lower().removesuffix(".dll")
        for node in ast.walk(tree)
        if isinstance(node, ast.Call)
        and isinstance(node.func, ast.Attribute)
        and node.func.attr in {"WinDLL", "LoadLibrary", "CDLL", "OleDLL"}
        and node.args
        and isinstance(node.args[0], ast.Constant)
        and isinstance(node.args[0].value, str)
    }
    assert libraries, "no library load found: the source test has gone blind"
    assert libraries <= PLATFORM_LIBRARIES, libraries


def test_every_package_imported_for_the_figures_is_standard_or_in_the_lock_file() -> None:
    locked = {
        line.split("==")[0].strip().lower().replace("-", "_")
        for line in (REPO_ROOT / "requirements.lock").read_text(encoding="utf-8").splitlines()
        if "==" in line and not line.startswith((" ", "#"))
    }
    for relative in ("backend/core/procstat.py", "backend/core/platform_support.py"):
        for name in _imports(_tree(relative)):
            assert name in sys.stdlib_module_names or name == "backend" or name.lower() in locked, (
                relative,
                name,
            )


@pytest.mark.skipif(
    not WINDOWS, reason="waits for the bench run: the Windows calls cannot run here"
)
def test_windows_reads_every_figure() -> None:
    first = read_figures()
    assert first["rss_bytes"]
    assert first["peak_rss_bytes"] >= first["rss_bytes"]
    assert first["private_bytes"]
    assert first["private_bytes"] > 0
    assert first["open_handles"]
    assert first["open_handles"] > 10
    assert first["threads"]
    assert first["threads"] >= threading.active_count()
    assert first["open_fds"] is None
    spare = [threading.Thread(target=time.sleep, args=(2,), daemon=True) for _ in range(10)]
    for thread in spare:
        thread.start()
    assert read_figures()["threads"] >= first["threads"] + 9
