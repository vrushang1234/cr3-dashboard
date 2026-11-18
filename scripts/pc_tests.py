"""Run the test suite on the bench PC and write a results file to upload by hand.

Usage: scripts\\test.bat [--quick] [--browser] [--workers N]     (scripts/test.sh elsewhere)

Runs on the system's Python 3.14 with the standard library only. It creates or updates its own
environment, `.venv-test`, from `requirements-dev.lock` (the dashboard's `.venv` is never touched),
runs the Python suite as `scripts/run_tests.py` does (the parallel part, then the `serial` part
alone), and with `--browser` also the frontend checks and both Playwright suites.

Safety: it refuses to start while the dashboard server is running, and every test process runs with
the network guard of `tests/netguard.py`, which refuses any connection to a non-loopback address.
It lives in `scripts/` like `run_tests.py`: it is a developer tool, not part of the running
product, and nothing under `backend/` imports it.
"""

from __future__ import annotations

import argparse
import hashlib
import os
import platform
import re
import shutil
import subprocess
import sys
import tempfile
import time
import xml.etree.ElementTree as ET
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path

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
MAX_WORKERS = 8
SITE_DIR = ROOT / "tests" / "netguard_site"
GRACE_AFTER_INTERRUPT_S = 5.0
MAX_FAILURE_TEXT = 60_000
MAX_LISTED = 200


@dataclass
class Failure:
    """One failed test with its full output."""

    name: str
    text: str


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
    return " ".join(f'"{a}"' if " " in a else a for a in argv)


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


# -- environment -----------------------------------------------------------------------------------


def clean_env() -> dict[str, str]:
    """The environment for installs and tools: the operator's own, with CI removed."""
    env = dict(os.environ)
    env.pop("CI", None)
    env["PYTHONUTF8"] = "1"
    env["PYTHONIOENCODING"] = "utf-8"
    env["PIP_DISABLE_PIP_VERSION_CHECK"] = "1"
    return env


def test_env(guard_log: Path) -> dict[str, str]:
    """The environment of every test process: the network guard on, children included."""
    env = clean_env()
    paths = [p for p in env.get("PYTHONPATH", "").split(os.pathsep) if p]
    env["PYTHONPATH"] = os.pathsep.join([str(SITE_DIR), *paths])
    env["CR3_NET_GUARD"] = "1"
    env["CR3_NET_GUARD_LOG"] = str(guard_log)
    env["CR3_PYTHON"] = str(venv_python())
    return env


def ensure_test_venv(env: dict[str, str]) -> None:
    """Create or update `.venv-test` from the hashed lock file. Never touches `.venv`."""
    python = venv_python()
    if python.exists():
        probe = capture([str(python), "-c", "import sys; print(sys.version_info[:2] == (3, 14))"])
        if probe != "True":
            say("The test environment uses another Python version. Recreating it.")
            shutil.rmtree(VENV_DIR, ignore_errors=True)
    if not python.exists():
        say("Creating the test environment (.venv-test) ...")
        if run_streamed([sys.executable, "-m", "venv", str(VENV_DIR)], ROOT, env) != 0:
            raise StepFailed("The test environment could not be created.")
    stamp = VENV_DIR / STAMP_NAME
    wanted = sha256_of(LOCK_FILE)
    have = stamp.read_text(encoding="utf-8").strip() if stamp.exists() else ""
    if have == wanted:
        say("Test environment (.venv-test) is up to date with requirements-dev.lock.")
        return
    say("Installing the test tools into .venv-test from requirements-dev.lock (hashes checked) ...")
    install = [str(python), "-m", "pip", "install", "--require-hashes", "-r", str(LOCK_FILE)]
    if run_streamed(install, ROOT, env) != 0:
        raise StepFailed("Installing the test tools failed. Check the internet connection.")
    if run_streamed([str(python), "-m", "pip", "check"], ROOT, env) != 0:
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


