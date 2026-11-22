"""The bench run's report, run as a subprocess over stand-in suites (M7 section 11.2, T7.6).

Every test here starts `scripts/pc_tests.py` for real, in a small driver of this file, over a
stand-in suite written into a temporary folder (`--tests PATH`). Nothing is installed: since ruling
154(b) the tool has one way to skip its set-up, for its own tests only, the variable
`CR3_PC_TESTS_ONLY_FOR_ITS_OWN_TESTS_SKIP_SETUP_USE_ENV`, which names the environment to use. The
tests name the environment this process runs in (`sys.prefix`), so no shell launcher is needed and
they run on Windows too. The one test of a failing set-up replaces the tool's set-up function and
so needs the tool to build its environment: it still uses a one-line launcher of its own, a shell
script, and is skipped where there is none. The tool's results folder is moved into the temporary
folder (`default_data_dir`), so nothing is written into the checkout's `data/`.

(The variable's own behaviour, in the first line, the options and the notes, and the tool's refusal
of a folder with no Python, is tested in `tests/integration/test_pc_tests_skip_setup.py`.)

The unit tests of the report's functions and of the scrubber are in
`tests/unit/test_pc_tests_report.py`.

Proven by breaking the product (made, seen to fail, reverted): see the docstrings of
`test_each_failure_is_run_again_alone_and_labelled` and
`test_200_failures_of_300_kb_stay_under_the_size_bound_with_every_failure`, and of the scrubbing
tests of the unit file.
"""

from __future__ import annotations

import getpass
import hashlib
import os
import platform
import re
import socket
import stat
import subprocess
import sys
import textwrap
import zipfile
from dataclasses import dataclass
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[2]
TOOL = REPO_ROOT / "scripts" / "pc_tests.py"
LOCK = REPO_ROOT / "requirements-dev.lock"
IS_POSIX = os.name == "posix"

SKIP_SETUP_VARIABLE = "CR3_PC_TESTS_ONLY_FOR_ITS_OWN_TESTS_SKIP_SETUP_USE_ENV"

DRIVER = """\
import os, sys
from pathlib import Path
sys.path.insert(0, {scripts!r})
import pc_tests as tool

if {launcher!r}:
    tool.VENV_DIR = Path({venv!r})
tool.default_data_dir = lambda: Path({data!r})
for item in filter(None, os.environ.get("CR3_DRV_SET", "").split(";")):
    name, _, value = item.partition("=")
    setattr(tool, name, float(value) if "." in value else int(value))
mode = os.environ.get("CR3_DRV_MODE", "")
if mode == "setup-fails":
    def fail(env, lines):
        lines.append("pip said: no matching distribution (stand-in)")
        raise tool.StepFailed("Installing the test tools failed. Check the internet connection.")
    tool.ensure_test_venv = fail
elif mode == "crash":
    def crash(*args):
        raise RuntimeError("the tool itself broke (stand-in)")
    tool.pytest_steps = crash
sys.exit(tool.main(sys.argv[1:]))
"""

CONFTEST = """\
import pytest


@pytest.hookimpl(hookwrapper=True)
def pytest_runtest_makereport(item, call):
    outcome = yield
    report = outcome.get_result()
    if report.when == "call" and report.failed:
        report.sections.append(("process stalls during this test", "no stall seen (stand-in)"))
        log = "\\n".join(f"server log line {i}" for i in range(300))
        report.sections.append(("server log (last 200 lines)", log))
"""

STAND_IN = """\
import os
import time

import pytest


def test_passes():
    time.sleep(0.05)


def test_always_fails():
    print("output of the always-failing test")
    assert 1 == 2, "always fails (stand-in)"


def test_fails_only_in_parallel(request):
    assert not hasattr(request.config, "workerinput"), "run under xdist"


@pytest.mark.skip(reason="skipped by the stand-in")
def test_skipped():
    pass


@pytest.mark.parametrize("n", [1, 2])
def test_pair(n):
    assert n


@pytest.mark.serial
def test_serial_one():
    time.sleep(0.02)


def test_records_a_property(record_property):
    record_property("latency_ms", 12.5)
    record_property("wait_s", 3)
    record_property("peak_mb", 300)
    record_property("count", 7)


def test_prints_300_kb():
    print("y" * 300_000)


def test_attaches_a_file():
    folder = os.environ["CR3_REPORT_ATTACH_DIR"]
    with open(os.path.join(folder, "fixture-log.txt"), "w", encoding="utf-8") as handle:
        handle.write("a fixture wrote this file for the zip\\n")
    assert False, "failing so that the zip exists"
"""


