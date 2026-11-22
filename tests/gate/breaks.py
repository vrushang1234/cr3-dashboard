"""The break catalogue's tool: `python -m tests.gate.breaks [--only ID ...]`.

Every entry of `tests/gate/breaks/*.json` is a deliberate break of the product that a test's
docstring names ("Proven by breaking the product: ..."), as a unified diff against one product
file. For each `runnable` entry this tool

1. copies the checkout (everything but `.git`, dependency folders and caches) to a scratch
   directory OUTSIDE the checkout, once per run;
2. applies the entry's patch to the file in the copy (in memory first: a patch that does not apply
   writes nothing);
3. runs the entry's `caught_by` tests in the copy with `-n 0`;
4. puts the file back, and reports

   * `caught`: at least one of the named tests failed;
   * `missed`: all of them passed (a finding: the docstring's claim is false or the test has been
     weakened since);
   * `stale`: the patch no longer applies;
   * `error`: the tests could not run (nothing collected, a collection error, the time limit).

An entry whose `caught_by` names a browser test (`tests/e2e/<file>.spec.ts::<test title>`) is run
in the browser suite: once per run the checkout's installed `frontend/node_modules` and
`tests/e2e/node_modules` are COPIED into the scratch copy (never linked: a build could write
through a link into the checkout, and `npm ci` is not repeated per entry); for the entry the page
is built in the copy (`npm run build`) and `npx playwright test <file> -g <titles>` runs there
against that build. Caught = a named test failed, as for pytest.

The checkout is never written: not a product file, not a test, not a cache. The copy is removed
when the tool ends, also when it is interrupted (Ctrl+C, SIGTERM, a crash). The tool never
commits. It is not part of the gate (one to two hours for the whole catalogue).

Other commands: `--list` (the entries and their status), `--check` (do the patches still apply
to the checkout; no test is run), `--coverage` (the "Proven by breaking the product" docstrings of
the tests that no entry names), `--report FILE` (the results as JSON).
"""

from __future__ import annotations

import argparse
import ast
import json
import os
import re
import shutil
import signal
import subprocess
import sys
import tempfile
import time
import xml.etree.ElementTree as ET
from dataclasses import dataclass, field
from pathlib import Path
from types import FrameType

from tests.gate.patching import PatchStale, apply_patch

GATE_DIR = Path(__file__).resolve().parent
DEFAULT_BREAKS_DIR = GATE_DIR / "breaks"
DEFAULT_ROOT = GATE_DIR.parents[1]
_IGNORE = (
    ".git",
    "node_modules",
    "__pycache__",
    ".venv",
    ".venv-test",
    ".pytest_cache",
    ".ruff_cache",
    ".hypothesis",
    "data",
    "logs",
    "dist",
)
STATUSES = ("runnable", "prose", "redundant")
_PHRASE = re.compile(r"Proven by breaking( the product)?")


@dataclass(frozen=True)
class Entry:
    """One catalogue entry (the fields of docs/tasks/M7-hardening.md section 5.2)."""

    id: str
    source: str
    product_file: str
    patch: str
    caught_by: tuple[str, ...]
    rule: str
    status: str
    docstring: str = ""
    note: str = ""


@dataclass
class Result:
    id: str
    outcome: str  # caught | missed | stale | error
    seconds: float
    failed: list[str] = field(default_factory=list)
    detail: str = ""


def load_entries(breaks_dir: Path = DEFAULT_BREAKS_DIR) -> list[Entry]:
    """Every entry of the directory, in id order."""
    entries = []
    for path in sorted(breaks_dir.glob("B*.json"), key=lambda p: int(p.stem[1:])):
        data = json.loads(path.read_text(encoding="utf-8"))
        entries.append(
            Entry(
                id=data["id"],
                source=data["source"],
                product_file=data.get("product_file", ""),
                patch=data.get("patch", ""),
                caught_by=tuple(data.get("caught_by", ())),
                rule=data.get("rule", ""),
                status=data["status"],
                docstring=data.get("docstring", ""),
                note=data.get("note", ""),
            )
        )
    return entries


def _expected(test_id: str) -> tuple[str, str]:
    """The junit classname and the function name of a pytest id `path::[Class::]func`."""
    parts = test_id.split("::")
    module = parts[0].removesuffix(".py").replace("/", ".")
    return ".".join([module, *parts[1:-1]]), parts[-1]


def _failed_ids(junit: Path) -> list[tuple[str, str]]:
    failed = []
    if not junit.exists():
        return failed
    for case in ET.parse(junit).getroot().iter("testcase"):
        if case.find("failure") is not None or case.find("error") is not None:
            failed.append((case.get("classname", ""), case.get("name", "")))
    return failed


