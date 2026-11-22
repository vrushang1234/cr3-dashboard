"""Tests of the break catalogue's tool (`tests/gate/breaks.py`), T7.3 acceptance criterion 4.

Each test builds a small project of its own in `tmp_path` (a product module, a test of it, a git
repository) and runs the tool on that, never on this checkout: a patch that changes nothing is
`missed`; a patch that does not apply is `stale`; a break the test sees is `caught`; the tree's
`git status` is the same after a run, and also after a run that was interrupted; and the scratch
copy is gone.

Seen to fail with the tool broken: `run_entry` writing the patched file to the checkout instead
of the scratch copy made the status, the tree and both interrupt tests fail (4 failed). The
`finally` that puts the scratch file back is not tested: every entry patches a fresh copy of the
checkout's text, so the restore is only a second line.
"""

from __future__ import annotations

import dataclasses
import json
import os
import signal
import subprocess
import sys
import time
from pathlib import Path

import pytest

from tests.gate import breaks
from tests.gate.patching import PatchStale, apply_patch, make_diff

PRODUCT = "def answer() -> int:\n    return 42\n\n\ndef unused() -> int:\n    return 1\n"
TEST = (
    "from backend.mod import answer\n\n\n"
    "def test_answer() -> None:\n    assert answer() == 42\n\n\n"
    "def test_other() -> None:\n    assert answer() > 0\n"
)
SLOW_TEST = (
    "import time\n\nfrom backend.mod import answer\n\n\n"
    "def test_slow() -> None:\n    time.sleep(60)\n    assert answer() == 42\n"
)


def _git(root: Path, *args: str) -> str:
    done = subprocess.run(
        ["git", "-c", "user.name=t", "-c", "user.email=t@example.invalid", *args],
        cwd=root,
        capture_output=True,
        text=True,
        check=True,
    )
    return done.stdout


@pytest.fixture
def project(tmp_path: Path) -> Path:
    root = tmp_path / "project"
    (root / "backend").mkdir(parents=True)
    (root / "tests").mkdir()
    (root / "backend" / "__init__.py").write_text("", encoding="utf-8")
    (root / "backend" / "mod.py").write_text(PRODUCT, encoding="utf-8")
    (root / "tests" / "test_mod.py").write_text(TEST, encoding="utf-8")
    (root / "tests" / "test_slow.py").write_text(SLOW_TEST, encoding="utf-8")
    (root / "pyproject.toml").write_text(
        '[tool.pytest.ini_options]\npythonpath = ["."]\ntestpaths = ["tests"]\n', encoding="utf-8"
    )
    _git(root, "init", "-q")
    _git(root, "add", "-A")
    _git(root, "commit", "-q", "-m", "x")
    return root


def _entry(
    entry_id: str,
    patch: str,
    caught_by: tuple[str, ...] = ("tests/test_mod.py::test_answer",),
    status: str = "runnable",
) -> breaks.Entry:
    return breaks.Entry(
        id=entry_id,
        source="tests/test_mod.py::test_answer#0",
        product_file="backend/mod.py",
        patch=patch,
        caught_by=caught_by,
        rule="the product no longer answers 42",
        status=status,
    )


def _breaking() -> str:
    return make_diff("backend/mod.py", PRODUCT, PRODUCT.replace("return 42", "return 41"))


def _harmless() -> str:
    return make_diff("backend/mod.py", PRODUCT, PRODUCT.replace("return 1", "return 2"))


def _run(entries: list[breaks.Entry], root: Path, tmp_path: Path) -> dict[str, breaks.Result]:
    scratch_parent = tmp_path / "scratch"
    scratch_parent.mkdir(exist_ok=True)
    results = breaks.run_catalogue(
        entries, root=root, timeout_s=120.0, scratch_parent=scratch_parent, echo=False
    )
    assert list(scratch_parent.iterdir()) == [], "the scratch copy was left behind"
    return {r.id: r for r in results}


def _tree(root: Path) -> dict[str, bytes]:
    return {
        p.relative_to(root).as_posix(): p.read_bytes()
        for p in sorted(root.rglob("*"))
        if p.is_file() and ".git" not in p.relative_to(root).parts
    }