@dataclass
class Run:
    code: int
    stdout: str
    report: Path
    zip: Path | None
    text: str
    folder: Path

    def section(self, title: str) -> str:
        """The text of `== title ...` up to the next `== `."""
        match = re.search(rf"^== {re.escape(title)}.*?$(.*?)(?=^== |\Z)", self.text, re.M | re.S)
        assert match, f"no section {title!r} in the report"
        return match.group(1)

    def failure_blocks(self) -> dict[str, str]:
        """Each failed test's block of the Failures section, by the end of its name."""
        body = self.section("Failures")
        parts = re.split(r"^--- ", body, flags=re.M)[1:]
        return {p.splitlines()[0]: p for p in parts}

    def zip_members(self) -> dict[str, bytes]:
        assert self.zip is not None
        with zipfile.ZipFile(self.zip) as archive:
            return {n: archive.read(n) for n in archive.namelist()}


def write_suite(folder: Path, files: dict[str, str]) -> Path:
    folder.mkdir(parents=True, exist_ok=True)
    for name, text in files.items():
        (folder / name).write_text(
            textwrap.dedent(text) if name != "conftest.py" else text, encoding="utf-8"
        )
    return folder


def run_tool(
    tmp: Path,
    suite: Path,
    *args: str,
    env: dict[str, str] | None = None,
    timeout_s: float = 600.0,
    sets: str = "",
    mode: str = "",
) -> Run:
    """Run the tool over `suite`; nothing is installed and nothing is written outside `tmp`."""
    venv = tmp / "venv"
    launcher = mode == "setup-fails"
    extra_env: dict[str, str] = {}
    if launcher:
        # the one test that needs the tool's own set-up step: a stand-in environment folder
        (venv / "bin").mkdir(parents=True, exist_ok=True)
        python = venv / "bin" / "python"
        python.write_text(f'#!/bin/sh\nexec "{sys.executable}" "$@"\n', encoding="utf-8")
        python.chmod(python.stat().st_mode | stat.S_IEXEC)
        (venv / "cr3-lock.sha256").write_text(
            hashlib.sha256(LOCK.read_bytes()).hexdigest() + "\n", encoding="utf-8"
        )
    else:
        extra_env[SKIP_SETUP_VARIABLE] = sys.prefix
    data = tmp / "data"
    data.mkdir(parents=True, exist_ok=True)
    driver = tmp / "driver.py"
    driver.write_text(
        DRIVER.format(scripts=str(TOOL.parent), venv=str(venv), data=str(data), launcher=launcher),
        encoding="utf-8",
    )
    full_env = {
        **os.environ,
        **extra_env,
        **(env or {}),
        "CR3_DRV_SET": sets,
        "CR3_DRV_MODE": mode,
    }
    done = subprocess.run(
        [sys.executable, str(driver), *args, "--tests", str(suite)],
        cwd=tmp,
        env=full_env,
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=timeout_s,
        check=False,
        stdin=subprocess.DEVNULL,
    )
    reports = sorted((data / "test-results").glob("test-results-*.txt"))
    assert len(reports) == 1, (
        f"no report written; exit {done.returncode}\n{done.stdout[-3000:]}\n{done.stderr[-2000:]}"
    )
    zips = sorted((data / "test-results").glob("test-results-*.zip"))
    return Run(
        done.returncode,
        done.stdout + done.stderr,
        reports[0],
        zips[0] if zips else None,
        reports[0].read_text(encoding="utf-8"),
        data / "test-results",
    )


@pytest.fixture(scope="module")
def main_run(tmp_path_factory: pytest.TempPathFactory) -> Run:
    tmp = tmp_path_factory.mktemp("report")
    suite = write_suite(tmp / "suite", {"conftest.py": CONFTEST, "test_stand_in.py": STAND_IN})
    return run_tool(tmp, suite, "--workers", "2")


# ------------------------------------------------------------------ rows 10 and 4: first line