def _named(failed: list[tuple[str, str]], caught_by: tuple[str, ...]) -> list[str]:
    hits = []
    for test_id in caught_by:
        classname, func = _expected(test_id)
        for got_class, got_name in failed:
            if "::" not in test_id and (
                got_class == classname or got_class.startswith(classname + ".")
            ):
                hits.append(test_id)
                break
            if got_class == classname and (got_name == func or got_name.startswith(func + "[")):
                hits.append(test_id)
                break
    return hits


def copy_checkout(root: Path, scratch: Path) -> None:
    """Copy the checkout to `scratch` (a folder that does not exist yet): everything but `.git`,
    the dependency folders, caches and the data and log folders. Also used by the probe of WP9,
    which starts the real tools against such a copy."""

    def ignore(_dir: str, names: list[str]) -> list[str]:
        return [n for n in names if n in _IGNORE or n.endswith(".pyc")]

    shutil.copytree(root, scratch, ignore=ignore, symlinks=False)


def _kill(process: subprocess.Popen[bytes]) -> None:
    try:
        if os.name == "posix":
            os.killpg(process.pid, signal.SIGKILL)
        else:
            process.kill()
    except ProcessLookupError, PermissionError, OSError:
        pass


def _run_pytest(
    scratch: Path, tests: tuple[str, ...], junit: Path, timeout_s: float
) -> tuple[int, str]:
    env = dict(os.environ)
    env["PYTHONDONTWRITEBYTECODE"] = "1"
    env["PYTHONPATH"] = os.pathsep.join(p for p in (str(scratch), env.get("PYTHONPATH", "")) if p)
    command = [
        sys.executable,
        "-m",
        "pytest",
        "-p",
        "no:cacheprovider",
        "-n",
        "0",
        "-q",
        "--no-header",
        "-o",
        "junit_family=xunit1",
        f"--junitxml={junit}",
        *tests,
    ]
    process = subprocess.Popen(
        command,
        cwd=scratch,
        env=env,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        start_new_session=os.name == "posix",
    )
    try:
        out, _ = process.communicate(timeout=timeout_s)
    except subprocess.TimeoutExpired:
        _kill(process)
        process.communicate()
        return -1, "time limit"
    except BaseException:
        _kill(process)
        raise
    return process.returncode, out.decode("utf-8", "replace")


def is_browser_test(test_id: str) -> bool:
    """A browser test id is `tests/e2e/<file>.spec.ts::<test title>`."""
    return test_id.split("::", maxsplit=1)[0].endswith(".spec.ts")


def prepare_browser(root: Path, scratch: Path) -> float:
    """Copy the checkout's installed dependency folders of the page and of the browser suite into
    the scratch copy (a real copy, symlinks kept as links inside the folder), once per run.
    Returns the seconds the copy took."""
    started = time.perf_counter()
    for relative in ("frontend/node_modules", "tests/e2e/node_modules"):
        source = root / relative
        if not source.is_dir():
            raise FileNotFoundError(
                f"{relative} is not installed in the checkout: run `npm ci` there first"
            )
        shutil.copytree(source, scratch / relative, symlinks=True)
    return time.perf_counter() - started


def _build_command() -> list[str]:
    return [shutil.which("npm") or "npm", "run", "build"]


def _playwright_command(files: list[str], titles: list[str]) -> list[str]:
    pattern = "|".join(re.escape(t) for t in titles)
    return [
        shutil.which("npx") or "npx",
        "playwright",
        "test",
        *files,
        "-g",
        pattern,
        "--workers=1",
        "--reporter=json",
    ]


def _run_group(
    command: list[str], cwd: Path, env: dict[str, str], timeout_s: float
) -> tuple[int, str]:
    process = subprocess.Popen(
        command,
        cwd=cwd,
        env=env,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        start_new_session=os.name == "posix",
    )
    try:
        out, _ = process.communicate(timeout=timeout_s)
    except subprocess.TimeoutExpired:
        _kill(process)
        process.communicate()
        return -1, "time limit"
    except BaseException:
        _kill(process)
        raise
    return process.returncode, out.decode("utf-8", "replace")


def _playwright_failed(report: Path) -> list[str]:
    """Titles of the tests that failed (status `unexpected`) in a Playwright JSON report."""
    if not report.exists():
        return []
    failed: list[str] = []

    def walk(suite: dict[str, object]) -> None:
        for spec in suite.get("specs", []):  # type: ignore[attr-defined]
            if any(t.get("status") == "unexpected" for t in spec.get("tests", [])):
                failed.append(str(spec.get("title", "")))
        for child in suite.get("suites", []):  # type: ignore[attr-defined]
            walk(child)

    for top in json.loads(report.read_text(encoding="utf-8")).get("suites", []):
        walk(top)
    return failed


