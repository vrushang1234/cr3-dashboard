"""Ruling 31 reported and applied: `doctor` D15, the self-test result, the diagnostics bundle, and
(Windows only) the priority class of a real server process and its simulator processes."""

from __future__ import annotations

import ctypes
import json
import sys
import time
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Any

import pytest

from backend.core.diagnostics import export_diagnostics
from backend.core.logs import configure_logging
from backend.core.platform_support import NOT_APPLICABLE
from backend.core.registry import DeviceRegistry
from backend.core.selftest import WebProbeResults
from tests.coreutil import config_document, robot_entry, write_config
from tests.integration.test_doctor_robot import _robot_lock as _doctor_robot_lock  # noqa: F401
from tests.integration.test_doctor_robot import config_for, report
from tests.integration.test_registry_diagnostics import (
    context,
    isolated_logging,  # noqa: F401  (a fixture)
    members,
    registry_factory,  # noqa: F401  (a fixture)
    run_selftest,
)
from tests.integration.test_server_process import ServerProcess
from tests.support import wait_until

WINDOWS = sys.platform == "win32"
ON_THIS_SYSTEM = "not_applicable" if not WINDOWS else None

NORMAL, ABOVE_NORMAL, HIGH = 0x20, 0x8000, 0x80
PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
TH32CS_SNAPPROCESS = 0x2


# -- doctor D15 -----------------------------------------------------------------------------------


@pytest.mark.skipif(WINDOWS, reason="Windows reports the class in force; see the Windows tests")
@pytest.mark.parametrize("setting", [None, "normal", "above_normal", "high"])
def test_doctor_d15_reports_the_setting_and_that_it_is_not_applicable_here(
    tmp_path: Path, setting: str | None
) -> None:
    document = config_document(
        robots=[robot_entry("cr3", "127.0.0.1")],
        server={
            "data_dir": str(tmp_path / "data"),
            **({"process_priority": setting} if setting else {}),
        },
    )
    path = write_config(tmp_path / "config.yaml", document)
    _code, checks, _doc = report(["--config", str(path), "--no-robot"])
    check = checks["D15"]
    assert check["status"] == "INFO"
    assert check["message"].startswith(setting or "above_normal")
    assert "not applicable" in check["message"]
    assert check["message"].isascii()


_WINDOWS_CLASSES = ("idle", "below_normal", "normal", "above_normal", "high")


def test_doctor_d15_is_skipped_when_the_configuration_is_invalid(tmp_path: Path) -> None:
    _code, checks, _doc = report(["--config", str(tmp_path / "absent.yaml"), "--no-robot"])
    assert checks["D06"]["status"] == "FAIL"
    assert checks["D15"]["status"] == "SKIP"


def test_doctor_d15_never_fails_the_verdict_by_itself(tmp_path: Path) -> None:
    code, checks, _doc = report(["--config", str(config_for(tmp_path, None)), "--no-robot"])
    assert checks["D15"]["status"] in ("INFO", "PASS", "WARN")
    if all(c["status"] != "FAIL" for c in checks.values()):
        assert code == 0


# -- the self-test result and the diagnostics bundle ----------------------------------------------


@pytest.mark.serial
@pytest.mark.slow
def test_the_selftest_result_and_the_diagnostics_bundle_carry_the_priority(
    registry_factory: Callable[..., DeviceRegistry],  # noqa: F811
    tmp_path: Path,
    isolated_logging: None,  # noqa: ARG001, F811
) -> None:
    flush = configure_logging(tmp_path / "data", console_level="warning")
    registry = registry_factory(1)
    registry.start()
    wait_until(lambda: registry.snapshot("r0").health.packets_total > 20, 3.0)
    web = WebProbeResults(
        event_loop_delay_max_ms=3.0,
        ping_interval_max_ms=120.0,
        ping_age_max_ms=20.0,
        telemetry_subscribed_throughout=True,
        control_pinging_throughout=True,
        page_visible_throughout=True,
    )
    test, result = run_selftest(registry, tmp_path, 10.0, web)
    assert result.process_priority == (NOT_APPLICABLE if not WINDOWS else result.process_priority)
    if WINDOWS:
        # This server runs inside the test process, which never set a class: the value is whatever
        # the process was started with (a GitHub Windows runner starts its steps at below normal).
        assert result.process_priority in _WINDOWS_CLASSES
    stored = json.loads(Path(result.path).read_text(encoding="utf-8"))
    assert stored["process_priority"] == result.process_priority
    assert result.to_json()["process_priority"] == result.process_priority
    assert test.latest() is not None
    assert test.latest().process_priority == result.process_priority  # type: ignore[union-attr]

    path = export_diagnostics(
        registry, data_dir=tmp_path / "data", context=context(registry), note=None
    )
    flush()
    manifest = json.loads(members(path)["manifest.json"])
    assert manifest["environment"]["process_priority"] == (
        NOT_APPLICABLE if not WINDOWS else manifest["environment"]["process_priority"]
    )
    if WINDOWS:
        assert manifest["environment"]["process_priority"] in _WINDOWS_CLASSES


# -- Windows only: the real processes -------------------------------------------------------------

windows_only = pytest.mark.skipif(
    not WINDOWS, reason="process priority classes exist only on Windows"
)


class _ProcessEntry32(ctypes.Structure):
    _fields_ = [
        ("dwSize", ctypes.c_uint32),
        ("cntUsage", ctypes.c_uint32),
        ("th32ProcessID", ctypes.c_uint32),
        ("th32DefaultHeapID", ctypes.c_void_p),
        ("th32ModuleID", ctypes.c_uint32),
        ("cntThreads", ctypes.c_uint32),
        ("th32ParentProcessID", ctypes.c_uint32),
        ("pcPriClassBase", ctypes.c_int32),
        ("dwFlags", ctypes.c_uint32),
        ("szExeFile", ctypes.c_wchar * 260),
    ]


