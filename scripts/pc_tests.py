"""Run the test suite on the bench PC and write a results file to upload by hand.

Usage: scripts\\test.bat [--quick] [--browser] [--workers N] [--soak MINUTES] [--tests PATH...]
(scripts/test.sh elsewhere)

Runs on the system's Python 3.14 with the standard library only. It creates or updates its own
environment, `.venv-test`, from `requirements-dev.lock` (the dashboard's `.venv` is never touched),
runs the Python suite as `scripts/run_tests.py` does (the parallel part, then the `serial` part
alone), and with `--browser` also the frontend checks and both Playwright suites. With
`--soak MINUTES` it also runs soak S1 for that long and S3 for 20 cycles. Each test that failed is
run once more alone, and the results file says "failed again alone" or "passed alone" beside it.

The results file (`data/test-results/test-results-<time>.txt`) is what the owner uploads by hand,
so it must be enough to diagnose a failure without a second run, and it must be safe to hand on:
every line of it passes through `Scrubber` (see there for what is removed).

Safety: it refuses to start while the dashboard server is running, and every test process runs with
the network guard of `tests/netguard.py`, which refuses any connection to a non-loopback address.
It lives in `scripts/` like `run_tests.py`: it is a developer tool, not part of the running
product, and nothing under `backend/` imports it.
"""

from __future__ import annotations

import argparse
import contextlib
import getpass
import hashlib
import json
import locale
import os
import platform
import re
import shutil
import socket
import statistics
import subprocess
import sys
import tempfile
import threading
import time
import traceback
import xml.etree.ElementTree as ET
import zipfile
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from backend.tools._common import (  # noqa: E402
    EXIT_BAD_OPTIONS,
    EXIT_FAILED,
    EXIT_INTERNAL,
    EXIT_INTERRUPTED,
    EXIT_OK,
    EXIT_RUNNING,
    check_python,
    default_data_dir,
    running_message,
    say,
    server_running,
)

WINDOWS = sys.platform == "win32"
VENV_DIR = ROOT / ".venv-test"
LOCK_FILE = ROOT / "requirements-dev.lock"
STAMP_NAME = "cr3-lock.sha256"
# Ruling 154(b): for the tool's own tests only. Names an existing environment (a `venv` folder);
# the tool then neither creates `.venv-test` nor installs into anything, and says so in the report.
EXISTING_ENV_VARIABLE = "CR3_PC_TESTS_ONLY_FOR_ITS_OWN_TESTS_SKIP_SETUP_USE_ENV"
MAX_WORKERS = 8
SITE_DIR = ROOT / "tests" / "netguard_site"
GRACE_AFTER_INTERRUPT_S = 5.0
MAX_FAILURE_TEXT = 60_000
MAX_LISTED = 200
MAX_REPORT_BYTES = 14_500_000  # the report of a run with 200 failures stays under 15 MB
MAX_ZIP_BYTES = 50_000_000
SLOWEST_LISTED = 50
NEAR_LIMIT_S = 40.0  # a test this slow is near the 60 s limit of `pyproject.toml`
MAX_RERUNS = 25  # each in a process of its own
RERUN_BUDGET_S = 1200.0
SOAK_CYCLES = 20
PLUGIN_NAME = "cr3_report_plugin"
SOAK_FILES = (
    ("S1 (the session)", "tests/soak/test_session.py", "SOAK_MINUTES"),
    ("S3 (start and exit)", "tests/soak/test_start_exit.py", "SOAK_CYCLES"),
)

# The pytest plugin every Python step loads (`-p cr3_report_plugin`, from a temporary folder put on
# PYTHONPATH, so nothing in the repository changes). It writes one JSON line per test phase to a
# file of its own per process (`CR3_REPORT_DIR`): the duration, the text of a failure, every report
# section (the stall section of `tests/conftest.py` and whatever a fixture attached) and every
# property a test recorded. A JUnit file holds none of the sections.
PLUGIN_SOURCE = """\
import json
import os


def _path():
    return os.path.join(os.environ["CR3_REPORT_DIR"], "records-%d.jsonl" % os.getpid())


def pytest_runtest_logreport(report):
    if "CR3_REPORT_DIR" not in os.environ:
        return
    failed = report.outcome == "failed"
    reason = ""
    if report.outcome == "skipped":
        longrepr = report.longrepr
        reason = str(longrepr[2] if isinstance(longrepr, tuple) else longrepr)
    row = {
        "nodeid": report.nodeid,
        "when": report.when,
        "outcome": report.outcome,
        "duration": report.duration,
        "reason": reason,
        "wasxfail": getattr(report, "wasxfail", None),
        "text": report.longreprtext if failed else "",
        "sections": [[str(a), str(b)] for a, b in report.sections] if failed else [],
        "props": [[str(a), str(b)] for a, b in report.user_properties],
    }
    with open(_path(), "a", encoding="utf-8") as handle:
        handle.write(json.dumps(row) + "\\n")
"""


@dataclass
class Failure:
    """One failed test with its full output."""

    name: str
    text: str
    nodeid: str = ""
    duration_s: float | None = None
    sections: list[tuple[str, str]] = field(default_factory=list)
    again: str = ""  # "", "failed again alone", "passed alone" or "not run again: why"
    again_text: str = ""
    step_index: int = -1


@dataclass
class StepResult:
    """What one test step did."""

    name: str
    command: str
    code: int | None = None
    passed: int = 0
    failed: int = 0
    skipped: int = 0
    duration_s: float = 0.0
    failures: list[Failure] = field(default_factory=list)
    skipped_names: list[str] = field(default_factory=list)
    times_s: list[tuple[str, float]] = field(default_factory=list)  # every test and its time
    properties: dict[str, list[tuple[str, str]]] = field(default_factory=dict)
    junit: Path | None = None
    python_pytest: bool = False  # run through the plugin: failures can be run again alone
    tail: list[str] = field(default_factory=list)
    note: str = ""
    ok: bool = False


class StepFailed(Exception):
    """A set-up step failed; the run stops with exit code 1."""


# -- small helpers ---------------------------------------------------------------------------------