def test_first_line_has_commit_options_verdict_and_counts(main_run: Run) -> None:
    first = main_run.text.splitlines()[0]
    assert re.match(r"^commit (?:[0-9a-f]{12}(?:\+dirty)?|unknown) \|", first), first
    assert "options:" in first
    assert "--workers 2" in first
    assert "| FAILED |" in first
    for label in ("passed", "failed", "failed again alone", "passed alone", "skipped"):
        assert f"{label} " in first, (label, first)
    counts = dict(
        re.findall(r"(passed alone|failed again alone|passed|failed|skipped) (\d+)", first)
    )
    # passes, pair x2, serial, records, prints_300_kb = 6; the two that fail always and
    # fail in parallel only, plus the one that attaches a file and fails = 3 failures.
    assert counts["passed"] == "6", first
    assert counts["failed"] == "3", first
    assert counts["failed again alone"] == "2", first  # always fails; attaches then fails
    assert counts["passed alone"] == "1", first  # the one that fails only in parallel
    assert counts["skipped"] == "1", first


def test_exit_code_is_non_zero_and_the_summary_is_printed(main_run: Run) -> None:
    assert main_run.code != 0
    assert "RESULT: FAILED" in main_run.stdout
    assert (
        str(main_run.report.name) in main_run.stdout.replace("\n", " ")
        or "Results file" in main_run.stdout
    )


# ------------------------------------------------------------------ rows 1, 2, 3, 4


def test_each_pass_has_its_wall_time_and_its_slowest_tests(main_run: Run) -> None:
    slowest = main_run.section("Slowest tests")
    parallel = re.search(
        r"parallel part.*?wall time ([\d.]+) s; the 50 slowest tests(.*?)(?=\n\S)", slowest, re.S
    )
    serial = re.search(
        r"serial part.*?wall time ([\d.]+) s; the 50 slowest tests(.*)", slowest, re.S
    )
    assert parallel, slowest
    assert serial, slowest
    times = [float(m) for m in re.findall(r"^\s+([\d.]+) s  ", parallel.group(2), re.M)]
    assert times == sorted(times, reverse=True)
    assert times[0] >= 0.05  # the stand-in that sleeps 50 ms is the slowest
    assert "test_stand_in.py::test_passes" in parallel.group(2).splitlines()[1]
    assert "test_serial_one" in serial.group(2)
    assert "test_serial_one" not in parallel.group(
        2
    )  # the serial test runs in the second pass only


def test_each_failed_test_has_duration_stall_section_and_the_command_to_run_it_alone(
    main_run: Run,
) -> None:
    blocks = main_run.failure_blocks()
    assert len(blocks) == 3
    for heading, block in blocks.items():
        name = heading.split(": ", 1)[1]
        assert re.search(r"^Duration: \d+\.\d{3} s$", block, re.M), heading
        assert "process stalls during this test" in block, heading
        again = re.search(r"^Run it again alone: (.+)$", block, re.M)
        assert again, heading
        assert "-m pytest" in again.group(1)
        assert "-n 0" in again.group(1)
        assert name in again.group(1)
        assert "test.sh" in block or "test.bat" in block  # the same with the network guard on


def test_what_a_fixture_attached_to_the_failure_is_printed(main_run: Run) -> None:
    block = next(
        b for h, b in main_run.failure_blocks().items() if h.endswith("::test_always_fails")
    )
    assert "server log (last 200 lines)" in block
    assert "server log line 299" in block  # the end of the attached text is kept
    assert "output of the always-failing test" in block  # the captured output too


def test_each_failure_is_run_again_alone_and_labelled(main_run: Run) -> None:
    """`failed again alone` for the test that always fails, `passed alone` for the one that fails
    only under xdist, in the failure's heading and in the summary; the exit code stays non-zero.

    Proven by breaking the product: `failure.again = "passed alone"` in `rerun_failures` made
    `failure.again = "failed again alone"` (the label always the same): this test fails on the
    parallel-only failure.
    """
    summary = main_run.section("Summary")
    labels = dict(re.findall(r"::(test_\w+)\s+\[([a-z ]+)\]", summary))
    assert labels == {
        "test_always_fails": "failed again alone",
        "test_attaches_a_file": "failed again alone",
        "test_fails_only_in_parallel": "passed alone",
    }
    for heading in main_run.failure_blocks():
        name = heading.rsplit("::", 1)[1]
        want = "PASSED ALONE" if name == "test_fails_only_in_parallel" else "FAILED AGAIN ALONE"
        assert f"[{want}]" in heading
    assert main_run.code != 0