def ensure_npm_packages(folder: Path, env: dict[str, str]) -> None:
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
    if run_streamed(["npm", "ci", "--no-audit", "--no-fund"], folder, env) != 0:
        raise StepFailed(f"npm ci failed in {label}. Check the internet connection.")
    stamp.write_text(wanted + "\n", encoding="utf-8")


def has_display() -> bool:
    """Whether a real GPU can be used for the browser: a desktop session."""
    if sys.platform in ("win32", "darwin"):
        return True
    return bool(os.environ.get("DISPLAY") or os.environ.get("WAYLAND_DISPLAY"))


# -- running and reading steps --------------------------------------------------------------------


def read_junit(path: Path, result: StepResult) -> bool:
    """Fill a step's counts and failures from a JUnit file. False if it cannot be read."""
    try:
        root = ET.parse(path).getroot()
    except OSError, ET.ParseError:
        return False
    for case in root.iter("testcase"):
        name = f"{case.get('classname', '')}::{case.get('name', '')}".strip(":")
        bad = case.find("failure")
        if bad is None:
            bad = case.find("error")
        skipped = case.find("skipped")
        if bad is not None:
            text = (bad.get("message") or "") + "\n" + (bad.text or "")
            result.failed += 1
            result.failures.append(Failure(name, text.strip()[:MAX_FAILURE_TEXT]))
        elif skipped is not None:
            result.skipped += 1
            reason = (skipped.get("message") or "").strip()
            result.skipped_names.append(f"{name} ({reason})" if reason else name)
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
        raise
    result.duration_s = time.perf_counter() - started
    result.tail = lines[-60:]
    counted = junit is not None and junit.exists() and read_junit(junit, result)
    if junit is not None and not counted and result.code in ok_codes and result.code != 5:
        result.note = "no result file was written; counts are unknown"
    result.ok = result.code in ok_codes and result.failed == 0
    if result.code not in ok_codes and result.failed == 0:
        result.note = (result.note + " " if result.note else "") + f"exit code {result.code}"
    return result


def pytest_steps(
    python: Path,
    workers: int,
    quick: bool,
    env: dict[str, str],
    work: Path,
    results: list[StepResult],
) -> None:
    """The two parts of `scripts/run_tests.py`, with a worker count chosen for this PC."""
    base = [str(python), "-m", "pytest", "-p", "no:cacheprovider"]
    parallel = work / "pytest-parallel.xml"
    run_step(
        f"Python tests, parallel part ({workers} workers)",
        [*base, "-m", "not soak and not serial", "-n", str(workers), f"--junitxml={parallel}"],
        ROOT,
        env,
        junit=parallel,
        ok_codes=(0, 5),
        results=results,
    )
    if quick:
        return
    serial = work / "pytest-serial.xml"
    run_step(
        "Python tests, serial part (timing tests, alone)",
        [*base, "-n", "0", "-m", "serial and not soak", f"--junitxml={serial}"],
        ROOT,
        env,
        junit=serial,
        ok_codes=(0, 5),
        results=results,
    )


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


def summary_lines(results: list[StepResult], violations: list[str], total_s: float) -> list[str]:
    """The plain summary, printed and written to the results file."""
    everything_ok = all(r.ok for r in results) and not violations and bool(results)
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
    failed = [(r.name, f.name) for r in results for f in r.failures]
    if failed:
        lines += ["", "Failed tests:"]
        lines += [f"  {step}: {name}" for step, name in failed[:MAX_LISTED]]
    if violations:
        lines += ["", "NETWORK GUARD refused connections during the run (see the file):"]
        lines += [f"  {v}" for v in violations[:20]]
    return lines