def test_a_break_the_test_sees_is_caught(project: Path, tmp_path: Path) -> None:
    results = _run([_entry("B1", _breaking())], project, tmp_path)
    assert results["B1"].outcome == "caught", results["B1"]
    assert results["B1"].failed == ["tests/test_mod.py::test_answer"]


def test_a_patch_that_changes_nothing_is_missed(project: Path, tmp_path: Path) -> None:
    empty = _entry("B1", "")
    same_text = _entry("B2", make_diff("backend/mod.py", PRODUCT, PRODUCT))
    harmless = _entry("B3", _harmless())
    results = _run([empty, same_text, harmless], project, tmp_path)
    assert {k: v.outcome for k, v in results.items()} == {
        "B1": "missed",
        "B2": "missed",
        "B3": "missed",
    }


def test_a_patch_that_does_not_apply_is_stale(project: Path, tmp_path: Path) -> None:
    other = PRODUCT.replace("return 42", "return 7")
    does_not_match = make_diff("backend/mod.py", other, other.replace("return 7", "return 8"))
    results = _run(
        [
            _entry("B1", does_not_match),
            _entry("B2", "not a diff at all\n"),
            dataclasses.replace(_entry("B3", _breaking()), product_file="backend/gone.py"),
        ],
        project,
        tmp_path,
    )
    assert {k: v.outcome for k, v in results.items()} == {
        "B1": "stale",
        "B2": "stale",
        "B3": "stale",
    }


def test_a_test_that_cannot_run_is_an_error_not_a_miss(project: Path, tmp_path: Path) -> None:
    results = _run(
        [_entry("B1", _breaking(), caught_by=("tests/test_mod.py::test_that_does_not_exist",))],
        project,
        tmp_path,
    )
    assert results["B1"].outcome == "error", results["B1"]


def test_a_named_test_that_still_passes_is_a_miss_whatever_else_breaks(
    project: Path, tmp_path: Path
) -> None:
    patch = make_diff("backend/mod.py", PRODUCT, PRODUCT.replace("return 42", "return 41"))
    results = _run(
        [_entry("B1", patch, caught_by=("tests/test_mod.py::test_other",))], project, tmp_path
    )
    # test_other (answer() > 0) still passes with 41, though test_answer would fail: missed
    assert results["B1"].outcome == "missed", results["B1"]


def test_the_trees_git_status_is_unchanged_after_a_run(project: Path, tmp_path: Path) -> None:
    before_files = _tree(project)
    before_status = _git(project, "status", "--porcelain")
    entries = [
        _entry("B1", _breaking()),
        _entry("B2", _harmless()),
        _entry("B3", "garbage\n"),
        _entry("B4", _breaking()),
    ]
    results = _run(entries, project, tmp_path)
    assert [results[k].outcome for k in ("B1", "B2", "B3", "B4")] == [
        "caught",
        "missed",
        "stale",
        "caught",
    ]  # B4 after B1: the file was put back, so the second break is seen on a clean copy
    assert _git(project, "status", "--porcelain") == before_status == ""
    assert _git(project, "diff", "--stat") == ""
    assert _tree(project) == before_files