def test_a_test_that_passes_alone_is_still_a_non_zero_exit(tmp_path: Path) -> None:
    suite = write_suite(
        tmp_path / "suite",
        {
            "test_one.py": """
            import os
            def test_only_in_parallel(request):
                assert not hasattr(request.config, "workerinput")
            """
        },
    )
    run = run_tool(tmp_path, suite, "--workers", "1")
    assert run.code != 0
    assert "| FAILED |" in run.text.splitlines()[0]
    assert "passed alone 1" in run.text.splitlines()[0]


def test_reruns_are_limited_by_time_and_the_rest_is_said_not_to_have_run(tmp_path: Path) -> None:
    suite = write_suite(
        tmp_path / "suite",
        {
            "test_two.py": """
            def test_a():
                assert 0
            def test_b():
                assert 0
            """
        },
    )
    run = run_tool(tmp_path, suite, "--workers", "1", sets="RERUN_BUDGET_S=-1.0")
    summary = run.section("Summary")
    assert summary.count("not run again") == 2, summary
    assert "failed again alone" not in summary
    assert "budget" in summary or "time" in summary
    assert run.code != 0
    first = run.text.splitlines()[0]
    assert "failed 2" in first
    assert "failed again alone 0" in first
    assert "passed alone 0" in first


def test_reruns_are_limited_by_count(tmp_path: Path) -> None:
    body = "\n".join(f"def test_f{i}():\n    assert 0\n" for i in range(5))
    suite = write_suite(tmp_path / "suite", {"test_many.py": body})
    run = run_tool(tmp_path, suite, "--workers", "1", sets="MAX_RERUNS=2")
    summary = run.section("Summary")
    assert summary.count("[failed again alone]") == 2, summary
    assert summary.count("not run again") == 3, summary
    assert "only the first 2" in summary


# ------------------------------------------------------------------ row 5: measurements


def test_measurements_are_listed_by_test_with_units_from_the_suffix(main_run: Run) -> None:
    section = main_run.section("Measurements")
    assert "test_stand_in.py::test_records_a_property" in section
    lines = [line.strip() for line in section.splitlines()]
    assert "latency_ms = 12.5 ms" in lines
    assert "wait_s = 3 s" in lines
    assert any(re.fullmatch(r"peak_mb = 300 [Mm][Bb]", line) for line in lines), lines
    assert "count = 7" in lines  # no suffix, no unit
    # grouped: the properties follow their test's name
    assert section.index("test_records_a_property") < section.index("latency_ms")


# ------------------------------------------------------------------ row 6: the machine


def test_the_machine_is_described_before_the_first_test(main_run: Run) -> None:
    text = main_run.section("Machine")
    low = text.lower()
    assert re.search(
        r"time\.sleep\(0\.001\).*median [\d.]+ ms.*99th percentile [\d.]+ ms.*largest [\d.]+ ms",
        text,
    )
    assert re.search(r"Event\.wait\(0\.001\).*median.*99th percentile.*largest", text)
    assert "perf_counter" in text
    for word in ("system", "cpu", "python", "free disk", "locale", "checkout path", "memory"):
        assert word in low, word
    assert re.search(r"Checkout path: \d+ characters; contains a blank: (True|False)", text)
    assert "outside ascii" in low


def test_what_cannot_be_read_here_is_unknown_with_its_reason(main_run: Run) -> None:
    """On Linux the Windows-only facts of row 6 cannot be read. Each must still have its line and
    say `unknown (why)`, so that the file shows it was asked."""
    lines = main_run.section("Machine").splitlines()

    def line_for(*words: str) -> str:
        found = [ln for ln in lines if all(w.lower() in ln.lower() for w in words)]
        return found[0] if found else ""

    wanted = {
        "Windows version and build": ("windows", "version"),
        "the timer resolution in force": ("timer", "resolution"),
        "the power plan": ("power",),
        "battery": ("battery",),
        "the console host": ("console",),
        "the display's size and scale": ("display",),
    }
    problems = []
    for what, words in wanted.items():
        found = line_for(*words)
        if not found:
            problems.append(f"{what}: no line at all")
        elif "unknown (" not in found:
            problems.append(f"{what}: {found!r} is not `unknown (why)`")
    assert not problems, problems


# ------------------------------------------------------------------ row 8: the zip