def write_results(
    results: list[StepResult],
    violations: list[str],
    facts: list[tuple[str, str]],
    notes: list[str],
    options: str,
    workers: int,
    total_s: float,
    outcome: str,
) -> Path:
    """Write the results file under `data/test-results/` and return its path."""
    folder = default_data_dir() / "test-results"
    folder.mkdir(parents=True, exist_ok=True)
    now = datetime.now().astimezone()
    path = folder / f"test-results-{now.strftime('%Y%m%d-%H%M%S')}.txt"
    out: list[str] = ["CR3 dashboard test results", f"Time: {now.isoformat(timespec='seconds')}"]
    out += [f"Options: {options}", f"Python test workers: {workers}", f"Outcome: {outcome}", ""]
    out += ["== Summary ==", ""]
    out += summary_lines(results, violations, total_s)
    out += ["", "== Failures (full output) =="]
    shown = False
    for r in results:
        for f in r.failures:
            shown = True
            out += ["", f"--- {r.name}: {f.name}", f.text]
        if not r.ok and not r.failures:
            shown = True
            out += [
                "",
                f"--- {r.name}: no failed test was reported ({r.note or 'see the output below'})",
            ]
            out += ["Last lines of its output:", *r.tail]
    if not shown:
        out.append("(none)")
    out += ["", "== Machine =="]
    out += [f"{key}: {value}" for key, value in facts]
    out += ["", "== Commands =="]
    out += [f"{r.name}: {r.command} -> exit code {r.code}" for r in results]
    out += ["", "== Notes =="]
    out += notes or ["(none)"]
    skipped = [(r.name, n) for r in results for n in r.skipped_names]
    out += ["", f"== Skipped tests ({len(skipped)}) =="]
    out += [f"{step}: {name}" for step, name in skipped[:MAX_LISTED]] or ["(none)"]
    out += ["", "== Network guard =="]
    out += violations or ["No connection to a non-loopback address was attempted."]
    path.write_text("\n".join(out) + "\n", encoding="utf-8", newline="\n")
    return path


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
    options = " ".join(a for a in sys.argv[1:]) or "(default)"
    say("Dashboard tests. They use localhost only and never contact the robot.")
    say(f"Python workers: {workers} (half of {cores} logical cores, 1 to {MAX_WORKERS}).")
    results: list[StepResult] = []
    notes: list[str] = []
    started = time.perf_counter()
    outcome = "finished"
    work = Path(tempfile.mkdtemp(prefix="cr3-tests-"))
    guard_log = work / "network-guard.log"
    try:
        try:
            if args.browser:
                check_node()
            env = clean_env()
            ensure_test_venv(env)
            if args.browser:
                ensure_npm_packages(ROOT / "frontend", env)
                ensure_npm_packages(ROOT / "tests" / "e2e", env)
                say("Checking the Playwright browser (downloads it if missing) ...")
                fetch = ["npx", "playwright", "install", "chromium"]
                if run_streamed(fetch, ROOT / "tests" / "e2e", env) != 0:
                    raise StepFailed("The Playwright browser could not be installed.")
            refused = refuse_if_server_running()  # once more, now that the slow part is done
            if refused is not None:
                return refused
            say()
            say("From here on no test may contact a non-loopback address.")
            tenv = test_env(guard_log)
            pytest_steps(venv_python(), workers, args.quick, tenv, work, results)
            if args.browser:
                notes += browser_steps(tenv, work, results)
        except StepFailed as error:
            say(str(error))
            outcome = f"stopped: {error}"
            notes.append(str(error))
            if not results:
                return EXIT_FAILED
        except KeyboardInterrupt:
            outcome = "interrupted"
            say("Interrupted.")
            if not results:
                return EXIT_INTERRUPTED
        total = time.perf_counter() - started
        violations = (
            guard_log.read_text(encoding="utf-8", errors="replace").splitlines()
            if guard_log.exists()
            else []
        )
        say()
        say("=== Summary ===")
        for line in summary_lines(results, violations, total):
            say(line)
        path = write_results(
            results, violations, machine_facts(), notes, options, workers, total, outcome
        )
        say()
        say(f"Results file: {path}")
        say("Upload this file by hand as you were told. Nothing was sent anywhere.")
        good = all(r.ok for r in results) and not violations and outcome == "finished"
        if outcome == "interrupted":
            return EXIT_INTERRUPTED
        return EXIT_OK if good and results else EXIT_FAILED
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