def run_browser(entry: Entry, scratch: Path, timeout_s: float) -> tuple[str, list[str], str]:
    """Build the page in `scratch` and run the entry's browser tests there. Returns
    (`caught`|`missed`|`error`, the failed ids, detail)."""
    ids = [t for t in entry.caught_by if is_browser_test(t)]
    files = sorted({t.split("::")[0].removeprefix("tests/e2e/") for t in ids})
    titles = [t.split("::", 1)[1] for t in ids if "::" in t]
    env = dict(os.environ)
    env["CR3_PYTHON"] = sys.executable
    env["CR3_E2E_UI_DIR"] = str(scratch / "frontend" / "dist")
    env.pop("CI", None)
    code, output = _run_group(_build_command(), scratch / "frontend", env, timeout_s)
    if code != 0:
        tail = " | ".join(output.strip().splitlines()[-3:])
        return "error", [], f"the page did not build (exit {code}): {tail}"
    report = scratch / f".break-{entry.id}.json"
    env["PLAYWRIGHT_JSON_OUTPUT_NAME"] = str(report)
    code, output = _run_group(
        _playwright_command(files, titles), scratch / "tests" / "e2e", env, timeout_s
    )
    failed_titles = _playwright_failed(report)
    report.unlink(missing_ok=True)
    named = [
        t
        for t in ids
        if any(
            f.startswith(t.split("::", 1)[1]) or t.split("::", 1)[1].startswith(f)
            for f in failed_titles
        )
    ]
    if code == 0:
        return "missed", [], ""
    if code == 1 and named:
        return "caught", named, ""
    tail = " | ".join(output.strip().splitlines()[-3:])
    if code == 1:
        return "error", [], "tests failed, none of those named: " + tail
    return "error", [], f"playwright exit {code}: {tail}"


def run_entry(entry: Entry, root: Path, scratch: Path, timeout_s: float) -> Result:
    """Apply, run, put back, classify one runnable entry. `scratch` is the copy of `root`; for a
    browser entry its dependency folders have been copied in (`prepare_browser`)."""
    started = time.perf_counter()
    target = scratch / entry.product_file
    original_path = root / entry.product_file
    if not original_path.is_file():
        return Result(entry.id, "stale", 0.0, detail=f"{entry.product_file} does not exist")
    original = original_path.read_bytes()
    try:
        patched = apply_patch(original.decode("utf-8"), entry.patch)
    except PatchStale as error:
        return Result(entry.id, "stale", time.perf_counter() - started, detail=str(error))
    python_ids = tuple(t for t in entry.caught_by if not is_browser_test(t))
    has_browser = any(is_browser_test(t) for t in entry.caught_by)
    junit = scratch / f".break-{entry.id}.xml"
    code, output = 0, ""
    browser: tuple[str, list[str], str] | None = None
    try:
        target.write_bytes(patched.encode("utf-8"))
        if python_ids:
            code, output = _run_pytest(scratch, python_ids, junit, timeout_s)
        if has_browser:
            browser = run_browser(entry, scratch, timeout_s)
    finally:
        target.write_bytes(original)
    seconds = time.perf_counter() - started
    failed = _named(_failed_ids(junit), python_ids)
    junit.unlink(missing_ok=True)
    if browser is not None:
        failed = [*failed, *browser[1]]
        if python_ids:
            py_outcome = "caught" if code == 1 and failed else ("missed" if code == 0 else "error")
            if py_outcome == "caught" or browser[0] == "caught":
                return Result(entry.id, "caught", seconds, failed=failed)
            if py_outcome == "missed" and browser[0] == "missed":
                return Result(entry.id, "missed", seconds)
            return Result(entry.id, "error", seconds, detail=browser[2] or output[-200:])
        return Result(entry.id, browser[0], seconds, failed=failed, detail=browser[2])
    if code == 0:
        return Result(entry.id, "missed", seconds)
    if code == 1 and failed:
        return Result(entry.id, "caught", seconds, failed=failed)
    tail = " | ".join(output.strip().splitlines()[-3:])
    if code == 1:
        return Result(
            entry.id, "error", seconds, detail="tests failed, none of those named: " + tail
        )
    return Result(entry.id, "error", seconds, detail=f"pytest exit {code}: {tail}")