def test_a_zip_is_written_beside_the_report_when_something_failed(main_run: Run) -> None:
    assert main_run.zip is not None
    assert main_run.zip.parent == main_run.report.parent
    assert main_run.zip.stem == main_run.report.stem
    assert main_run.zip.name in main_run.section("Zip")
    assert main_run.zip.stat().st_size <= 50_000_000
    members = main_run.zip_members()
    names = set(members)
    assert any(n.startswith("junit/") and n.endswith(".xml") for n in names), names
    assert any(n.startswith("records/") and n.endswith(".jsonl") for n in names), names
    assert "attached/fixture-log.txt" in names, names  # CR3_REPORT_ATTACH_DIR
    assert members["attached/fixture-log.txt"] == b"a fixture wrote this file for the zip\n"
    assert "Zip beside it" in main_run.stdout


def test_no_zip_when_everything_passed(tmp_path: Path) -> None:
    suite = write_suite(
        tmp_path / "suite",
        {"test_good.py": "def test_good():\n    pass\n\ndef test_good_too():\n    pass\n"},
    )
    run = run_tool(tmp_path, suite, "--workers", "1")
    assert run.code == 0
    assert run.zip is None
    assert list(run.folder.glob("*.zip")) == []
    first = run.text.splitlines()[0]
    assert "| PASSED |" in first
    assert "passed 2, failed 0, failed again alone 0, passed alone 0, skipped 0" in first
    assert "(none)" in run.section("Failures")


# ------------------------------------------------------------------ the tool's own failures


def test_an_empty_run_is_not_passed(tmp_path: Path) -> None:
    only_skipped = write_suite(
        tmp_path / "skipped",
        {"test_s.py": "import pytest\n\n@pytest.mark.skip(reason='x')\ndef test_s():\n    pass\n"},
    )
    run = run_tool(tmp_path / "a", only_skipped, "--workers", "1")
    assert "| PASSED |" not in run.text.splitlines()[0]
    assert "| FAILED |" in run.text.splitlines()[0]
    assert run.code != 0
    nothing = write_suite(tmp_path / "nothing", {"test_none.py": "VALUE = 1\n"})
    run = run_tool(tmp_path / "b", nothing, "--workers", "1")
    assert "| PASSED |" not in run.text.splitlines()[0]
    assert run.code != 0
    assert "RESULT: FAILED" in run.stdout


@pytest.mark.skipif(
    not IS_POSIX, reason="the stand-in for the tool's environment folder is a shell script"
)
def test_a_failing_set_up_still_gives_a_report(tmp_path: Path) -> None:
    suite = write_suite(tmp_path / "suite", {"test_x.py": "def test_x():\n    pass\n"})
    run = run_tool(tmp_path, suite, mode="setup-fails")
    assert run.code != 0
    assert "| FAILED |" in run.text.splitlines()[0]
    assert "Installing the test tools failed" in run.text
    assert "no matching distribution (stand-in)" in run.section("Set-up output")


def test_a_crash_of_the_tool_still_gives_a_report_with_the_traceback(tmp_path: Path) -> None:
    suite = write_suite(tmp_path / "suite", {"test_x.py": "def test_x():\n    pass\n"})
    run = run_tool(tmp_path, suite, mode="crash")
    assert run.code != 0
    assert "| FAILED |" in run.text.splitlines()[0]
    assert "the tool itself broke (stand-in)" in run.text
    assert "Traceback" in run.text


# ------------------------------------------------------------------ the size bound


@pytest.mark.slow
def test_200_failures_of_300_kb_stay_under_the_size_bound_with_every_failure(
    tmp_path: Path,
) -> None:
    """The report of 200 failing tests with 300 KB of output each stays under 15 MB, names every
    one of them, and says for those it did not run again that it did not (the limit is 25).
    The loop that halves each failure's share is proven in the unit file.
    """
    body = (
        "import pytest\n\n"
        '@pytest.mark.parametrize("i", range(200))\n'
        "def test_big(i):\n"
        '    print("o" * 100_000)\n'
        '    assert False, "m" * 100_000 + " " + str(i)\n'
    )
    suite = write_suite(tmp_path / "suite", {"conftest.py": CONFTEST, "test_big.py": body})
    run = run_tool(tmp_path, suite, "--workers", "2", timeout_s=900.0)
    assert run.report.stat().st_size < 15_000_000, run.report.stat().st_size
    assert "failed 200" in run.text.splitlines()[0]
    blocks = run.failure_blocks()
    assert len(blocks) == 200
    ids = {m.group(1) for h in blocks if (m := re.search(r"test_big\[(\d+)\]", h))}
    assert ids == {str(i) for i in range(200)}
    for block in blocks.values():
        assert "process stalls during this test" in block
    summary = run.section("Summary")
    assert summary.count("[failed again alone]") == 25
    assert summary.count("not run again") == 175
    assert run.code != 0
    assert run.zip is not None
    assert run.zip.stat().st_size <= 50_000_000