@pytest.mark.skipif(sys.platform == "win32", reason="signals are sent as on POSIX")
@pytest.mark.parametrize("sig", [signal.SIGINT, signal.SIGTERM], ids=["ctrl-c", "sigterm"])
def test_an_interrupted_run_leaves_the_tree_and_the_temp_folder_as_it_found_them(
    project: Path, tmp_path: Path, sig: signal.Signals
) -> None:
    """The slow test holds the run in the middle of an entry, in the scratch copy; the signal ends
    the tool; the checkout is as it was and no scratch copy is left."""
    catalogue = tmp_path / "breaks"
    catalogue.mkdir()
    entry = {
        "id": "B1",
        "source": "tests/test_slow.py::test_slow#0",
        "product_file": "backend/mod.py",
        "patch": _breaking(),
        "caught_by": ["tests/test_slow.py::test_slow"],
        "rule": "x",
        "status": "runnable",
    }
    (catalogue / "B1.json").write_text(json.dumps(entry), encoding="utf-8")
    temp = tmp_path / "temp"
    temp.mkdir()
    env = {**os.environ, "TMPDIR": str(temp), "TEMP": str(temp), "TMP": str(temp)}
    before_files = _tree(project)
    process = subprocess.Popen(
        [
            sys.executable,
            "-m",
            "tests.gate.breaks",
            "--root",
            str(project),
            "--breaks-dir",
            str(catalogue),
        ],
        cwd=Path(breaks.DEFAULT_ROOT),
        env=env,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
    )
    try:
        deadline = time.perf_counter() + 30.0
        copy = None
        while time.perf_counter() < deadline and copy is None:
            time.sleep(0.05)
            found = list(temp.glob("cr3-breaks-*/tree/backend/mod.py"))
            # the patched file is in the copy once the entry runs
            if found and "return 41" in found[0].read_text(encoding="utf-8"):
                copy = found[0]
        assert copy is not None, "the entry never started"
        process.send_signal(sig)
        out, _ = process.communicate(timeout=30)
    finally:
        if process.poll() is None:
            process.kill()
            process.communicate()
    assert process.returncode == 130, out
    assert "interrupted" in out
    assert list(temp.glob("cr3-breaks-*")) == [], "the scratch copy was left behind"
    assert _git(project, "status", "--porcelain") == ""
    assert _tree(project) == before_files


def test_the_patch_tool_applies_and_refuses_exactly() -> None:
    new = PRODUCT.replace("return 42", "return 41")
    diff = make_diff("backend/mod.py", PRODUCT, new)
    assert apply_patch(PRODUCT, diff) == new
    assert apply_patch(PRODUCT, "") == PRODUCT
    with pytest.raises(PatchStale):
        apply_patch(new, diff)  # applied twice
    with pytest.raises(PatchStale):
        apply_patch(PRODUCT, "nonsense\n")
    # a drifted line number is found again; an ambiguous place is not guessed
    shifted = "# one\n# two\n" + PRODUCT
    assert apply_patch(shifted, diff) == "# one\n# two\n" + new
    twice = PRODUCT + "\n\n" + PRODUCT
    assert diff.count("@@ -1,") == 1
    with pytest.raises(PatchStale, match="matches 2 places"):
        apply_patch(twice, diff.replace("@@ -1,", "@@ -5,"))


def test_the_catalogue_is_well_formed() -> None:
    """Every entry has the fields of M7 section 5.2; ids are `B` and a number, never repeated;
    a runnable entry has a patch of one product file under backend/, frontend/src/ or scripts/ and
    the tests it must fail; a prose or redundant entry says why."""
    entries = breaks.load_entries()
    assert len(entries) >= 100
    ids = [e.id for e in entries]
    assert len(set(ids)) == len(ids)
    for e in entries:
        assert e.id[0] == "B"
        assert e.id[1:].isdigit(), e.id
        assert e.status in breaks.STATUSES, e
        assert e.source, e
        assert e.docstring or e.source.startswith("BOARD.md"), e
        if e.status == "runnable":
            assert e.caught_by, e
            assert e.rule, e
            assert e.product_file.startswith(("backend/", "frontend/src/", "scripts/")), e
            assert e.patch.startswith(f"--- a/{e.product_file}\n+++ b/{e.product_file}\n"), e
            assert all(t.startswith("tests/") for t in e.caught_by), e
        else:
            assert e.note, e
    runnable = [e for e in entries if e.status == "runnable"]
    assert len(runnable) >= 100
    assert any(e.status == "redundant" for e in entries)  # ruling 139's ninth break


FAKE_BUILD = (
    "import pathlib, shutil; src = pathlib.Path('src/page.txt'); "
    "pathlib.Path('dist').mkdir(exist_ok=True); "
    "shutil.copy(src, 'dist/index.html'); "
    "assert pathlib.Path('node_modules/dep.txt').is_file() and "
    "not pathlib.Path('node_modules').is_symlink()"
)
FAKE_PLAYWRIGHT = (
    "import json, os, pathlib, sys; "
    "page = pathlib.Path('../../frontend/dist/index.html').read_text(); "
    "assert pathlib.Path('node_modules/dep.txt').is_file(); "
    "bad = 'BROKEN' in page; "
    "report = {'suites': [{'specs': [{'title': 'T1 the page', "
    "'tests': [{'status': 'unexpected' if bad else 'expected'}]}], 'suites': []}]}; "
    "pathlib.Path(os.environ['PLAYWRIGHT_JSON_OUTPUT_NAME']).write_text(json.dumps(report)); "
    "sys.exit(1 if bad else 0)"
)