def _kernel32() -> Any:
    from ctypes import wintypes  # noqa: PLC0415

    kernel32: Any = ctypes.WinDLL("kernel32", use_last_error=True)  # type: ignore[attr-defined]
    kernel32.OpenProcess.argtypes = (wintypes.DWORD, wintypes.BOOL, wintypes.DWORD)
    kernel32.OpenProcess.restype = wintypes.HANDLE
    kernel32.GetPriorityClass.argtypes = (wintypes.HANDLE,)
    kernel32.GetPriorityClass.restype = wintypes.DWORD
    kernel32.CloseHandle.argtypes = (wintypes.HANDLE,)
    kernel32.CloseHandle.restype = wintypes.BOOL
    kernel32.CreateToolhelp32Snapshot.argtypes = (wintypes.DWORD, wintypes.DWORD)
    kernel32.CreateToolhelp32Snapshot.restype = wintypes.HANDLE
    kernel32.Process32FirstW.argtypes = (wintypes.HANDLE, ctypes.POINTER(_ProcessEntry32))
    kernel32.Process32FirstW.restype = wintypes.BOOL
    kernel32.Process32NextW.argtypes = (wintypes.HANDLE, ctypes.POINTER(_ProcessEntry32))
    kernel32.Process32NextW.restype = wintypes.BOOL
    return kernel32


def priority_class_of(pid: int) -> int:
    """GetPriorityClass of a process, read with PROCESS_QUERY_LIMITED_INFORMATION only."""
    kernel32 = _kernel32()
    handle = kernel32.OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, False, pid)
    assert handle, f"OpenProcess({pid}) failed: error {ctypes.get_last_error()}"  # type: ignore[attr-defined]
    try:
        code = int(kernel32.GetPriorityClass(handle))
    finally:
        kernel32.CloseHandle(handle)
    assert code != 0, f"GetPriorityClass({pid}) failed: error {ctypes.get_last_error()}"  # type: ignore[attr-defined]
    return code


def descendants_of(pid: int) -> list[int]:
    """Every process below `pid` (children, their children ...), from a Toolhelp snapshot."""
    kernel32 = _kernel32()
    snapshot = kernel32.CreateToolhelp32Snapshot(TH32CS_SNAPPROCESS, 0)
    assert snapshot not in (None, -1, 0xFFFFFFFFFFFFFFFF), "CreateToolhelp32Snapshot failed"
    parents: dict[int, int] = {}
    try:
        entry = _ProcessEntry32()
        entry.dwSize = ctypes.sizeof(_ProcessEntry32)
        more = kernel32.Process32FirstW(snapshot, ctypes.byref(entry))
        while more:
            parents[int(entry.th32ProcessID)] = int(entry.th32ParentProcessID)
            more = kernel32.Process32NextW(snapshot, ctypes.byref(entry))
    finally:
        kernel32.CloseHandle(snapshot)
    found: list[int] = []
    frontier = [pid]
    while frontier:
        current = frontier.pop()
        for child, parent in parents.items():
            if parent == current and child not in found and child != pid:
                found.append(child)
                frontier.append(child)
    return found


@pytest.fixture
def server_processes() -> Iterator[list[ServerProcess]]:
    started: list[ServerProcess] = []
    yield started
    for process in started:
        process.kill()


def start_server(
    tmp_path: Path, started: list[ServerProcess], setting: str | None
) -> tuple[ServerProcess, int]:
    """A `--sim` server; returns it and the id of its real interpreter process."""
    server_section = {"process_priority": setting} if setting else {}
    config = write_config(
        tmp_path / "cfg" / "config.yaml",
        config_document(robots=[robot_entry("r0", "127.0.0.1")], server=server_section),
    )
    process = ServerProcess(tmp_path, "--sim", config=config)
    started.append(process)
    process.wait_healthy()
    # On Windows the launcher's pid is Popen.pid; the server writes the real interpreter's own.
    info = json.loads((process.data_dir / "state" / "server.json").read_text(encoding="utf-8"))
    return process, int(info["pid"])


@windows_only
@pytest.mark.serial
@pytest.mark.parametrize(
    ("setting", "expected"),
    [(None, ABOVE_NORMAL), ("above_normal", ABOVE_NORMAL), ("high", HIGH), ("normal", NORMAL)],
)
def test_a_real_server_and_its_simulator_run_at_the_configured_class(
    tmp_path: Path, server_processes: list[ServerProcess], setting: str | None, expected: int
) -> None:
    # UNVERIFIED until the Windows runner: written without a Windows machine to run it on.
    _server, real_pid = start_server(tmp_path, server_processes, setting)
    assert priority_class_of(real_pid) == expected
    simulators: list[int] = []

    def found() -> bool:
        simulators[:] = descendants_of(real_pid)
        return bool(simulators)

    wait_until(found, 10.0, "a simulator process below the server")
    # the launcher and the real interpreter of the simulator both carry the class
    for pid in simulators:
        assert priority_class_of(pid) == expected, f"process {pid}"
    time.sleep(0.2)
    assert priority_class_of(real_pid) == expected  # still in force a moment later


@windows_only
@pytest.mark.serial
def test_the_server_never_runs_in_the_real_time_class(
    tmp_path: Path, server_processes: list[ServerProcess]
) -> None:
    # UNVERIFIED until the Windows runner.
    _server, real_pid = start_server(tmp_path, server_processes, "high")
    assert priority_class_of(real_pid) != 0x100
    assert all(priority_class_of(pid) != 0x100 for pid in descendants_of(real_pid))
