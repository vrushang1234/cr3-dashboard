"""T2.10 criterion 5: `start` (tools.md 4.1) with the child replaced by a fake runner."""

from __future__ import annotations

import contextlib
import hashlib
import io
import socket
from collections.abc import Sequence
from pathlib import Path

import pytest

from backend.tools import _common, start
from tests.childproc import hold_instance
from tests.coreutil import config_document, write_config
from tests.unit.tools.test_ui_build import write_build

REAL_ROOT = Path(_common.REPOSITORY_ROOT)


class Child:
    """A fake server process: returns the next scripted exit code and records every launch."""

    def __init__(self, *codes: int) -> None:
        self.codes = list(codes)
        self.calls: list[tuple[str, ...]] = []

    def __call__(self, argv: Sequence[str], cwd: Path | None) -> int:  # noqa: ARG002
        self.calls.append(tuple(argv))
        return self.codes.pop(0) if self.codes else 0


@pytest.fixture
def env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> dict[str, Path]:
    data = tmp_path / "data"
    data.mkdir()
    config = write_config(tmp_path / "cfg" / "config.yaml", config_document())
    ui = tmp_path / "ui"
    sha = hashlib.sha256((REAL_ROOT / "backend" / "api" / "openapi.json").read_bytes()).hexdigest()
    write_build(ui, sha=sha)
    monkeypatch.setattr(start, "RESTART_DELAY_S", 0.0)
    monkeypatch.setattr(start, "in_repository_venv", lambda: True)
    monkeypatch.setenv("CR3_ROBOT_LOCK_PATH", str(tmp_path / "robot.lock"))
    monkeypatch.setattr(start, "health_ok", lambda *_args: False)
    return {"data": data, "config": config, "ui": ui}


def run(env: dict[str, Path], child: Child, *extra: str, ui: bool = True) -> tuple[int, str]:
    argv = ["--sim", "--no-browser", "--config", str(env["config"]), "--data-dir", str(env["data"])]
    if ui:
        argv += ["--ui-dir", str(env["ui"])]
    out = io.StringIO()
    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(out):
        code = start.main([*argv, *extra], run=child)
    text = out.getvalue()
    assert "Traceback" not in text
    assert text.isascii()
    return code, text


def test_the_child_gets_the_same_options_and_its_exit_code_is_returned(
    env: dict[str, Path],
) -> None:
    child = Child(0)
    code, _ = run(env, child)
    assert code == 0
    (argv,) = child.calls
    assert argv[1:3] == ("-m", "backend.api")
    assert "--sim" in argv
    assert str(env["data"]) in argv
    assert str(env["ui"]) in argv


@pytest.mark.parametrize("code", [0, 130, 2, 3, 4, 5, 6])
def test_these_exit_codes_end_start_without_a_restart(env: dict[str, Path], code: int) -> None:
    child = Child(code, 0)
    assert run(env, child)[0] == code
    assert len(child.calls) == 1


def test_a_crash_is_restarted_and_a_clean_exit_after_it_ends_start(env: dict[str, Path]) -> None:
    child = Child(1, -9, 0)
    code, text = run(env, child)
    assert code == 0
    assert len(child.calls) == 3
    assert "Restarting (1 of 5)" in text
    assert "Restarting (2 of 5)" in text


def test_after_five_restarts_it_gives_up_with_70(env: dict[str, Path]) -> None:
    child = Child(*([1] * 10))
    code, text = run(env, child)
    assert code == 70
    assert len(child.calls) == 6  # the first launch and five restarts
    assert "Restarting (5 of 5)" in text


def test_no_restart_exits_70_after_the_first_crash(env: dict[str, Path]) -> None:
    child = Child(1, 0)
    assert run(env, child, "--no-restart")[0] == 70
    assert len(child.calls) == 1


def test_an_invalid_configuration_exits_4_without_starting_a_child(env: dict[str, Path]) -> None:
    env["config"].write_text("config_version: 1\nrobots: []\n", encoding="utf-8")
    child = Child(0)
    code, text = run(env, child)
    assert code == 4
    assert child.calls == []
    assert "robots" in text


def test_a_running_server_exits_5(env: dict[str, Path]) -> None:
    holder = hold_instance(env["data"], need_robot_lock=False, pid=4242, port=8123)
    child = Child(0)
    try:
        code, text = run(env, child)
    finally:
        holder.finish()
    assert code == 5
    assert "4242" in text
    assert child.calls == []


def test_a_busy_port_exits_6(env: dict[str, Path]) -> None:
    blocker = socket.socket()
    blocker.bind(("127.0.0.1", 0))
    blocker.listen(1)
    child = Child(0)
    try:
        code, text = run(env, child, "--port", str(blocker.getsockname()[1]))
    finally:
        blocker.close()
    assert code == 6
    assert "in use" in text
    assert child.calls == []


def test_a_missing_ui_build_exits_7(env: dict[str, Path]) -> None:
    child = Child(0)
    code, text = run(env, child, ui=False)
    assert code == 7
    assert "update" in text.lower() or "setup" in text.lower()
    assert child.calls == []


def test_a_ui_build_of_another_schema_exits_7(env: dict[str, Path]) -> None:
    write_build(env["ui"], sha="0" * 64)
    child = Child(0)
    assert run(env, child)[0] == 7
    assert child.calls == []


def test_the_browser_opens_only_on_the_first_launch_and_never_with_no_browser(
    env: dict[str, Path], monkeypatch: pytest.MonkeyPatch
) -> None:
    opened: list[str] = []
    monkeypatch.setattr(start.webbrowser, "open", lambda url, *_args, **_kw: opened.append(url))
    monkeypatch.setattr(start, "health_ok", lambda *_args: True)
    monkeypatch.setattr(start, "HEALTH_POLL_PERIOD_S", 0.01)

    class Slow(Child):
        def __call__(self, argv: Sequence[str], cwd: Path | None) -> int:
            import time  # noqa: PLC0415

            time.sleep(0.3)
            return super().__call__(argv, cwd)

    argv = ["--sim", "--config", str(env["config"]), "--data-dir", str(env["data"])]
    argv += ["--ui-dir", str(env["ui"])]
    with contextlib.redirect_stdout(io.StringIO()):
        start.main(argv, run=Slow(1, 1, 0))
    assert len(opened) == 1  # three launches, one browser window
    opened.clear()
    with contextlib.redirect_stdout(io.StringIO()):
        start.main([*argv, "--no-browser"], run=Slow(0))
    assert opened == []
