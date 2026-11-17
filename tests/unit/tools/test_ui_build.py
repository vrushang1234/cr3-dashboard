"""T2.10 criterion 4: the UI build and its swap (tools.md 7), with the runner replaced."""

from __future__ import annotations

import hashlib
import json
import shutil
from collections.abc import Callable, Sequence
from pathlib import Path

import pytest

from backend.tools.ui_build import (
    TOKEN_PLACEHOLDER,
    UiBuildError,
    build_and_swap,
    read_current_build,
    validate_build,
)

SCHEMA = b'{"openapi": "3.1.0"}\n'
SHA = hashlib.sha256(SCHEMA).hexdigest()


@pytest.fixture
def repo(tmp_path: Path) -> Path:
    root = tmp_path / "repo"
    (root / "backend" / "api").mkdir(parents=True)
    (root / "backend" / "api" / "openapi.json").write_bytes(SCHEMA)
    (root / "frontend").mkdir()
    return root


def write_build(
    folder: Path,
    build_id: str = "b1",
    *,
    sha: str = SHA,
    tokens: int = 1,
    files: Sequence[str] = ("index.html",),
    info: dict[str, object] | None = None,
) -> None:
    folder.mkdir(parents=True, exist_ok=True)
    (folder / "index.html").write_text(
        "<html>" + (f'<meta content="{TOKEN_PLACEHOLDER}">' * tokens) + "</html>", encoding="utf-8"
    )
    document = (
        info
        if info is not None
        else {"buildId": build_id, "apiSchemaSha256": sha, "files": list(files)}
    )
    (folder / "build-info.json").write_text(json.dumps(document), encoding="utf-8")


def runner(
    calls: list[tuple[tuple[str, ...], Path | None]],
    *,
    build_id: str = "b1",
    ci_code: int = 0,
    build_code: int = 0,
    write: Callable[[Path], None] | None = None,
) -> Callable[[Sequence[str], Path | None], int]:
    def run(argv: Sequence[str], cwd: Path | None) -> int:
        calls.append((tuple(argv), cwd))
        text = " ".join(argv)
        if "ci" in argv:
            return ci_code
        if "--outDir" in argv or "build" in argv:
            out = Path(argv[argv.index("--outDir") + 1])
            if build_code == 0:
                (write or (lambda folder: write_build(folder, build_id)))(out)
            return build_code
        raise AssertionError(f"unexpected command {text}")

    return run


def current(data_dir: Path) -> dict[str, object]:
    document: dict[str, object] = json.loads(
        (data_dir / "ui" / "current.json").read_text(encoding="utf-8")
    )
    return document


def test_validate_build_accepts_a_good_build(tmp_path: Path) -> None:
    write_build(tmp_path / "b", "abc", files=("index.html", "build-info.json"))
    build = validate_build(tmp_path / "b")
    assert build.build_id == "abc"
    assert build.api_schema_sha256 == SHA
    assert build.folder == tmp_path / "b"


@pytest.mark.parametrize(
    "case",
    [
        "no_index",
        "no_token",
        "two_tokens",
        "no_info",
        "info_not_json",
        "no_build_id",
        "empty_build_id",
        "no_hash",
        "missing_file",
    ],
)
def test_validate_build_refuses_each_defect(tmp_path: Path, case: str) -> None:
    folder = tmp_path / "b"
    write_build(folder, tokens=2 if case == "two_tokens" else 0 if case == "no_token" else 1)
    if case == "no_index":
        (folder / "index.html").unlink()
    elif case == "no_info":
        (folder / "build-info.json").unlink()
    elif case == "info_not_json":
        (folder / "build-info.json").write_text("{nope", encoding="utf-8")
    elif case == "no_build_id":
        write_build(folder, info={"apiSchemaSha256": SHA, "files": ["index.html"]})
    elif case == "empty_build_id":
        write_build(folder, info={"buildId": "", "apiSchemaSha256": SHA, "files": ["index.html"]})
    elif case == "no_hash":
        write_build(folder, info={"buildId": "x", "files": ["index.html"]})
    elif case == "missing_file":
        write_build(folder, files=("index.html", "assets/gone.js"))
    with pytest.raises(UiBuildError) as info:
        validate_build(folder)
    assert str(info.value) or info.value.args


def test_read_current_build_without_a_swap_is_none(tmp_path: Path) -> None:
    assert read_current_build(tmp_path / "data") is None


