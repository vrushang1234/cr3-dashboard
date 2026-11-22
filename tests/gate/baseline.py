"""The gate baseline: `python -m tests.gate.baseline`.

Measures the two passes of the test gate exactly as `scripts/run_tests.py` runs them (the parallel
pass `-m "not soak and not serial"`, the serial pass `-n 0 -m "serial and not soak"`) and writes
`tests/gate/baseline.json`:

* per pass: the wall time, the test ids and each test's duration (from `--junitxml`, with
  `--durations=0` kept in the log), each the MEDIAN of `--runs` runs (default 3);
* per test file: its markers (read from the source), its number of tests, its total time and the
  longest single test (the longest wait it makes, read from the durations, not from the source);
* the frontend and browser suites' wall times and test counts, where `node_modules` exists;
* the commit, the machine and the load it saw, and a free-text note (`--note`).

A pass can be run in one process (`--chunk-files 0`: the wall time is that of one pytest process,
the figure T7.13 compares against) or in chunks of that many files (the default 12), each chunk a
process of its own, so that one call of this tool fits in a limited time (`--budget-s`: no new
chunk starts once that many seconds have passed; run the same command again to go on, the state
is in `--state-dir`). A chunked pass's wall time is the sum of its chunks' and says so
(`"chunked": true`).

The measurement is only worth anything on a machine with nothing else running; the load average
before every chunk is kept, and `--note` says what else was running.

    python -m tests.gate.baseline --runs 3 --chunk-files 0       # the baseline of the milestone
    python -m tests.gate.baseline --pass serial --runs 1 --budget-s 540   # one slice, resumable
"""

from __future__ import annotations

import argparse
import ast
import json
import os
import platform
import re
import statistics
import subprocess
import sys
import time
import xml.etree.ElementTree as ET
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[2]
DEFAULT_OUT = ROOT / "tests" / "gate" / "baseline.json"
DEFAULT_STATE = ROOT / "data" / "gate-baseline"
PASSES: dict[str, list[str]] = {
    "parallel": ["-m", "not soak and not serial", "--dist", "loadfile"],
    "serial": ["-n", "0", "-m", "serial and not soak"],
}
_IGNORED_MARKS = frozenset(
    {"parametrize", "skip", "skipif", "xfail", "usefixtures", "filterwarnings", "timeout"}
)


def pytest_files(root: Path = ROOT) -> list[str]:
    """Every `test_*.py` under `tests/` as a posix path relative to `root`."""
    return sorted(p.relative_to(root).as_posix() for p in (root / "tests").rglob("test_*.py"))


def file_markers(path: Path) -> list[str]:
    """The `pytest.mark.<name>` names a file uses (decorators, `pytestmark`, `pytest.param`)."""
    try:
        tree = ast.parse(path.read_text(encoding="utf-8"))
    except OSError, SyntaxError:
        return []
    names: set[str] = set()
    for node in ast.walk(tree):
        if (
            isinstance(node, ast.Attribute)
            and isinstance(node.value, ast.Attribute)
            and node.value.attr == "mark"
            and isinstance(node.value.value, ast.Name)
            and node.value.value.id == "pytest"
            and node.attr not in _IGNORED_MARKS
        ):
            names.add(node.attr)
    return sorted(names)


def _git(*args: str) -> str:
    try:
        done = subprocess.run(
            ["git", *args], cwd=ROOT, capture_output=True, text=True, check=False, timeout=30
        )
    except OSError, subprocess.SubprocessError:
        return ""
    return done.stdout.strip()


def _load() -> float | None:
    try:
        return round(os.getloadavg()[0], 2)
    except AttributeError, OSError:
        return None


def junit_cases(junit: Path, root: Path = ROOT) -> list[dict[str, Any]]:
    """`[{id, file, seconds, outcome}]` of one junit file; `id` is `path::name`."""
    cases = []
    for case in ET.parse(junit).getroot().iter("testcase"):
        classname = case.get("classname", "")
        parts = classname.split(".")
        path = None
        for cut in range(len(parts), 0, -1):
            candidate = "/".join(parts[:cut]) + ".py"
            if (root / candidate).is_file():
                path = candidate
                extra = parts[cut:]
                break
        if path is None:
            path, extra = classname.replace(".", "/") + ".py", []
        name = "::".join([*extra, case.get("name", "")])
        outcome = "passed"
        if case.find("failure") is not None or case.find("error") is not None:
            outcome = "failed"
        elif case.find("skipped") is not None:
            outcome = "skipped"
        cases.append(
            {
                "id": f"{path}::{name}",
                "file": path,
                "seconds": float(case.get("time", 0.0)),
                "outcome": outcome,
            }
        )
    return cases