def run_catalogue(
    entries: list[Entry],
    root: Path = DEFAULT_ROOT,
    timeout_s: float = 900.0,
    scratch_parent: Path | None = None,
    echo: bool = True,
) -> list[Result]:
    """Run every runnable entry of `entries` against a scratch copy of `root`."""
    runnable = [e for e in entries if e.status == "runnable"]
    results: list[Result] = []
    scratch_dir = Path(tempfile.mkdtemp(prefix="cr3-breaks-", dir=scratch_parent))
    previous = signal.signal(signal.SIGTERM, _raise_interrupt)
    try:
        scratch = scratch_dir / "tree"
        copy_checkout(root, scratch)
        if any(is_browser_test(t) for e in runnable for t in e.caught_by):
            copy_s = prepare_browser(root, scratch)
            if echo:
                print(
                    f"dependency folders copied into the scratch copy in {copy_s:.1f} s", flush=True
                )
        for entry in runnable:
            result = run_entry(entry, root, scratch, timeout_s)
            results.append(result)
            if echo:
                print(
                    f"{result.id:6} {result.outcome:7} {result.seconds:7.1f} s  "
                    f"{entry.source}  {result.detail}",
                    flush=True,
                )
    finally:
        signal.signal(signal.SIGTERM, previous)
        shutil.rmtree(scratch_dir, ignore_errors=True)
    return results


def _raise_interrupt(_signum: int, _frame: FrameType | None) -> None:
    raise KeyboardInterrupt


def docstring_sources(root: Path = DEFAULT_ROOT) -> list[str]:
    """`path::name#k` for every docstring of `tests/` that says "Proven by breaking": the k-th
    occurrence in that docstring's text (0-based), `name` being `<module>` for a module's."""
    found = []
    for path in sorted((root / "tests").rglob("*.py")):
        if "gate" in path.relative_to(root / "tests").parts[:1]:
            continue
        tree = ast.parse(path.read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            if not isinstance(
                node, ast.FunctionDef | ast.AsyncFunctionDef | ast.ClassDef | ast.Module
            ):
                continue
            doc = ast.get_docstring(node, clean=True)
            if not doc:
                continue
            flat = re.sub(r"\s+", " ", doc)
            name = getattr(node, "name", "<module>")
            for k, _ in enumerate(_PHRASE.finditer(flat)):
                found.append(f"{path.relative_to(root).as_posix()}::{name}#{k}")
    return found


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m tests.gate.breaks", description=__doc__)
    parser.add_argument("--only", nargs="+", metavar="ID", help="run only these entries (B12 ...)")
    parser.add_argument("--list", action="store_true", help="list the entries and exit")
    parser.add_argument("--check", action="store_true", help="only see whether the patches apply")
    parser.add_argument("--coverage", action="store_true", help="docstrings with no entry")
    parser.add_argument("--report", metavar="FILE", help="write the results here as JSON")
    parser.add_argument("--timeout", type=float, default=900.0, help="seconds per entry")
    parser.add_argument("--root", type=Path, default=DEFAULT_ROOT)
    parser.add_argument("--breaks-dir", type=Path, default=DEFAULT_BREAKS_DIR)
    args = parser.parse_args(argv)

    entries = load_entries(args.breaks_dir)
    if args.list:
        for e in entries:
            print(f"{e.id:6} {e.status:9} {e.source}")
        return 0
    if args.check:
        stale = 0
        for e in entries:
            if not e.patch:
                continue
            try:
                apply_patch((args.root / e.product_file).read_text(encoding="utf-8"), e.patch)
            except (PatchStale, OSError) as error:
                stale += 1
                print(f"{e.id:6} stale  {e.product_file}: {error}")
        print(f"{stale} stale of {sum(1 for e in entries if e.patch)} patches")
        return 1 if stale else 0
    if args.coverage:
        have = {e.source for e in entries}
        missing = [s for s in docstring_sources(args.root) if s not in have]
        print(f"{len(missing)} docstrings without an entry")
        for s in missing:
            print("  ", s)
        return 1 if missing else 0
    if args.only:
        wanted = set(args.only)
        unknown = wanted - {e.id for e in entries}
        if unknown:
            print("unknown entries:", ", ".join(sorted(unknown)), file=sys.stderr)
            return 2
        entries = [e for e in entries if e.id in wanted]

    started = time.perf_counter()
    try:
        results = run_catalogue(entries, args.root, args.timeout)
    except KeyboardInterrupt:
        print("interrupted: the scratch copy was removed, the checkout was not touched")
        return 130
    total_s = time.perf_counter() - started
    counts: dict[str, int] = {}
    for r in results:
        counts[r.outcome] = counts.get(r.outcome, 0) + 1
    print(
        f"{len(results)} runnable entries run in {total_s:.0f} s: "
        + ", ".join(f"{n} {k}" for k, n in sorted(counts.items()))
    )
    if args.report:
        Path(args.report).write_text(
            json.dumps(
                {
                    "seconds": round(total_s, 1),
                    "counts": counts,
                    "results": [r.__dict__ for r in results],
                },
                indent=1,
            )
            + "\n",
            encoding="utf-8",
        )
    return 0 if set(counts) <= {"caught"} else 1


if __name__ == "__main__":
    raise SystemExit(main())