def test_a_good_build_becomes_current(repo: Path, tmp_path: Path) -> None:
    data = tmp_path / "data"
    calls: list[tuple[tuple[str, ...], Path | None]] = []
    build = build_and_swap(repo, data, runner(calls))
    assert build.build_id == "b1"
    assert build.folder == data / "ui" / "builds" / "b1"
    assert current(data) == {"format_version": 1, "build_id": "b1", "previous_build_id": None}
    assert (data / "ui" / "builds" / "b1" / "index.html").exists()
    assert not [p for p in (data / "ui" / "builds").iterdir() if p.name.startswith(".tmp-")]
    assert calls[0][1] == repo / "frontend"
    assert "ci" in calls[0][0]
    assert any("--outDir" in argv for argv, _ in calls)
    read = read_current_build(data)
    assert read is not None
    assert read.build_id == "b1"


def test_the_old_build_becomes_previous_and_older_ones_and_temporaries_are_removed(
    repo: Path, tmp_path: Path
) -> None:
    data = tmp_path / "data"
    for build_id in ("b1", "b2"):
        build_and_swap(repo, data, runner([], build_id=build_id))
    assert current(data) == {"format_version": 1, "build_id": "b2", "previous_build_id": "b1"}
    stale = data / "ui" / "builds" / ".tmp-stale"
    stale.mkdir()
    (stale / "junk").write_text("x", encoding="utf-8")
    (data / "ui" / "builds" / "ancient").mkdir()
    build_and_swap(repo, data, runner([], build_id="b3"))
    assert current(data) == {"format_version": 1, "build_id": "b3", "previous_build_id": "b2"}
    assert sorted(p.name for p in (data / "ui" / "builds").iterdir()) == ["b2", "b3"]


@pytest.mark.parametrize(
    "failure",
    ["npm_ci", "build_exit", "no_token", "two_tokens", "no_build_id", "wrong_hash", "missing_file"],
)
def test_a_build_that_fails_leaves_the_current_one_untouched(
    repo: Path, tmp_path: Path, failure: str
) -> None:
    data = tmp_path / "data"
    build_and_swap(repo, data, runner([], build_id="good"))
    before_json = (data / "ui" / "current.json").read_bytes()
    before_files = sorted(
        str(p.relative_to(data)) for p in (data / "ui" / "builds" / "good").rglob("*")
    )
    kwargs: dict[str, object] = {"build_id": "bad"}
    if failure == "npm_ci":
        kwargs["ci_code"] = 1
    elif failure == "build_exit":
        kwargs["build_code"] = 1
    else:

        def bad(folder: Path, failure: str = failure) -> None:
            write_build(
                folder,
                "bad",
                tokens={"no_token": 0, "two_tokens": 2}.get(failure, 1),
                sha="0" * 64 if failure == "wrong_hash" else SHA,
                files=("index.html", "nope.js") if failure == "missing_file" else ("index.html",),
                info={"apiSchemaSha256": SHA, "files": ["index.html"]}
                if failure == "no_build_id"
                else None,
            )

        kwargs["write"] = bad
    with pytest.raises(UiBuildError):
        build_and_swap(repo, data, runner([], **kwargs))  # type: ignore[arg-type]
    assert (data / "ui" / "current.json").read_bytes() == before_json
    assert (
        sorted(str(p.relative_to(data)) for p in (data / "ui" / "builds" / "good").rglob("*"))
        == before_files
    )
    names = sorted(p.name for p in (data / "ui" / "builds").iterdir())
    assert names == ["good"]  # no temporary folder and no half-made "bad" build
    read = read_current_build(data)
    assert read is not None
    assert read.build_id == "good"


def test_a_missing_runner_program_is_a_failed_step_not_a_crash(repo: Path, tmp_path: Path) -> None:
    def run(argv: Sequence[str], cwd: Path | None) -> int:  # noqa: ARG001
        return 127

    with pytest.raises(UiBuildError):
        build_and_swap(repo, tmp_path / "data", run)
    assert not (tmp_path / "data" / "ui" / "current.json").exists()


def test_an_invalid_current_build_is_not_returned(repo: Path, tmp_path: Path) -> None:
    data = tmp_path / "data"
    build_and_swap(repo, data, runner([]))
    shutil.rmtree(data / "ui" / "builds" / "b1")
    assert read_current_build(data) is None