def _chunks(files: list[str], size: int) -> list[list[str]]:
    if size <= 0:
        return [[]]  # one process, the paths of pyproject (`testpaths`)
    return [files[i : i + size] for i in range(0, len(files), size)]


def _run_chunk(
    name: str, files: list[str], junit: Path, log: Path, workers: int, python: str
) -> dict[str, Any]:
    command = [
        python,
        "-m",
        "pytest",
        "-p",
        "no:cacheprovider",
        "-q",
        "--no-header",
        "--durations=0",
        "-o",
        "junit_family=xunit1",
        f"--junitxml={junit}",
        *PASSES[name],
    ]
    if name == "parallel":
        command += ["-n", str(workers)]
    command += files
    load_before = _load()
    started = time.perf_counter()
    done = subprocess.run(
        command, cwd=ROOT, capture_output=True, text=True, check=False, encoding="utf-8"
    )
    wall_s = time.perf_counter() - started
    log.write_text(done.stdout[-200_000:] + done.stderr[-20_000:], encoding="utf-8")
    return {
        "wall_s": wall_s,
        "exit": done.returncode,
        "load_before": load_before,
        "load_after": _load(),
    }


def run_passes(args: argparse.Namespace) -> bool:
    """Run (or go on running) the passes; True when every chunk of every run is done."""
    state: Path = args.state_dir
    state.mkdir(parents=True, exist_ok=True)
    started = time.perf_counter()
    complete = True
    for run in range(1, args.runs + 1):
        for name in args.passes:
            files = pytest_files()
            for index, chunk in enumerate(_chunks(files, args.chunk_files)):
                directory = state / f"run{run}" / name
                directory.mkdir(parents=True, exist_ok=True)
                junit = directory / f"chunk{index:03d}.xml"
                meta = directory / f"chunk{index:03d}.json"
                if junit.exists() and meta.exists():
                    continue
                if args.budget_s and time.perf_counter() - started > args.budget_s:
                    complete = False
                    continue
                print(f"run {run} {name} chunk {index}: {len(chunk) or 'all'} files", flush=True)
                info = _run_chunk(
                    name,
                    chunk,
                    junit,
                    directory / f"chunk{index:03d}.log",
                    args.workers,
                    args.python,
                )
                info["files"] = chunk
                meta.write_text(json.dumps(info), encoding="utf-8")
                print(
                    f"   {info['wall_s']:.0f} s, exit {info['exit']}, load {info['load_before']}",
                    flush=True,
                )
    return complete


def collect(args: argparse.Namespace) -> dict[str, Any]:
    """Medians over the runs found in the state directory."""
    state: Path = args.state_dir
    result: dict[str, Any] = {}
    for name in args.passes:
        walls: list[float] = []
        per_test: dict[str, list[float]] = {}
        outcomes: dict[str, str] = {}
        loads: list[float] = []
        chunked = False
        for run in range(1, args.runs + 1):
            directory = state / f"run{run}" / name
            metas = sorted(directory.glob("chunk*.json"))
            if not metas:
                continue
            chunked = chunked or len(metas) > 1
            walls.append(sum(json.loads(m.read_text(encoding="utf-8"))["wall_s"] for m in metas))
            for meta in metas:
                info = json.loads(meta.read_text(encoding="utf-8"))
                loads.extend(v for v in (info["load_before"], info["load_after"]) if v is not None)
                for case in junit_cases(meta.with_suffix(".xml")):
                    per_test.setdefault(case["id"], []).append(case["seconds"])
                    outcomes[case["id"]] = case["outcome"]
        if not walls:
            continue
        files: dict[str, dict[str, Any]] = {}
        for test_id, seconds in sorted(per_test.items()):
            path = test_id.split("::", 1)[0]
            entry = files.setdefault(
                path,
                {
                    "markers": file_markers(ROOT / path),
                    "tests": 0,
                    "total_s": 0.0,
                    "longest_wait_s": 0.0,
                    "longest_test": "",
                },
            )
            median_s = statistics.median(seconds)
            entry["tests"] += 1
            entry["total_s"] = round(entry["total_s"] + median_s, 3)
            if median_s > entry["longest_wait_s"]:
                entry["longest_wait_s"] = round(median_s, 3)
                entry["longest_test"] = test_id.split("::", 1)[1]
        counts = {
            k: sum(1 for o in outcomes.values() if o == k) for k in ("passed", "failed", "skipped")
        }
        result[name] = {
            "runs": len(walls),
            "chunked": chunked,
            "wall_s": round(statistics.median(walls), 1),
            "wall_s_each_run": [round(w, 1) for w in walls],
            "tests": len(per_test),
            "outcomes": counts,
            "load_average_min": min(loads) if loads else None,
            "load_average_max": max(loads) if loads else None,
            "files": dict(sorted(files.items())),
            "durations_s": {k: round(statistics.median(v), 3) for k, v in sorted(per_test.items())},
        }
    return result