def _add_page(project: Path) -> None:
    (project / "frontend" / "src").mkdir(parents=True)
    (project / "frontend" / "src" / "page.txt").write_text("fine\n", encoding="utf-8")


@pytest.fixture
def browser_project(project: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """The tiny project plus the page's files and installed dependency folders, with the build and
    the browser run replaced by two one-line Python programs (a real `npm run build` and a real
    Playwright run are measured by `--only` on the catalogue's page entries, not here)."""
    _add_page(project)
    for folder in ("frontend/node_modules", "tests/e2e/node_modules"):
        (project / folder).mkdir(parents=True)
        (project / folder / "dep.txt").write_text("dep\n", encoding="utf-8")
    monkeypatch.setattr(breaks, "_build_command", lambda: [sys.executable, "-c", FAKE_BUILD])
    monkeypatch.setattr(
        breaks,
        "_playwright_command",
        lambda _files, _titles: [sys.executable, "-c", FAKE_PLAYWRIGHT],
    )
    return project


def _page_entry(entry_id: str, new_text: str, title: str = "T1 the page") -> breaks.Entry:
    patch = make_diff("frontend/src/page.txt", "fine\n", new_text)
    return dataclasses.replace(
        _entry(entry_id, patch, caught_by=(f"tests/e2e/fake.spec.ts::{title}",)),
        product_file="frontend/src/page.txt",
    )


def test_a_browser_entry_builds_the_page_in_the_copy_and_is_caught_or_missed(
    browser_project: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Covered: dispatch by the `.spec.ts` id, the dependency folders COPIED once per run (real
    folders, never links, the checkout's own folders untouched), the build run in the copy after the
    patch, the verdict from the browser report (caught, missed, a failure of a test that is not the
    named one is an error), the checkout unchanged. Not covered here: a real `npm run build` and a
    real browser (the catalogue's page entries run with `--only`)."""
    copies: list[Path] = []
    real_copytree = breaks.shutil.copytree

    def counting(source: Path, destination: Path, *args: object, **kwargs: object) -> Path:
        if Path(source).name == "node_modules":
            copies.append(Path(destination))
        return real_copytree(source, destination, *args, **kwargs)  # type: ignore[arg-type]

    monkeypatch.setattr(breaks.shutil, "copytree", counting)
    before_files = _tree(browser_project)
    before_status = _git(browser_project, "status", "--porcelain")
    entries = [
        _page_entry("B1", "BROKEN\n"),
        _page_entry("B2", "still fine\n"),
        _page_entry("B3", "BROKEN again\n"),
        _page_entry("B4", "BROKEN\n", title="T9 another test"),
    ]
    results = _run(entries, browser_project, tmp_path)
    assert [results[k].outcome for k in ("B1", "B2", "B3", "B4")] == [
        "caught",
        "missed",
        "caught",
        "error",
    ], results
    assert results["B1"].failed == ["tests/e2e/fake.spec.ts::T1 the page"]
    assert len(copies) == 2, f"the two dependency folders are copied once per run: {copies}"
    assert _git(browser_project, "status", "--porcelain") == before_status
    assert _tree(browser_project) == before_files
    assert not (browser_project / "frontend" / "dist").exists(), "the build wrote into the checkout"


def test_a_browser_entry_without_installed_dependencies_says_so(
    project: Path, tmp_path: Path
) -> None:
    _add_page(project)
    scratch_parent = tmp_path / "scratch"
    scratch_parent.mkdir()
    with pytest.raises(FileNotFoundError, match="npm ci"):
        breaks.run_catalogue(
            [_page_entry("B1", "BROKEN\n")],
            root=project,
            timeout_s=60.0,
            scratch_parent=scratch_parent,
            echo=False,
        )
    assert list(scratch_parent.iterdir()) == [], "the scratch copy was left behind"