def default_workers(cores: int | None) -> int:
    """Half the logical cores, at least 1 and at most 8 (the project's own setting)."""
    return max(1, min(MAX_WORKERS, (cores or 2) // 2))


def venv_python() -> Path:
    """The interpreter of `.venv-test`."""
    return VENV_DIR / ("Scripts/python.exe" if WINDOWS else "bin/python")


def quote(argv: list[str]) -> str:
    """A command line for the report."""
    return " ".join(f'"{a}"' if (" " in a or not a) else a for a in argv)


def kill_tree(process: subprocess.Popen[str]) -> None:
    """End a child and everything it started (a venv's python.exe on Windows is a launcher)."""
    if process.poll() is not None:
        return
    if WINDOWS:
        subprocess.run(
            ["taskkill", "/PID", str(process.pid), "/T", "/F"],
            capture_output=True,
            check=False,
        )
    else:
        process.kill()


def run_streamed(
    argv: list[str], cwd: Path, env: dict[str, str], lines: list[str] | None = None
) -> int:
    """Run a program, echoing its output as it arrives (and keeping it in `lines`)."""
    program = shutil.which(argv[0]) or argv[0]
    try:
        process = subprocess.Popen(
            [program, *argv[1:]],
            cwd=cwd,
            env=env,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
            encoding="utf-8",
            errors="replace",
        )
    except OSError as error:
        say(f"Could not start {argv[0]}: {error}")
        return 127
    assert process.stdout is not None
    try:
        for line in process.stdout:
            text = line.rstrip("\r\n")
            say(text)
            if lines is not None:
                lines.append(text)
        return process.wait()
    except KeyboardInterrupt:
        # The child shares the console and got the same Ctrl+C: give it time to stop itself.
        deadline = time.perf_counter() + GRACE_AFTER_INTERRUPT_S
        while process.poll() is None and time.perf_counter() < deadline:
            time.sleep(0.1)
        kill_tree(process)
        process.wait()
        raise


def capture(argv: list[str], cwd: Path = ROOT) -> str | None:
    """Output of a read-only program, or None if it is missing or fails."""
    program = shutil.which(argv[0])
    if program is None:
        return None
    try:
        done = subprocess.run(
            [program, *argv[1:]],
            cwd=cwd,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=30,
            check=False,
            stdin=subprocess.DEVNULL,
        )
    except OSError, subprocess.TimeoutExpired:
        return None
    return done.stdout.strip() if done.returncode == 0 else None


def sha256_of(*paths: Path) -> str:
    """Hash of the contents of some files."""
    digest = hashlib.sha256()
    for path in paths:
        digest.update(path.read_bytes())
    return digest.hexdigest()


# -- machine facts ---------------------------------------------------------------------------------


def cpu_model() -> str:
    """The processor's name, as far as the standard library can tell."""
    if WINDOWS:
        try:
            import winreg  # noqa: PLC0415

            key = winreg.OpenKey(
                winreg.HKEY_LOCAL_MACHINE, r"HARDWARE\DESCRIPTION\System\CentralProcessor\0"
            )
            with key:
                return str(winreg.QueryValueEx(key, "ProcessorNameString")[0]).strip()
        except OSError:
            return platform.processor() or "unknown"
    try:
        for line in (
            Path("/proc/cpuinfo").read_text(encoding="utf-8", errors="replace").splitlines()
        ):
            if line.lower().startswith("model name"):
                return line.split(":", 1)[1].strip()
    except OSError:
        pass
    return platform.processor() or "unknown"


def priority_class() -> str:
    """The priority class (Windows) or niceness (elsewhere) of this tool and its children."""
    if WINDOWS:
        try:
            import ctypes  # noqa: PLC0415

            kernel32 = ctypes.windll.kernel32  # type: ignore[attr-defined,unused-ignore]
            kernel32.GetCurrentProcess.restype = ctypes.c_void_p
            kernel32.GetPriorityClass.argtypes = [ctypes.c_void_p]
            value = int(kernel32.GetPriorityClass(kernel32.GetCurrentProcess()))
        except OSError, AttributeError:
            return "unknown"
        names = {
            0x20: "NORMAL",
            0x40: "IDLE",
            0x4000: "BELOW_NORMAL",
            0x8000: "ABOVE_NORMAL",
            0x80: "HIGH",
            0x100: "REALTIME",
        }
        return names.get(value, f"0x{value:x}")
    try:
        return f"nice {os.getpriority(os.PRIO_PROCESS, 0)}"
    except OSError:
        return "unknown"


def machine_facts() -> list[tuple[str, str]]:
    """Facts that explain timing behaviour and say which code was tested."""
    facts = [
        ("System", platform.platform()),
        ("CPU", cpu_model()),
        ("Logical cores", str(os.cpu_count())),
        ("Python (tool)", platform.python_version()),
        ("Node", capture(["node", "--version"]) or "not found"),
        ("npm", capture(["npm", "--version"]) or "not found"),
        ("Process priority", priority_class()),
    ]
    if WINDOWS:
        facts.insert(1, ("Windows edition", platform.win32_edition()))
    commit = capture(["git", "rev-parse", "HEAD"])
    if commit is None:
        facts.append(("Git commit", "unknown (git not available)"))
    else:
        tag = capture(["git", "describe", "--tags", "--exact-match"]) or "no tag"
        changed = capture(["git", "status", "--porcelain", "--untracked-files=no"])
        state = "clean" if changed == "" else "NOT CLEAN: tracked files are modified"
        facts.append(("Git commit", f"{commit} ({tag})"))
        facts.append(("Checkout", state))
    return facts


# -- what the file must never hold ---------------------------------------------------------------


def _safe(call: Callable[[], str]) -> str | None:
    """The result of a no-argument call that may raise, or None."""
    try:
        return call()
    except Exception:  # noqa: BLE001 - getuser() can raise when no account name is set
        return None


class Scrubber:
    """Removes what must not be in a file that is uploaded by hand and may be read by others.

    Applied to every line of the results file and of every text member of the zip, once, at the
    end, so that no section can forget it. What is replaced:

    * the checkout's own path (written with `/`, with `\\`, and with doubled `\\` as JSON writes
      it) by nothing: paths become relative to the checkout;
    * the home directory (`Path.home()`, `HOME`, `USERPROFILE`, `HOMEDRIVE` + `HOMEPATH`) by `~`;
    * any other `C:\\Users\\<name>`, `/home/<name>` or `/Users/<name>` (another account, or the
      8.3 short form of this one) by `~user`;
    * the account's name (`getpass.getuser()`, `USER`, `USERNAME`, `LOGNAME`) as a whole word by
      `<user>`, and the machine's name (`socket.gethostname()`, `platform.node()`,
      `COMPUTERNAME`, `HOSTNAME`) as a whole word by `<host>`;
    * every IPv4 address other than loopback (`127.x`) and `0.0.0.0` by `<ip>`, every
      link-local or full IPv6 address by `<ip6>`, every MAC address by `<mac>`.

    Names shorter than three characters are not replaced as words (that would damage the text);
    the paths that contain them are still replaced.
    """

    def __init__(self, root: Path = ROOT) -> None:
        self._root_forms = self._forms([str(root), str(root.resolve())])
        home_values = [str(Path.home())]
        for key in ("HOME", "USERPROFILE"):
            if os.environ.get(key):
                home_values.append(os.environ[key])
        if os.environ.get("HOMEDRIVE") and os.environ.get("HOMEPATH"):
            home_values.append(os.environ["HOMEDRIVE"] + os.environ["HOMEPATH"])
        if WINDOWS:
            home_values += self._short_forms_of(home_values)
        self._home_forms = self._forms(home_values)
        names = self._names(
            [
                _safe(getpass.getuser),
                os.environ.get("USER"),
                os.environ.get("USERNAME"),
                os.environ.get("LOGNAME"),
            ]
        )
        hosts = self._names(
            [
                _safe(socket.gethostname),
                _safe(platform.node),
                os.environ.get("COMPUTERNAME"),
                os.environ.get("HOSTNAME"),
            ]
        )
        hosts |= {h.split(".")[0] for h in hosts if "." in h and len(h.split(".")[0]) >= 3}
        # Ruling 155(f): the 8.3 short form of the account name (`LONGNA~1`) wherever it stands.
        self._user_re = self._word_re(names | {short for n in names for short in self._short(n)})
        self._host_re = self._word_re(hosts)

    @staticmethod
    def _names(values: list[str | None]) -> set[str]:
        return {v.strip() for v in values if v and len(v.strip()) >= 3}

    @staticmethod
    def _short(name: str) -> set[str]:
        """The 8.3 short forms `NAME~1` to `NAME~9` that Windows may give a long account name:
        its first six characters without blanks and dots, upper-cased (the match ignores case)."""
        base = re.sub(r"[\s.]", "", name)[:6]
        return {f"{base}~{n}" for n in range(1, 10)} if len(base) >= 3 else set()

    @staticmethod
    def _short_forms_of(paths: list[str]) -> list[str]:  # pragma: windows-only
        """Each path as `GetShortPathNameW` writes it (Windows only; a path it cannot answer for
        is left out)."""
        import ctypes  # noqa: PLC0415

        found: list[str] = []
        for path in paths:
            try:
                buffer = ctypes.create_unicode_buffer(32768)
                size = ctypes.windll.kernel32.GetShortPathNameW(path, buffer, 32768)  # type: ignore[attr-defined,unused-ignore]
            except AttributeError, OSError:
                continue
            if 0 < size < 32768 and buffer.value:
                found.append(buffer.value)
        return found

    @staticmethod
    def _word_re(names: set[str]) -> re.Pattern[str] | None:
        if not names:
            return None
        ordered = sorted(names, key=len, reverse=True)
        joined = "|".join(re.escape(n) for n in ordered)
        return re.compile(rf"(?<![A-Za-z0-9_])(?:{joined})(?![A-Za-z0-9_])", re.IGNORECASE)

    @staticmethod
    def _forms(paths: list[str]) -> list[str]:
        """Each path as it may appear in text: native, with `/`, with doubled `\\`."""
        forms: set[str] = set()
        for raw in paths:
            path = raw.rstrip("\\/")
            if len(path) < 3:
                continue
            forms |= {path, path.replace("\\", "/"), path.replace("\\", "\\\\")}
        return sorted(forms, key=len, reverse=True)

    _OTHER_HOME = re.compile(
        r"(?i)(?:[A-Za-z]:[\\/]+Users|/home|/Users)[\\/]+[^\\/\s'\"<>:|*?,;)\]]+"
    )
    _IPV4 = re.compile(r"(?<![\d.])(?:\d{1,3}\.){3}\d{1,3}(?![\d.])")
    _IPV6 = re.compile(
        r"(?i)(?<![0-9a-f:])(?:(?:[0-9a-f]{1,4}:){7}[0-9a-f]{1,4}|fe80:[0-9a-f:]*)(?![0-9a-f:])"
    )
    _MAC = re.compile(r"(?i)(?<![0-9a-f:-])(?:[0-9a-f]{2}[:-]){5}[0-9a-f]{2}(?![0-9a-f:-])")

    def text(self, value: str) -> str:
        """The text with everything above replaced."""
        for form in self._root_forms:
            value = re.sub(re.escape(form) + r"[\\/]+", "", value, flags=re.IGNORECASE)
            value = re.sub(re.escape(form) + r"(?!\w)", ".", value, flags=re.IGNORECASE)
        for form in self._home_forms:
            value = re.sub(re.escape(form) + r"(?!\w)", "~", value, flags=re.IGNORECASE)
        value = self._OTHER_HOME.sub("~user", value)
        if self._user_re is not None:
            value = self._user_re.sub("<user>", value)
        if self._host_re is not None:
            value = self._host_re.sub("<host>", value)
        value = self._IPV6.sub("<ip6>", value)
        value = self._MAC.sub("<mac>", value)
        return self._IPV4.sub(self._ipv4, value)

    @staticmethod
    def _ipv4(match: re.Match[str]) -> str:
        text = match.group(0)
        if any(int(part) > 255 for part in text.split(".")):
            return text  # a version number, not an address
        if text.startswith("127.") or text == "0.0.0.0":
            return text
        return "<ip>"


# -- measurements before the first test ------------------------------------------------------------


def _spread(samples_ms: list[float]) -> str:
    ordered = sorted(samples_ms)
    p99 = ordered[min(len(ordered) - 1, int(0.99 * len(ordered)))]
    return (
        f"median {statistics.median(ordered):.3f} ms, 99th percentile {p99:.3f} ms, "
        f"largest {ordered[-1]:.3f} ms ({len(ordered)} samples)"
    )


def timer_facts() -> list[tuple[str, str]]:
    """What a 1 ms sleep and a 1 ms timed wait really take here (1,000 of each), and the clock."""
    sleeps: list[float] = []
    for _ in range(1000):
        began = time.perf_counter()
        time.sleep(0.001)
        sleeps.append((time.perf_counter() - began) * 1000.0)
    event = threading.Event()
    waits: list[float] = []
    for _ in range(1000):
        began = time.perf_counter()
        event.wait(0.001)
        waits.append((time.perf_counter() - began) * 1000.0)
    info = time.get_clock_info("perf_counter")
    steps: list[int] = []
    last = time.perf_counter_ns()
    while len(steps) < 200:
        now = time.perf_counter_ns()
        if now != last:
            steps.append(now - last)
            last = now
    clock = (
        f"declared resolution {info.resolution:g} s; smallest step seen {min(steps)} ns, "
        f"implementation {info.implementation}"
    )
    return [
        ("time.sleep(0.001), really slept", _spread(sleeps)),
        ("Event.wait(0.001), really waited", _spread(waits)),
        ("perf_counter", clock),
    ]


def windows_facts() -> list[tuple[str, str]]:
    """Facts only Windows can give, each read on its own: one that fails is `unknown (why)`.

    Every call here is `ctypes` against ntdll, kernel32 or user32; none of it can run elsewhere.
    """
    import ctypes  # noqa: PLC0415
    from ctypes import wintypes  # noqa: PLC0415

    facts: list[tuple[str, str]] = []

    def dll(name: str) -> Any:
        return ctypes.WinDLL(name, use_last_error=True)  # type: ignore[attr-defined,unused-ignore]

    def record(label: str, read: Callable[[], str]) -> None:
        try:
            facts.append((label, read()))
        except Exception as error:  # noqa: BLE001 - one unreadable fact must not stop the others
            facts.append((label, f"unknown ({error!r})"))

    def version() -> str:
        info = sys.getwindowsversion()  # type: ignore[attr-defined,unused-ignore]
        text = f"{info.major}.{info.minor} build {info.build}"
        try:
            import winreg  # noqa: PLC0415

            path = r"SOFTWARE\Microsoft\Windows NT\CurrentVersion"
            with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, path) as key:
                for name in ("ProductName", "DisplayVersion", "UBR"):
                    with contextlib.suppress(OSError):
                        text += f", {name} {winreg.QueryValueEx(key, name)[0]}"
        except OSError as error:
            text += f" (registry names unknown: {error!r})"
        return text

    def timer() -> str:
        lowest, highest, current = wintypes.ULONG(), wintypes.ULONG(), wintypes.ULONG()
        code = dll("ntdll").NtQueryTimerResolution(
            ctypes.byref(lowest), ctypes.byref(highest), ctypes.byref(current)
        )
        if code != 0:
            raise OSError(f"NtQueryTimerResolution returned {code}")
        return (
            f"in force {current.value / 10000:.3f} ms (finest {highest.value / 10000:.3f} ms, "
            f"coarsest {lowest.value / 10000:.3f} ms)"
        )

    def power_plan() -> str:
        plan = capture(["powercfg", "/getactivescheme"])
        if not plan:
            raise OSError("powercfg /getactivescheme gave nothing")
        return plan

    def battery() -> str:
        class PowerStatus(ctypes.Structure):
            _fields_ = (
                ("ACLineStatus", ctypes.c_ubyte),
                ("BatteryFlag", ctypes.c_ubyte),
                ("BatteryLifePercent", ctypes.c_ubyte),
                ("SystemStatusFlag", ctypes.c_ubyte),
                ("BatteryLifeTime", wintypes.DWORD),
                ("BatteryFullLifeTime", wintypes.DWORD),
            )

        status = PowerStatus()
        if not dll("kernel32").GetSystemPowerStatus(ctypes.byref(status)):
            raise OSError("GetSystemPowerStatus failed")
        if status.ACLineStatus not in (0, 1):
            raise OSError(f"GetSystemPowerStatus gave ACLineStatus {status.ACLineStatus}")
        line = "on battery" if status.ACLineStatus == 0 else "on mains power"
        if status.BatteryFlag == 128:
            return f"{line}; no battery"
        return f"{line}; battery {status.BatteryLifePercent} %"

    def memory() -> str:
        class MemoryStatus(ctypes.Structure):
            _fields_ = (
                ("dwLength", wintypes.DWORD),
                ("dwMemoryLoad", wintypes.DWORD),
                ("ullTotalPhys", ctypes.c_ulonglong),
                ("ullAvailPhys", ctypes.c_ulonglong),
                ("ullTotalPageFile", ctypes.c_ulonglong),
                ("ullAvailPageFile", ctypes.c_ulonglong),
                ("ullTotalVirtual", ctypes.c_ulonglong),
                ("ullAvailVirtual", ctypes.c_ulonglong),
                ("ullAvailExtendedVirtual", ctypes.c_ulonglong),
            )

        status = MemoryStatus()
        status.dwLength = ctypes.sizeof(status)
        if not dll("kernel32").GlobalMemoryStatusEx(ctypes.byref(status)):
            raise OSError("GlobalMemoryStatusEx failed")
        gib = 2**30
        return (
            f"total {status.ullTotalPhys / gib:.1f} GiB, free {status.ullAvailPhys / gib:.1f} GiB"
        )

    def console() -> str:
        kernel32 = dll("kernel32")
        if os.environ.get("WT_SESSION"):
            host = "Windows Terminal"
        elif os.environ.get("TERM_PROGRAM"):
            host = os.environ["TERM_PROGRAM"]
        else:
            host = "host unknown (neither WT_SESSION nor TERM_PROGRAM is set; maybe conhost.exe)"
        return (
            f"{host}; input code page {kernel32.GetConsoleCP()}, "
            f"output code page {kernel32.GetConsoleOutputCP()}; "
            f"stdout encoding {getattr(sys.stdout, 'encoding', None)}"
        )

    def display() -> str:
        user32 = dll("user32")
        with contextlib.suppress(AttributeError):
            user32.SetProcessDPIAware()
        width, height = user32.GetSystemMetrics(0), user32.GetSystemMetrics(1)
        dpi = 96
        with contextlib.suppress(AttributeError):
            dpi = int(user32.GetDpiForSystem())
        return f"{width} x {height} pixels, scale {dpi * 100 // 96} % ({dpi} dpi)"

    def system_locale() -> str:
        buffer = ctypes.create_unicode_buffer(85)
        dll("kernel32").GetUserDefaultLocaleName(buffer, 85)
        if not buffer.value:
            raise OSError("GetUserDefaultLocaleName gave an empty name")
        return buffer.value

    record("Windows version and build", version)
    record("Timer resolution in force", timer)
    record("Power plan", power_plan)
    record("Battery", battery)
    record("Memory", memory)
    record("Console host", console)
    record("Display", display)
    record("Windows locale name", system_locale)
    return facts


def other_os_facts() -> list[tuple[str, str]]:
    """The same questions where they can be answered without Windows (best effort).

    Ruling 154(b), M7 11.2 row 6: every fact that cannot be read here still has its line, and
    says `unknown (why)`; a value that is only a fallback says why it is one.
    """
    why = f"not Windows ({sys.platform}); only Windows reports it"
    facts: list[tuple[str, str]] = [
        ("Windows version and build", f"unknown ({why})"),
        ("Timer resolution in force", f"unknown ({why}: NtQueryTimerResolution)"),
        ("Power plan", f"unknown ({why}: powercfg)"),
        ("Battery", f"unknown ({why}: GetSystemPowerStatus)"),
    ]
    try:
        facts.append(
            ("Clock resolution", f"clock_getres {time.clock_getres(time.CLOCK_MONOTONIC):g} s")
        )
    except (AttributeError, OSError) as error:
        facts.append(("Clock resolution", f"unknown (clock_getres is not available: {error!r})"))
    try:
        values: dict[str, int] = {}
        for line in Path("/proc/meminfo").read_text(encoding="utf-8").splitlines():
            key, _, rest = line.partition(":")
            values[key] = int(rest.split()[0])
        total, available = values["MemTotal"] / 2**20, values["MemAvailable"] / 2**20
        facts.append(("Memory", f"total {total:.1f} GiB, available {available:.1f} GiB"))
    except (OSError, KeyError, ValueError, IndexError) as error:
        facts.append(("Memory", f"unknown (/proc/meminfo could not be read: {error!r})"))
    facts.append(("Console host", f"unknown ({why}: the console host and code pages)"))
    facts.append(
        (
            "Console streams",
            f"TERM {os.environ.get('TERM', 'unset')}; stdout encoding {sys.stdout.encoding}",
        )
    )
    if not has_display():
        facts.append(("Display", "unknown (no DISPLAY or WAYLAND_DISPLAY: no display to ask)"))
    else:
        screen = capture(["xrandr", "--current"])
        match = re.search(r"current (\d+) x (\d+)", screen or "")
        if match:
            facts.append(("Display", f"{match.group(1)} x {match.group(2)} pixels"))
        else:
            facts.append(("Display", "unknown (xrandr is missing or gave no screen size)"))
    return facts


def chromium_facts() -> list[tuple[str, str]]:
    """The Chromium version Playwright uses and the GPU's renderer name, asked of a real launch."""
    hardware = has_display()
    args = "['--ignore-gpu-blocklist']" if hardware else "['--disable-gpu']"
    script = (
        "import { chromium } from '@playwright/test';"
        f"const b = await chromium.launch({{ args: {args} }});"
        "const p = await b.newPage();"
        "const r = await p.evaluate(() => { const c = document.createElement('canvas');"
        "const g = c.getContext('webgl');"
        "const e = g && g.getExtension('WEBGL_debug_renderer_info');"
        "return e ? g.getParameter(e.UNMASKED_RENDERER_WEBGL) : 'no WebGL renderer reported'; });"
        "console.log('VERSION ' + b.version()); console.log('RENDERER ' + r); await b.close();"
    )
    text = capture(["node", "--input-type=module", "-e", script], ROOT / "tests" / "e2e")
    version = re.search(r"VERSION (.+)", text or "")
    renderer = re.search(r"RENDERER (.+)", text or "")
    mode = "real GPU requested" if hardware else "software, no display"
    return [
        ("Chromium (Playwright)", version.group(1).strip() if version else "unknown (no launch)"),
        (
            f"GPU renderer ({mode})",
            renderer.group(1).strip() if renderer else "unknown (no launch)",
        ),
    ]


def measured_facts(*, browser: bool) -> list[tuple[str, str]]:
    """Everything measured before the first test (M7 11.2 row 6)."""
    facts = timer_facts()
    facts += windows_facts() if WINDOWS else other_os_facts()
    try:
        usage = shutil.disk_usage(ROOT)
        gib = 2**30
        facts.append(
            ("Free disk space", f"{usage.free / gib:.1f} GiB of {usage.total / gib:.1f} GiB")
        )
    except OSError as error:
        facts.append(("Free disk space", f"unknown ({error!r})"))
    try:
        text = (
            f"{locale.getlocale()}; preferred encoding {locale.getencoding()}; "
            f"UTF-8 mode {sys.flags.utf8_mode}"
        )
        facts.append(("Locale", text))
    except (ValueError, OSError) as error:
        facts.append(("Locale", f"unknown ({error!r})"))
    text = str(ROOT)
    shape = (
        f"{len(text)} characters; contains a blank: {' ' in text}; "
        f"contains a character outside ASCII: {not text.isascii()}"
    )
    facts.append(("Checkout path", shape))
    if browser:
        facts += chromium_facts()
    return facts


# -- environment -----------------------------------------------------------------------------------


def clean_env() -> dict[str, str]:
    """The environment for installs and tools: the operator's own, with CI removed."""
    env = dict(os.environ)
    env.pop("CI", None)
    env["PYTHONUTF8"] = "1"
    env["PYTHONIOENCODING"] = "utf-8"
    env["PIP_DISABLE_PIP_VERSION_CHECK"] = "1"
    return env


def test_env(guard_log: Path, plugin_dir: Path, attach_dir: Path) -> dict[str, str]:
    """The environment of every test process: the network guard on, children included."""
    env = clean_env()
    paths = [p for p in env.get("PYTHONPATH", "").split(os.pathsep) if p]
    env["PYTHONPATH"] = os.pathsep.join([str(SITE_DIR), str(plugin_dir), *paths])
    env["CR3_REPORT_ATTACH_DIR"] = str(attach_dir)  # files a fixture puts here go into the zip
    env["CR3_NET_GUARD"] = "1"
    env["CR3_NET_GUARD_LOG"] = str(guard_log)
    env["CR3_PYTHON"] = str(venv_python())
    return env


def ensure_test_venv(env: dict[str, str], lines: list[str]) -> None:
    """Create or update `.venv-test` from the hashed lock file. Never touches `.venv`."""
    python = venv_python()
    if python.exists():
        probe = capture([str(python), "-c", "import sys; print(sys.version_info[:2] == (3, 14))"])
        if probe != "True":
            say("The test environment uses another Python version. Recreating it.")
            shutil.rmtree(VENV_DIR, ignore_errors=True)
    if not python.exists():
        say("Creating the test environment (.venv-test) ...")
        if run_streamed([sys.executable, "-m", "venv", str(VENV_DIR)], ROOT, env, lines) != 0:
            raise StepFailed("The test environment could not be created.")
    stamp = VENV_DIR / STAMP_NAME
    wanted = sha256_of(LOCK_FILE)
    have = stamp.read_text(encoding="utf-8").strip() if stamp.exists() else ""
    if have == wanted:
        say("Test environment (.venv-test) is up to date with requirements-dev.lock.")
        return
    say("Installing the test tools into .venv-test from requirements-dev.lock (hashes checked) ...")
    install = [str(python), "-m", "pip", "install", "--require-hashes", "-r", str(LOCK_FILE)]
    if run_streamed(install, ROOT, env, lines) != 0:
        raise StepFailed("Installing the test tools failed. Check the internet connection.")
    if run_streamed([str(python), "-m", "pip", "check"], ROOT, env, lines) != 0:
        raise StepFailed("The installed test tools are inconsistent (pip check failed).")
    stamp.write_text(wanted + "\n", encoding="utf-8")
    say("Test environment is ready.")


def node_major_wanted() -> str:
    """The Node.js major version in `frontend/.nvmrc`."""
    text = (ROOT / "frontend" / ".nvmrc").read_text(encoding="utf-8").strip()
    return text.lstrip("v").split(".")[0]


def check_node() -> None:
    """Node.js of the right major version, and npm, must work."""
    wanted = node_major_wanted()
    found = capture(["node", "--version"])
    if found is None or found.lstrip("v").split(".")[0] != wanted:
        raise StepFailed(
            f"Node.js {wanted} is needed for --browser (found: {found or 'none'}). "
            f"Install Node.js {wanted} from nodejs.org for your own account, then run this again."
        )
    if capture(["npm", "--version"]) is None:
        raise StepFailed("npm does not run. Reinstall Node.js from nodejs.org.")


def ensure_npm_packages(folder: Path, env: dict[str, str], lines: list[str]) -> None:
    """`npm ci` from the lock file unless `node_modules` already matches it."""
    modules = folder / "node_modules"
    stamp = modules / STAMP_NAME
    wanted = sha256_of(folder / "package-lock.json", folder / "package.json")
    have = stamp.read_text(encoding="utf-8").strip() if stamp.exists() else ""
    label = folder.relative_to(ROOT).as_posix()
    if have == wanted:
        say(f"npm packages of {label} are up to date.")
        return
    say(f"Installing npm packages of {label} from package-lock.json ...")
    if run_streamed(["npm", "ci", "--no-audit", "--no-fund"], folder, env, lines) != 0:
        raise StepFailed(f"npm ci failed in {label}. Check the internet connection.")
    stamp.write_text(wanted + "\n", encoding="utf-8")


def has_display() -> bool:
    """Whether a real GPU can be used for the browser: a desktop session."""
    if sys.platform in ("win32", "darwin"):
        return True
    return bool(os.environ.get("DISPLAY") or os.environ.get("WAYLAND_DISPLAY"))


# -- running and reading steps --------------------------------------------------------------------


def _cut(text: str, limit: int) -> str:
    """At most `limit` characters: a little of the start, mostly the end (where a failure is)."""
    if len(text) <= limit:
        return text
    head = limit // 4
    left_out = len(text) - limit
    return f"{text[:head]}\n[... {left_out} characters left out ...]\n{text[-(limit - head) :]}"


def read_junit(path: Path, result: StepResult) -> bool:
    """Fill a step's counts, times and failures from a JUnit file. False if it cannot be read."""
    try:
        root = ET.parse(path).getroot()
    except OSError, ET.ParseError:
        return False
    result.junit = path
    for case in root.iter("testcase"):
        name = f"{case.get('classname', '')}::{case.get('name', '')}".strip(":")
        try:
            seconds = float(case.get("time", "0") or 0)
        except ValueError:
            seconds = 0.0
        result.times_s.append((name, seconds))
        for prop in case.iter("property"):
            result.properties.setdefault(name, []).append(
                (prop.get("name", ""), prop.get("value", ""))
            )
        bad = case.find("failure")
        if bad is None:
            bad = case.find("error")
        skipped = case.find("skipped")
        if bad is not None:
            text = (bad.get("message") or "") + "\n" + (bad.text or "")
            result.failed += 1
            result.failures.append(Failure(name, _cut(text.strip(), MAX_FAILURE_TEXT), "", seconds))
        elif skipped is not None:
            result.skipped += 1
            reason = (skipped.get("message") or "").strip()
            result.skipped_names.append(f"{name} ({reason})" if reason else name)
        else:
            result.passed += 1
    return True


def read_records(folder: Path, result: StepResult) -> bool:
    """Fill a step from the plugin's records (`PLUGIN_SOURCE`). False if there are none."""
    rows: dict[tuple[str, str], dict[str, Any]] = {}
    for path in sorted(folder.glob("records-*.jsonl")):
        try:
            text = path.read_text(encoding="utf-8", errors="replace")
        except OSError:
            continue
        for line in text.splitlines():
            try:
                row = json.loads(line)
                rows[(row["nodeid"], row["when"])] = row  # the same report may arrive twice
            except ValueError, KeyError, TypeError:
                continue  # a line cut short by a process that was killed
    if not rows:
        return False
    tests: dict[str, list[dict[str, Any]]] = {}
    for (nodeid, _when), row in rows.items():
        tests.setdefault(nodeid, []).append(row)
    result.python_pytest = True
    for nodeid, phases in sorted(tests.items()):
        seconds = sum(float(r.get("duration") or 0.0) for r in phases)
        result.times_s.append((nodeid, seconds))
        # every phase carries the item's properties: take them from one (the call, if it ran)
        holder = next((r for r in phases if r["when"] == "call"), phases[0])
        props = [(k, v) for k, v in holder.get("props", [])]
        if props:
            result.properties[nodeid] = props
        bad = [r for r in phases if r["outcome"] == "failed"]
        skipped = [r for r in phases if r["outcome"] == "skipped"]
        if bad:
            parts = []
            for row in bad:
                label = "" if row["when"] == "call" else f"[during {row['when']}]\n"
                parts.append(label + row.get("text", ""))
            sections = [(a, b) for row in bad for a, b in row.get("sections", [])]
            result.failed += 1
            result.failures.append(
                Failure(
                    nodeid,
                    _cut("\n".join(parts).strip(), MAX_FAILURE_TEXT),
                    nodeid,
                    seconds,
                    sections,
                )
            )
        elif skipped:
            result.skipped += 1
            reason = (skipped[0].get("reason") or "").strip()
            if skipped[0].get("wasxfail") is not None:
                reason = f"xfail: {skipped[0]['wasxfail']}".strip()
            result.skipped_names.append(f"{nodeid} ({reason})" if reason else nodeid)
        else:
            result.passed += 1
    return True


def run_step(
    name: str,
    argv: list[str],
    cwd: Path,
    env: dict[str, str],
    *,
    junit: Path | None = None,
    records: Path | None = None,
    ok_codes: tuple[int, ...] = (0,),
    results: list[StepResult],
) -> StepResult:
    """Run one test step and record it in `results`."""
    result = StepResult(name=name, command=quote(argv))
    results.append(result)
    say()
    say(f"=== {name} ===")
    say(f"Command: {result.command}")
    lines: list[str] = []
    started = time.perf_counter()
    try:
        result.code = run_streamed(argv, cwd, env, lines)
    except KeyboardInterrupt:
        result.duration_s = time.perf_counter() - started
        result.note = "interrupted"
        result.tail = lines[-60:]
        if records is not None:
            read_records(records, result)  # what finished before the interrupt still counts
        raise
    result.duration_s = time.perf_counter() - started
    result.tail = lines[-60:]
    counted = records is not None and read_records(records, result)
    if not counted:
        counted = junit is not None and junit.exists() and read_junit(junit, result)
    elif junit is not None and junit.exists():
        result.junit = junit
    expected = junit is not None or records is not None
    if expected and not counted and result.code in ok_codes and result.code != 5:
        result.note = "no result file was written; counts are unknown"
    result.ok = result.code in ok_codes and result.failed == 0
    if result.code not in ok_codes and result.failed == 0:
        result.note = (result.note + " " if result.note else "") + f"exit code {result.code}"
    return result


def python_step(
    name: str,
    pytest_args: list[str],
    env: dict[str, str],
    work: Path,
    results: list[StepResult],
) -> StepResult:
    """One pytest run of `.venv-test`, through the report plugin (exit code 5, nothing selected,
    is not a failure)."""
    folder = work / f"records-{len(results)}"
    folder.mkdir(exist_ok=True)
    junit = work / f"pytest-{len(results)}.xml"
    argv = [
        str(venv_python()),
        "-m",
        "pytest",
        "-p",
        "no:cacheprovider",
        "-p",
        PLUGIN_NAME,
        *pytest_args,
        f"--junitxml={junit}",
    ]
    return run_step(
        name,
        argv,
        ROOT,
        {**env, "CR3_REPORT_DIR": str(folder)},
        junit=junit,
        records=folder,
        ok_codes=(0, 5),
        results=results,
    )


def pytest_steps(
    workers: int,
    quick: bool,
    targets: list[str],
    env: dict[str, str],
    work: Path,
    results: list[StepResult],
) -> None:
    """The two parts of `scripts/run_tests.py`, with a worker count chosen for this PC.
    `targets` (the `--tests` option) replace the whole suite; the markers still sort them."""
    extra = (
        ["-c", str(ROOT / "pyproject.toml"), "--rootdir", str(ROOT), *targets] if targets else []
    )
    python_step(
        f"Python tests, parallel part ({workers} workers)",
        ["-m", "not soak and not serial", "-n", str(workers), *extra],
        env,
        work,
        results,
    )
    if quick:
        return
    python_step(
        "Python tests, serial part (timing tests, alone)",
        ["-n", "0", "-m", "serial and not soak", *extra],
        env,
        work,
        results,
    )


def soak_steps(
    minutes: int, out_dir: Path, env: dict[str, str], work: Path, results: list[StepResult]
) -> None:
    """S1 for `minutes` and S3 for `SOAK_CYCLES` cycles, one command each (M7 8.6)."""
    out_dir.mkdir(parents=True, exist_ok=True)
    for label, relative, variable in SOAK_FILES:
        name = f"Soak {label}"
        if not (ROOT / relative).exists():
            say()
            say(f"=== {name} ===")
            say(f"{relative} is not in this checkout; the soak step cannot run.")
            results.append(
                StepResult(name=name, command="(not run)", note=f"{relative} does not exist")
            )
            continue
        value = minutes if variable == "SOAK_MINUTES" else SOAK_CYCLES
        python_step(
            name,
            ["-n", "0", "-m", "soak", relative],
            {**env, variable: str(value), "SOAK_OUT": str(out_dir)},
            work,
            results,
        )


def _rerun_cwd(nodeid: str, targets: list[str]) -> Path:
    """Where a node id can be found: the checkout, or beside a `--tests` path outside it."""
    relative = nodeid.split("::", 1)[0]
    if (ROOT / relative).exists():
        return ROOT
    for target in targets:
        path = Path(target.split("::", 1)[0]).resolve()
        base = path if path.is_dir() else path.parent
        if (base / relative).exists():
            return base
    return ROOT


def rerun_failures(
    results: list[StepResult], env: dict[str, str], work: Path, targets: list[str]
) -> None:
    """Run every failed Python test once more, alone in a process of its own (`-n 0`), and label
    it `failed again alone` or `passed alone`. This separates what Windows breaks from what a busy
    machine breaks, without calling anything load. At most `MAX_RERUNS` tests and `RERUN_BUDGET_S`
    seconds; the rest are labelled as not run again, with the reason."""
    pending = [f for r in results if r.python_pytest for f in r.failures if f.nodeid]
    if not pending:
        return
    say()
    say(f"=== Running {len(pending)} failed test(s) again, each alone ===")
    deadline = time.perf_counter() + RERUN_BUDGET_S
    for index, failure in enumerate(pending):
        if index >= MAX_RERUNS:
            failure.again = f"not run again (only the first {MAX_RERUNS} are)"
            continue
        if time.perf_counter() > deadline:
            failure.again = f"not run again (the {RERUN_BUDGET_S:.0f} s budget for it was used up)"
            continue
        folder = work / f"rerun-{index}"
        folder.mkdir(exist_ok=True)
        say(f"Again, alone: {failure.nodeid}")
        argv = [
            str(venv_python()),
            "-m",
            "pytest",
            "-p",
            "no:cacheprovider",
            "-p",
            PLUGIN_NAME,
            "-n",
            "0",
            "-m",
            "",
            failure.nodeid,
        ]
        cwd = _rerun_cwd(failure.nodeid, targets)
        if cwd != ROOT:  # a test outside the checkout (`--tests`): its ids are relative to there
            argv[-1:-1] = ["-c", str(ROOT / "pyproject.toml"), "--rootdir", str(ROOT)]
        code = run_streamed(argv, cwd, {**env, "CR3_REPORT_DIR": str(folder)})
        again = StepResult(name="again", command="")
        if not read_records(folder, again):
            failure.again = f"not run again (no result; exit code {code})"
        elif again.failures:
            failure.again = "failed again alone"
            first = again.failures[0]
            kept = [f"{a}\n{b}" for a, b in first.sections if a.startswith("process stalls")]
            failure.again_text = _cut("\n".join([first.text, *kept]), 6000)
        elif again.passed:
            failure.again = "passed alone"
        else:
            failure.again = "skipped alone"


def browser_steps(env: dict[str, str], work: Path, results: list[StepResult]) -> list[str]:
    """Frontend checks and both Playwright suites. Returns notes for the report."""
    notes: list[str] = []
    frontend = ROOT / "frontend"
    e2e = ROOT / "tests" / "e2e"
    for label, command in (
        ("Frontend typecheck", ["npm", "run", "typecheck"]),
        ("Frontend lint", ["npm", "run", "lint"]),
        ("Frontend format check", ["npm", "run", "format:check"]),
    ):
        run_step(label, command, frontend, env, results=results)
    unit = work / "vitest.xml"
    run_step(
        "Frontend unit tests (Vitest)",
        [
            "npm",
            "test",
            "--",
            "--reporter=default",
            "--reporter=junit",
            f"--outputFile.junit={unit}",
        ],
        frontend,
        env,
        junit=unit,
        results=results,
    )
    hardware = has_display()
    if hardware:
        notes.append("The @gpu browser tests ran on this PC's real GPU.")
    else:
        message = (
            "No display was found (DISPLAY and WAYLAND_DISPLAY are empty). "
            "The @gpu browser tests run on the software renderer (SwiftShader), not the real GPU."
        )
        say(message)
        notes.append(message)
    _playwright(
        "Browser tests (frontend), ",
        frontend,
        ["npm", "run", "e2e"],
        ["npm", "run", "e2e:gpu"],
        hardware,
        env,
        work,
        results,
    )
    _playwright(
        "Browser tests (tests/e2e), ",
        e2e,
        ["npx", "playwright", "test"],
        ["npx", "playwright", "test"],
        hardware,
        env,
        work,
        results,
    )
    return notes


def _playwright(
    label: str,
    folder: Path,
    soft: list[str],
    hard: list[str],
    hardware: bool,
    env: dict[str, str],
    work: Path,
    results: list[StepResult],
) -> None:
    """Run one Playwright suite: software projects, then the @gpu tests on the real GPU."""
    stem = re.sub(r"\W+", "-", label).strip("-").lower()

    def reporter(tag: str) -> tuple[list[str], Path, dict[str, str]]:
        path = work / f"{stem}-{tag}.xml"
        extra = {"PLAYWRIGHT_JUNIT_OUTPUT_FILE": str(path)}
        return [("--reporter=list,junit")], path, {**env, **extra}

    if hardware:
        flag, path, step_env = reporter("software")
        run_step(
            label + "all but @gpu",
            [*soft, "--", *flag] if soft[0] == "npm" else [*soft, *flag],
            folder,
            {**step_env, "PW_SKIP_GPU": "1"},
            junit=path,
            results=results,
        )
        flag, path, step_env = reporter("gpu")
        run_step(
            label + "@gpu on the real GPU",
            [*hard, "--", *flag] if hard[0] == "npm" else [*hard, *flag],
            folder,
            {**step_env, "PW_HW_GPU": "1"},
            junit=path,
            results=results,
        )
    else:
        flag, path, step_env = reporter("all")
        run_step(
            label + "all, @gpu on the software renderer",
            [*soft, "--", *flag] if soft[0] == "npm" else [*soft, *flag],
            folder,
            step_env,
            junit=path,
            results=results,
        )


# -- report ----------------------------------------------------------------------------------------

_UNITS = (
    "_ms",
    "_us",
    "_ns",
    "_s",
    "_mb",
    "_bytes",
    "_deg",
    "_mm",
    "_hz",
    "_pct",
    "_fraction",
)


@dataclass
class RunInfo:
    """Everything the report is made of."""

    results: list[StepResult]
    violations: list[str]
    facts: list[tuple[str, str]]
    notes: list[str]
    options: str
    workers: int
    total_s: float
    outcome: str
    commit: str = "unknown"
    soak_texts: list[tuple[str, str]] = field(default_factory=list)
    zip_note: str = "(no zip: everything passed)"
    setup_lines: list[str] = field(default_factory=list)
    started: datetime | None = None
    work: Path | None = None
    soak_dir: Path | None = None


def _failures(results: list[StepResult]) -> list[tuple[StepResult, Failure]]:
    return [(r, f) for r in results for f in r.failures]


def _counts(results: list[StepResult]) -> dict[str, int]:
    failures = [f for _r, f in _failures(results)]
    return {
        "passed": sum(r.passed for r in results),
        "failed": len(failures),
        "failed again alone": sum(f.again == "failed again alone" for f in failures),
        "passed alone": sum(f.again == "passed alone" for f in failures),
        "skipped": sum(r.skipped for r in results),
    }


def is_good(info: RunInfo) -> bool:
    """Everything that ran passed, the guard saw nothing, the run finished."""
    return (
        sum(r.passed + r.failed for r in info.results) > 0  # an empty run is not a pass
        and all(r.ok for r in info.results)
        and not info.violations
        and info.outcome == "finished"
    )


def first_line(info: RunInfo) -> str:
    """The first line of the report, read first: commit, options, verdict and the counts."""
    if info.outcome == "interrupted":
        verdict = "INTERRUPTED"
    else:
        verdict = "PASSED" if is_good(info) else "FAILED"
    counts = ", ".join(f"{name} {number}" for name, number in _counts(info.results).items())
    return f"commit {info.commit} | options: {info.options} | {verdict} | {counts}"


def summary_lines(results: list[StepResult], violations: list[str], total_s: float) -> list[str]:
    """The plain summary, printed and written to the results file."""
    ran = sum(r.passed + r.failed for r in results) > 0
    everything_ok = all(r.ok for r in results) and not violations and ran
    lines = [f"RESULT: {'PASSED' if everything_ok else 'FAILED'}", ""]
    lines.append(f"{'Step':<52}{'Passed':>8}{'Failed':>8}{'Skipped':>9}{'Time':>9}")
    for r in results:
        mark = "" if r.ok else "  <-- FAILED"
        lines.append(
            f"{r.name[:51]:<52}{r.passed:>8}{r.failed:>8}{r.skipped:>9}{r.duration_s:>8.0f}s{mark}"
        )
        if r.note:
            lines.append(f"    note: {r.note}")
    lines.append(
        f"{'Total':<52}{sum(r.passed for r in results):>8}{sum(r.failed for r in results):>8}"
        f"{sum(r.skipped for r in results):>9}{total_s:>8.0f}s"
    )
    failed = _failures(results)
    if failed:
        lines += ["", "Failed tests:"]
        for step, failure in failed[:MAX_LISTED]:
            label = f"  [{failure.again}]" if failure.again else ""
            lines.append(f"  {step.name}: {failure.name}{label}")
    if violations:
        lines += ["", "NETWORK GUARD refused connections during the run (see the file):"]
        lines += [f"  {v}" for v in violations[:20]]
    return lines


def _unit_text(name: str, value: str) -> str:
    for suffix in _UNITS:
        if name.endswith(suffix):
            return f"{name} = {value} {suffix[1:]}"
    return f"{name} = {value}"


def _rerun_command(step: StepResult, failure: Failure) -> list[str]:
    if not failure.nodeid:
        return [f"Run the step again: {step.command}", "(narrow it with the test's name)"]
    exe = venv_python()
    python = str(exe.relative_to(ROOT)) if exe.is_relative_to(ROOT) else str(exe)
    alone = quote(
        [python, "-m", "pytest", "-p", "no:cacheprovider", "-n", "0", "-m", "", failure.nodeid]
    )
    guarded = quote(
        [f"scripts{os.sep}test.bat" if WINDOWS else "scripts/test.sh", "--workers", "1"]
    )
    return [
        f"Run it again alone: {alone}",
        f"The same with the network guard on: {guarded} --tests {quote([failure.nodeid])}",
    ]


def _failure_lines(step: StepResult, failure: Failure, budget: int) -> list[str]:
    """One failure: its label, duration, the command that runs it again, its output, its sections.
    The sections come in this order: the stall section, whatever a fixture attached, and last the
    captured output (cut to its end), so that the cut of a huge failure never takes the stall."""
    label = failure.again.upper() if failure.again else "FAILED"
    seconds = "unknown" if failure.duration_s is None else f"{failure.duration_s:.3f} s"
    out = ["", f"--- [{label}] {step.name}: {failure.name}", f"Duration: {seconds}"]
    out += _rerun_command(step, failure)
    if failure.again_text:
        out += ["Output of the run alone:", _cut(failure.again_text, budget // 6)]
    stalls = [(a, b) for a, b in failure.sections if a.startswith("process stalls")]
    captured = [(a, b) for a, b in failure.sections if a.startswith("Captured")]
    attached = [s for s in failure.sections if s not in stalls and s not in captured]
    out += ["Output:", _cut(failure.text, budget // 2)]
    for title, body in stalls:
        out += [f"----- {title} -----", _cut(body, 4000)]
    if not stalls and failure.nodeid:
        out += ["----- process stalls during this test -----", "(no section was recorded)"]
    for title, body in attached:
        out += [f"----- {title} -----", _cut(body, budget // 4)]
    for title, body in captured:
        out += [f"----- {title} -----", _cut(body, budget // 8)]
    return out


def _slowest_lines(results: list[StepResult]) -> list[str]:
    out: list[str] = []
    for r in results:
        if not r.times_s:
            continue
        out += ["", f"{r.name}: wall time {r.duration_s:.1f} s; the {SLOWEST_LISTED} slowest tests"]
        for name, seconds in sorted(r.times_s, key=lambda item: item[1], reverse=True)[
            :SLOWEST_LISTED
        ]:
            near = "  <-- near the 60 s limit" if seconds >= NEAR_LIMIT_S else ""
            out.append(f"  {seconds:9.3f} s  {name}{near}")
    return out or ["(no test times were recorded)"]


def _measurement_lines(results: list[StepResult]) -> list[str]:
    out: list[str] = []
    for r in results:
        for name, props in r.properties.items():
            out += ["", f"{name}"]
            out += [f"  {_unit_text(key, value)}" for key, value in props]
    return out or ["(no test recorded a property)"]


def build_report(info: RunInfo, failure_budget: int = MAX_FAILURE_TEXT) -> str:
    """The text of the results file, before the scrub."""
    now = info.started or datetime.now().astimezone()
    out: list[str] = [first_line(info), "CR3 dashboard test results"]
    out += [f"Time: {now.isoformat(timespec='seconds')}"]
    out += [f"Options: {info.options}", f"Python test workers: {info.workers}"]
    out += [f"Outcome: {info.outcome}"]
    out += [
        "Privacy: paths are relative to the checkout, the home folder is ~, the account name",
        "and the machine name are <user> and <host>, addresses other than 127.x are <ip>, <ip6>,",
        "<mac>.",
        "",
        "== Summary ==",
        "",
    ]
    out += summary_lines(info.results, info.violations, info.total_s)
    out += ["", "== Failures (each failed test, then run again alone) =="]
    shown = False
    for r in info.results:
        for f in r.failures:
            shown = True
            out += _failure_lines(r, f, failure_budget)
        if not r.ok and not r.failures:
            shown = True
            out += ["", f"--- {r.name}: no failed test was reported ({r.note or 'see below'})"]
            out += ["Last lines of its output:", *r.tail]
    if not shown:
        out.append("(none)")
    if info.setup_lines and (not info.results or info.outcome != "finished"):
        out += ["", "== Set-up output (the last 200 lines) =="]
        out += info.setup_lines[-200:]
    out += ["", "== Slowest tests =="]
    out += _slowest_lines(info.results)
    out += ["", "== Measurements (what tests recorded) =="]
    out += _measurement_lines(info.results)
    out += ["", "== Machine (measured before the first test) =="]
    out += [f"{key}: {value}" for key, value in info.facts]
    out += ["", "== Commands =="]
    out += [f"{r.name}: {r.command} -> exit code {r.code}" for r in info.results]
    if info.soak_texts:
        out += ["", "== Soak =="]
        for name, text in info.soak_texts:
            out += ["", f"--- {name}", _cut(text, 200_000)]
    out += ["", "== Notes =="]
    out += info.notes or ["(none)"]
    skipped = [(r.name, n) for r in info.results for n in r.skipped_names]
    out += ["", f"== Skipped tests ({len(skipped)}) =="]
    out += [f"{step}: {name}" for step, name in skipped[:MAX_LISTED]] or ["(none)"]
    out += ["", "== Network guard =="]
    out += info.violations or ["No connection to a non-loopback address was attempted."]
    out += ["", "== Zip =="]
    out.append(info.zip_note)
    return "\n".join(out) + "\n"


def write_results(info: RunInfo, folder: Path | None = None) -> Path:
    """Write the results file under `data/test-results/` (and the zip beside it when anything
    failed) and return its path. The text is scrubbed (`Scrubber`) and stays under
    `MAX_REPORT_BYTES`: when it is larger, every failure's share is halved until it is not."""
    folder = folder or default_data_dir() / "test-results"
    folder.mkdir(parents=True, exist_ok=True)
    now = datetime.now().astimezone()
    info.started = info.started or now
    path = folder / f"test-results-{now.strftime('%Y%m%d-%H%M%S')}.txt"
    scrub = Scrubber()
    if not is_good(info):
        zip_path = path.with_suffix(".zip")
        info.zip_note = write_zip(zip_path, info, scrub)
    budget = MAX_FAILURE_TEXT
    while True:
        text = scrub.text(build_report(info, budget))
        if len(text.encode("utf-8")) <= MAX_REPORT_BYTES or budget < 400:
            break
        budget //= 2
    path.write_text(text, encoding="utf-8", newline="\n")
    return path


_TEXT_SUFFIXES = {".xml", ".jsonl", ".json", ".txt", ".log", ".md"}
_ARTIFACT_FOLDERS = (("frontend", "test-results"), ("tests/e2e", "test-results"))


def write_zip(path: Path, info: RunInfo, scrub: Scrubber) -> str:
    """The zip beside the report: the JUnit files, the plugin's records, the Playwright traces and
    screenshots of this run, what fixtures attached, the soak results. At most `MAX_ZIP_BYTES`.
    Text members are scrubbed; screenshots and traces cannot be and may show paths or the desktop:
    look before uploading. Returns the line for the report."""
    candidates: list[tuple[str, Path]] = []
    for r in info.results:
        if r.junit is not None and r.junit.exists():
            candidates.append((f"junit/{r.junit.name}", r.junit))
    for folder in sorted(info.work.glob("records-*")) if info.work else []:
        for file in sorted(folder.glob("*.jsonl")):
            candidates.append((f"records/{folder.name}/{file.name}", file))
    for folder in sorted(info.work.glob("rerun-*")) if info.work else []:
        for file in sorted(folder.glob("*.jsonl")):
            candidates.append((f"records/{folder.name}/{file.name}", file))
    attach = info.work / "attach" if info.work else None
    if attach is not None and attach.is_dir():
        for file in sorted(attach.rglob("*")):
            if file.is_file():
                candidates.append((f"attached/{file.relative_to(attach).as_posix()}", file))
    for relative, name in _ARTIFACT_FOLDERS:
        base = ROOT / relative / name
        if base.is_dir():
            for file in sorted(base.rglob("*")):
                if (
                    file.is_file()
                    and info.started
                    and file.stat().st_mtime >= info.started.timestamp()
                ):
                    inside = file.relative_to(base).as_posix()
                    candidates.append((f"playwright/{relative.replace('/', '-')}/{inside}", file))
    for file in sorted(info.soak_dir.glob("*")) if info.soak_dir else []:
        if file.is_file():
            candidates.append((f"soak/{file.name}", file))
    total = 0
    skipped: list[str] = []
    added = 0
    try:
        with zipfile.ZipFile(path, "w", zipfile.ZIP_DEFLATED) as archive:
            for name, file in candidates:
                try:
                    data = file.read_bytes()
                except OSError:
                    continue
                if file.suffix.lower() in _TEXT_SUFFIXES:
                    data = scrub.text(data.decode("utf-8", errors="replace")).encode("utf-8")
                if total + len(data) > MAX_ZIP_BYTES:
                    skipped.append(name)
                    continue
                archive.writestr(name, data)
                total += len(data)
                added += 1
    except OSError as error:
        return f"(the zip could not be written: {error!r})"
    note = (
        f"{path.name}: {added} files, {total / 1e6:.1f} MB before compression (at most "
        f"{MAX_ZIP_BYTES / 1e6:.0f} MB). Its text files are scrubbed like this file; screenshots "
        "and Playwright traces cannot be, so look at them before uploading."
    )
    if skipped:
        note += f" Left out for size: {len(skipped)} files, the first {skipped[0]}."
    return note


# -- main ------------------------------------------------------------------------------------------


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="test",
        description="Run the dashboard's tests on this PC and write a results file.",
    )
    parser.add_argument("--quick", action="store_true", help="the parallel Python part only")
    parser.add_argument(
        "--browser",
        action="store_true",
        help="also the frontend checks and the browser tests (needs a display for the real GPU)",
    )
    parser.add_argument("--workers", type=int, help="Python test workers (default: half the cores)")
    parser.add_argument(
        "--soak",
        type=int,
        metavar="MINUTES",
        help=f"also soak S1 for MINUTES and S3 for {SOAK_CYCLES} cycles (tables in the report)",
    )
    parser.epilog = (
        "For the tool's own tests only: the environment variable "
        f"{EXISTING_ENV_VARIABLE}=FOLDER makes the tool skip its set-up (it neither creates "
        ".venv-test nor installs anything) and run the tests with the Python of the existing "
        "environment in FOLDER. The environment is not checked against requirements-dev.lock, so "
        "a run made this way proves nothing about the lock file: the report says so in its "
        "options, its notes and its first line. Never set it for a real run."
    )
    parser.add_argument(
        "--tests",
        nargs="+",
        metavar="PATH_OR_NODEID",
        help="run only these files or tests (the markers still sort them into the two parts)",
    )
    return parser


def refuse_if_server_running() -> int | None:
    """Exit code 5 (with the message) when the dashboard server is running here."""
    info = server_running(default_data_dir())
    if info is None:
        return None
    say(running_message(info))
    say("Close the dashboard (its window, or Ctrl+C in it), then run this again.")
    say("Tests never run while the dashboard may be connected to the robot.")
    return EXIT_RUNNING


def commit_text() -> str:
    """The commit under test, with `+dirty` when tracked files are modified."""
    commit = capture(["git", "rev-parse", "HEAD"])
    if commit is None:
        return "unknown"
    changed = capture(["git", "status", "--porcelain", "--untracked-files=no"])
    return commit[:12] + ("" if changed == "" else "+dirty")


def prepare_plugin(work: Path) -> tuple[Path, Path]:
    """Write the report plugin and make the folder fixtures attach files to. Returns both."""
    plugin = work / "plugin"
    plugin.mkdir()
    (plugin / f"{PLUGIN_NAME}.py").write_text(PLUGIN_SOURCE, encoding="utf-8", newline="\n")
    attach = work / "attach"
    attach.mkdir()
    return plugin, attach


def _body(args: argparse.Namespace) -> int:
    wrong = check_python()
    if wrong is not None:
        return wrong
    refused = refuse_if_server_running()
    if refused is not None:
        return refused
    cores = os.cpu_count()
    workers = args.workers if args.workers else default_workers(cores)
    if workers < 1:
        say("--workers must be at least 1.")
        return EXIT_BAD_OPTIONS
    if args.soak is not None and args.soak < 1:
        say("--soak needs a number of minutes, at least 1.")
        return EXIT_BAD_OPTIONS
    options = " ".join(a for a in sys.argv[1:]) or "(default)"
    existing_env = os.environ.get(EXISTING_ENV_VARIABLE)
    if existing_env:
        global VENV_DIR  # noqa: PLW0603 - the one environment of the run
        VENV_DIR = Path(existing_env)
        options += f" [SET-UP SKIPPED: {EXISTING_ENV_VARIABLE} is set; not a real run]"
        say(f"WARNING: {EXISTING_ENV_VARIABLE} is set. The test environment is NOT built or")
        say("installed by this tool; the environment in that folder is used as it is.")
    say("Dashboard tests. They use localhost only and never contact the robot.")
    say(f"Python workers: {workers} (half of {cores} logical cores, 1 to {MAX_WORKERS}).")
    results: list[StepResult] = []
    notes: list[str] = []
    setup_lines: list[str] = []
    facts: list[tuple[str, str]] = []
    soak_dir: Path | None = None
    started = time.perf_counter()
    started_wall = datetime.now().astimezone()
    outcome = "finished"
    exit_code: int | None = None
    work = Path(tempfile.mkdtemp(prefix="cr3-tests-"))
    guard_log = work / "network-guard.log"
    try:
        try:
            if args.browser:
                check_node()
            env = clean_env()
            if existing_env:
                notes.append(
                    f"SET-UP SKIPPED: {EXISTING_ENV_VARIABLE} named an existing environment; "
                    "the tool did not create .venv-test, did not install from "
                    "requirements-dev.lock and did not check the environment against it. "
                    "This run is for the tool's own tests only."
                )
                if not venv_python().exists():
                    raise StepFailed(f"{EXISTING_ENV_VARIABLE} names no environment with a Python.")
            else:
                ensure_test_venv(env, setup_lines)
            if args.browser:
                ensure_npm_packages(ROOT / "frontend", env, setup_lines)
                ensure_npm_packages(ROOT / "tests" / "e2e", env, setup_lines)
                say("Checking the Playwright browser (downloads it if missing) ...")
                fetch = ["npx", "playwright", "install", "chromium"]
                if run_streamed(fetch, ROOT / "tests" / "e2e", env, setup_lines) != 0:
                    raise StepFailed("The Playwright browser could not be installed.")
            refused = refuse_if_server_running()  # once more, now that the slow part is done
            if refused is not None:
                return refused
            say()
            say("Measuring this machine (timer, power, memory, display) before the first test ...")
            facts = machine_facts() + measured_facts(browser=args.browser)
            say()
            say("From here on no test may contact a non-loopback address.")
            plugin, _attach = prepare_plugin(work)
            tenv = test_env(guard_log, plugin, work / "attach")
            pytest_steps(workers, args.quick, args.tests or [], tenv, work, results)
            if args.soak is not None:
                soak_dir = (
                    default_data_dir() / "test-results" / f"soak-{started_wall:%Y%m%d-%H%M%S}"
                )
                soak_steps(args.soak, soak_dir, tenv, work, results)
            if args.browser:
                notes += browser_steps(tenv, work, results)
            rerun_failures(results, tenv, work, args.tests or [])
        except StepFailed as error:
            say(str(error))
            outcome = f"stopped: {error}"
            notes.append(str(error))
            exit_code = EXIT_FAILED
        except KeyboardInterrupt:
            outcome = "interrupted"
            say("Interrupted.")
            exit_code = EXIT_INTERRUPTED
        except Exception as error:  # noqa: BLE001 - the report must still be written
            say(f"The test tool stopped because of an unexpected error: {error!r}")
            outcome = f"crashed: {error!r}"
            notes.append("Traceback of the tool's own error:")
            notes += traceback.format_exc().splitlines()
            exit_code = EXIT_INTERNAL
        total = time.perf_counter() - started
        violations = (
            guard_log.read_text(encoding="utf-8", errors="replace").splitlines()
            if guard_log.exists()
            else []
        )
        soak_texts: list[tuple[str, str]] = []
        for file in sorted(soak_dir.glob("soak-*.txt")) if soak_dir and soak_dir.is_dir() else []:
            soak_texts.append((file.name, file.read_text(encoding="utf-8", errors="replace")))
        info = RunInfo(
            results=results,
            violations=violations,
            facts=facts or machine_facts(),
            notes=notes,
            options=options,
            workers=workers,
            total_s=total,
            outcome=outcome,
            commit=commit_text(),
            soak_texts=soak_texts,
            setup_lines=setup_lines,
            started=started_wall,
            work=work,
            soak_dir=soak_dir,
        )
        say()
        say("=== Summary ===")
        for line in summary_lines(results, violations, total):
            say(line)
        path = write_results(info)
        say()
        say(f"Results file: {path}")
        if path.with_suffix(".zip").exists():
            say(f"Zip beside it: {path.with_suffix('.zip')}")
            say("Upload both. The zip's screenshots and traces are not scrubbed: look first.")
        say("Upload this file by hand as you were told. Nothing was sent anywhere.")
        if exit_code is not None:
            return exit_code
        return EXIT_OK if is_good(info) else EXIT_FAILED
    finally:
        shutil.rmtree(work, ignore_errors=True)


def main(argv: list[str] | None = None) -> int:
    """Entry point; returns the exit code."""
    args = _parser().parse_args(argv)
    try:
        return _body(args)
    except KeyboardInterrupt:
        say("Interrupted.")
        return EXIT_INTERRUPTED
    except Exception as error:  # noqa: BLE001 - last line of defence: one line, no traceback
        say(f"The test tool stopped because of an unexpected error: {error!r}")
        return EXIT_INTERNAL


if __name__ == "__main__":
    sys.exit(main())