def frontend() -> dict[str, Any]:
    """The vitest and Playwright suites: wall time and test count, or why they were not run."""
    folder = ROOT / "frontend"
    if not (folder / "node_modules").is_dir():
        return {"measured": False, "reason": "frontend/node_modules does not exist on this machine"}
    out: dict[str, Any] = {"measured": True}
    for name, command, key in (
        ("unit", ["npx", "vitest", "run", "--reporter=json"], "numTotalTests"),
        ("browser", ["npx", "playwright", "test", "--reporter=json"], None),
    ):
        started = time.perf_counter()
        try:
            done = subprocess.run(
                command, cwd=folder, capture_output=True, text=True, check=False, timeout=3600
            )
        except (OSError, subprocess.SubprocessError) as error:
            out[name] = {"measured": False, "reason": str(error)}
            continue
        wall_s = round(time.perf_counter() - started, 1)
        count: int | None = None
        match = re.search(r"\{.*\}", done.stdout, re.DOTALL)
        if match:
            try:
                data = json.loads(match.group(0))
                if key:
                    count = int(data[key])
                else:
                    stats = data.get("stats", {})
                    count = sum(
                        int(stats.get(k, 0)) for k in ("expected", "unexpected", "flaky", "skipped")
                    )
            except ValueError, KeyError, TypeError:
                count = None
        out[name] = {"wall_s": wall_s, "tests": count, "exit": done.returncode}
    return out


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m tests.gate.baseline", description=__doc__)
    parser.add_argument("--out", type=Path, default=DEFAULT_OUT)
    parser.add_argument("--state-dir", type=Path, default=DEFAULT_STATE)
    parser.add_argument("--runs", type=int, default=3)
    parser.add_argument("--pass", dest="passes", action="append", choices=sorted(PASSES))
    parser.add_argument("--workers", type=int, default=8, help="xdist workers of the parallel pass")
    parser.add_argument("--chunk-files", type=int, default=12, help="0: one process per pass")
    parser.add_argument("--budget-s", type=float, default=0.0, help="stop starting chunks after")
    parser.add_argument("--python", default=sys.executable)
    parser.add_argument("--note", default="")
    parser.add_argument("--frontend", action="store_true", help="also run the frontend suites")
    parser.add_argument(
        "--collect-only", action="store_true", help="run nothing: make the file from the state dir"
    )
    parser.add_argument("--no-write", action="store_true", help="measure only, do not write --out")
    args = parser.parse_args(argv)
    args.passes = args.passes or ["serial", "parallel"]

    complete = True if args.collect_only else run_passes(args)
    if not complete:
        print("budget used: run the same command again to go on")
        return 3
    document = {
        "commit": _git("rev-parse", "HEAD"),
        "commit_subject": _git("log", "-1", "--format=%s"),
        "machine": {
            "platform": platform.platform(),
            "python": platform.python_version(),
            "cpus": os.cpu_count(),
            "parallel_workers": args.workers,
        },
        "note": args.note,
        "passes": collect(args),
        "frontend": frontend()
        if args.frontend
        else {"measured": False, "reason": "not asked (--frontend)"},
    }
    if not args.no_write:
        args.out.write_text(json.dumps(document, indent=1) + "\n", encoding="utf-8")
        print(f"written {args.out}")
    for name, data in document["passes"].items():
        print(f"{name}: {data['tests']} tests, {data['wall_s']} s, {data['outcomes']}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