# -- row 9: what is never in the file --

SCRUB_SUITE = r"""
import getpass
import json
import os
import socket
from pathlib import Path

HOME = str(Path.home())
USER = getpass.getuser()
HOST = socket.gethostname()
ROOT = os.environ["CR3_T_ROOT"]
INVENTED = [
    "/home/invented_person/project/file.py",
    "/Users/invented_person/Library/x",
    "C:\\Users\\invented_person\\Documents\\x.txt",
    "C:\\\\Users\\\\invented_person\\\\x",
    "C:\\Users\\INVENT~1\\AppData\\y",
    "10.20.30.40", "192.168.5.11", "8.8.8.8", "172.16.0.9", "169.254.1.2",
    "fe80::1ff:fe23:4567:890a", "2001:db8:85a3:0:0:8a2e:370:7334",
    "aa:bb:cc:dd:ee:ff", "AA-BB-CC-DD-EE-FF",
]
LOOPBACK = ["127.0.0.1", "127.1.2.3", "0.0.0.0"]
LINE = " | ".join(
    [ROOT + "/tests/x.py", ROOT.replace("/", "\\") + "\\y", HOME + "/.cache/z", USER, HOST,
     "user " + USER + " on host " + HOST, *INVENTED, *LOOPBACK]
)


def test_prints_everything(record_property):
    record_property("everything", LINE)
    print(LINE)
    folder = os.environ["CR3_REPORT_ATTACH_DIR"]
    with open(os.path.join(folder, "everything.txt"), "w", encoding="utf-8") as handle:
        handle.write(LINE + "\n")
    with open(os.path.join(folder, "everything.json"), "w", encoding="utf-8") as handle:
        handle.write(json.dumps({"line": LINE, "path": ROOT + "\\x"}))
    assert False, LINE
"""


def _name_regex(name: str) -> re.Pattern[str]:
    return re.compile(rf"(?<![A-Za-z0-9_]){re.escape(name)}(?![A-Za-z0-9_])", re.IGNORECASE)


def test_nothing_private_reaches_the_report_or_any_text_member_of_the_zip(tmp_path: Path) -> None:
    suite = write_suite(tmp_path / "suite", {"test_everything.py": SCRUB_SUITE})
    run = run_tool(tmp_path, suite, "--workers", "1", env={"CR3_T_ROOT": str(REPO_ROOT)})
    assert run.zip is not None
    texts = {"report": run.text}
    for name, data in run.zip_members().items():
        if name.endswith((".xml", ".jsonl", ".json", ".txt", ".log", ".md")):
            texts[name] = data.decode("utf-8", errors="replace")
    assert "attached/everything.txt" in texts
    assert "attached/everything.json" in texts
    assert any(n.startswith("junit/") for n in texts)
    assert any(n.startswith("records/") for n in texts)

    literals = [
        str(REPO_ROOT),
        str(REPO_ROOT.resolve()),
        str(Path.home()),
        "invented_person",
        "INVENT~1",
        "10.20.30.40",
        "192.168.5.11",
        "8.8.8.8",
        "172.16.0.9",
        "169.254.1.2",
        "fe80::1ff:fe23:4567:890a",
        "2001:db8:85a3:0:0:8a2e:370:7334",
        "aa:bb:cc:dd:ee:ff",
    ]
    host = socket.gethostname()
    words = {getpass.getuser(), host, platform.node(), host.split(".")[0]}
    words = {w for w in words if len(w) >= 3}
    for label, text in texts.items():
        lowered = text.lower()
        for literal in literals:
            assert literal.lower() not in lowered, f"{literal!r} in {label}"
            doubled = literal.replace("\\", "\\\\")
            assert doubled.lower() not in lowered, f"{doubled!r} in {label}"
        for word in words:
            assert not _name_regex(word).search(text), f"the name {word!r} in {label}"
        assert not re.search(r"(?i)\b(?:[0-9a-f]{2}[:-]){5}[0-9a-f]{2}\b", text), (
            f"a MAC address in {label}"
        )
    assert "127.0.0.1" in run.text  # loopback is kept
    assert "0.0.0.0" in run.text
    for marker in ("<ip>", "<ip6>", "<mac>", "<user>", "~"):
        assert marker in run.text, marker
