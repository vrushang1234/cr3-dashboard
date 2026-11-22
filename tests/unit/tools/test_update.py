"""T2.10 criteria 1 and 3: `update` (tools.md 3) with the runner replaced and no real git."""

from __future__ import annotations

import contextlib
import io
from collections.abc import Sequence
from pathlib import Path

import pytest

from backend.tools import _common, update
from tests.childproc import hold_instance


class Git:
    """A fake runner that answers the git commands of the rulings and records every call."""

    def __init__(
        self,
        *,
        dirty: str = "",
        branch: str | None = "main",
        tags: Sequence[str] = ("phase-0", "phase-1"),
        setup_code: int = 0,
    ) -> None:
        self.calls: list[tuple[str, ...]] = []
        self.dirty, self.branch, self.tags, self.setup_code = dirty, branch, tags, setup_code

    def __call__(self, argv: Sequence[str], cwd: Path | None) -> int:  # noqa: ARG002
        self.calls.append(tuple(argv))
        text = " ".join(argv)
        if text.startswith("git status --porcelain"):
            print(self.dirty, end="")
        elif text.startswith("git rev-parse HEAD"):
            print("a" * 40)
        elif text.startswith("git symbolic-ref"):
            if self.branch is None:
                return 1
            print(self.branch)
        elif text.startswith("git describe"):
            return 128
        elif text.startswith("git tag --list"):
            print("\n".join(self.tags))
        elif "backend.tools.setup" in text:
            return self.setup_code
        return 0

    def names(self) -> list[str]:
        return [" ".join(c[:3]) for c in self.calls]


@pytest.fixture(autouse=True)
def _data_dir(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    data = tmp_path / "data"
    monkeypatch.setattr(_common, "default_data_dir", lambda: data)
    if hasattr(update, "default_data_dir"):
        monkeypatch.setattr(update, "default_data_dir", lambda: data)
    monkeypatch.setenv("CR3_ROBOT_LOCK_PATH", str(tmp_path / "robot.lock"))
    return data


def run(argv: list[str], git: Git) -> tuple[int, str]:
    out = io.StringIO()
    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(out):
        code = update.main(argv, run=git)
    text = out.getvalue()
    assert "Traceback" not in text
    assert text.isascii()
    return code, text


def test_a_running_server_changes_nothing_and_exits_5(_data_dir: Path) -> None:  # noqa: PT019
    child = hold_instance(_data_dir, need_robot_lock=False, pid=4242, port=8123)
    git = Git()
    try:
        code, text = run([], git)
    finally:
        child.finish()
    assert code == 5
    assert "Stop the dashboard before updating" in text
    assert git.calls == []


def test_a_dirty_checkout_exits_1_listing_the_files(_data_dir: Path) -> None:  # noqa: PT019
    git = Git(dirty=" M backend/x.py\n M config.example.yaml\n")
    code, text = run([], git)
    assert code == 1
    assert "backend/x.py" in text
    assert "config.example.yaml" in text
    assert not any("fetch" in c or "pull" in c or "checkout" in c for c in git.names())


def test_on_a_branch_it_fetches_pulls_and_runs_setup_as_a_new_process(_data_dir: Path) -> None:  # noqa: PT019
    git = Git(setup_code=0)
    code, text = run([], git)
    assert code == 0
    flat = [" ".join(c) for c in git.calls]
    assert any(c.startswith("git fetch --tags origin") for c in flat)
    assert any(c.startswith("git pull --ff-only") for c in flat)
    assert any("backend.tools.setup" in c and "-m" in c for c in flat)
    assert "To come back: update --to " + "a" * 40 in text or "Now at " in text
    order = [
        i for i, c in enumerate(flat) if "fetch" in c or "pull" in c or "backend.tools.setup" in c
    ]
    assert order == sorted(order)
    assert flat[order[-1]].find("backend.tools.setup") >= 0


def test_the_exit_code_of_setup_is_the_result(_data_dir: Path) -> None:  # noqa: PT019
    code, _ = run([], Git(setup_code=1))
    assert code == 1


def test_no_fetch(_data_dir: Path) -> None:  # noqa: PT019
    git = Git()
    run(["--no-fetch"], git)
    assert not any(" ".join(c).startswith("git fetch") for c in git.calls)


def test_to_checks_out_detached(_data_dir: Path) -> None:  # noqa: PT019
    git = Git()
    code, _ = run(["--to", "phase-1"], git)
    assert code == 0
    flat = [" ".join(c) for c in git.calls]
    assert "git checkout --detach phase-1" in flat
    assert not any(c.startswith("git pull") for c in flat)
    assert any("backend.tools.setup" in c for c in flat)


def test_detached_head_without_to_lists_the_tags(_data_dir: Path) -> None:  # noqa: PT019
    git = Git(branch=None, tags=("phase-0", "phase-1", "phase-2"))
    code, text = run([], git)
    assert code == 1
    # tools.md U6 (BOARD.md ruling 168(b): the sentence no longer names `phase-N`)
    assert (
        "This checkout runs a fixed version. Say which one to move to: "
        "update --to COMMIT (the tested version) or a tag." in text
    )
    for tag in ("phase-0", "phase-1", "phase-2"):
        assert tag in text
    flat = [" ".join(c) for c in git.calls]
    assert not any(c.startswith(("git pull", "git checkout")) for c in flat)
    assert not any("backend.tools.setup" in c for c in flat)


def test_a_failed_git_step_is_reported_not_a_crash(_data_dir: Path) -> None:  # noqa: PT019
    class Broken(Git):
        def __call__(self, argv: Sequence[str], cwd: Path | None) -> int:
            if " ".join(argv).startswith("git fetch"):
                return 128
            return super().__call__(argv, cwd)

    code, text = run([], Broken())
    assert code == 1
    assert "Traceback" not in text


def test_invalid_options_exit_2() -> None:
    with pytest.raises(SystemExit) as info:
        update.main(["--nope"], run=Git())
    assert info.value.code == 2
