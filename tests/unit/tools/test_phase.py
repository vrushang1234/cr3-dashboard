"""T2.10 criterion 7: the phase tool (tools.md 6)."""

from __future__ import annotations

import builtins
import contextlib
import io
import json
import sys
from pathlib import Path

import pytest

from backend.session.phase_lock import (
    PhaseRecord,
    load_phase_lock,
    passed_level,
    phase_lock_path,
    write_phase_lock,
)
from backend.tools import phase
from tests.childproc import hold_instance
from tests.coreutil import config_document, make_config, robot_entry, write_config

HOST = "192.168.5.11"


class Tty(io.StringIO):
    def isatty(self) -> bool:
        return True


@pytest.fixture
def env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """A configuration with one robot and an absolute data directory; returns the config path."""
    data = tmp_path / "data"
    document = config_document(robots=[robot_entry("cr3", HOST)], server={"data_dir": str(data)})
    monkeypatch.setenv("CR3_ROBOT_LOCK_PATH", str(tmp_path / "robot.lock"))
    return write_config(tmp_path / "config.yaml", document)


def run(
    argv: list[str], monkeypatch: pytest.MonkeyPatch, typed: str | None = None, tty: bool = True
) -> tuple[int, str]:
    stdin = Tty((typed or "") + "\n") if tty else io.StringIO((typed or "") + "\n")
    monkeypatch.setattr(sys, "stdin", stdin)
    monkeypatch.setattr(builtins, "input", lambda *a, **k: stdin.readline().rstrip("\n"))  # noqa: ARG005
    out = io.StringIO()
    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(out):
        code = phase.main(argv)
    text = out.getvalue()
    assert "Traceback" not in text
    assert text.isascii()
    return code, text


def level(config: Path) -> int | None:
    data = config.parent / "data"
    lock = load_phase_lock(data)
    robot = make_config(
        config.parent / "levelcfg", config_document(robots=[robot_entry("cr3", HOST)])
    ).robots[0]
    return passed_level(lock, robot)


def test_status_with_no_file(env: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    code, text = run(["status", "--config", str(env)], monkeypatch)
    assert code == 0
    assert "cr3" in text
    assert HOST in text
    assert not phase_lock_path(env.parent / "data").exists()  # status never writes


def test_pass_in_order_after_the_exact_confirmation(
    env: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    code, text = run(
        ["pass", "0", "--robot", "cr3", "--note", "ok", "--config", str(env)],
        monkeypatch,
        "cr3 phase 0 passed",
    )
    assert code == 0, text
    assert "Phase 0 is now marked as passed on cr3. Start the dashboard to use it." in text
    assert level(env) == 0
    document = json.loads(phase_lock_path(env.parent / "data").read_text(encoding="utf-8"))
    history = document["robots"][0]["history"]
    assert history[-1]["action"] == "pass"
    assert history[-1]["phase"] == 0
    assert history[-1]["note"] == "ok"
    assert {"utc", "server_version"} <= set(history[-1])
    code, text = run(
        ["pass", "1", "--robot", "cr3", "--config", str(env)], monkeypatch, "cr3 phase 1 passed"
    )
    assert code == 0
    assert level(env) == 1
    backups = list((env.parent / "data" / "backups" / "phase-lock").iterdir())
    assert backups  # the earlier file was kept
    assert 'Type "cr3 phase 1 passed" to confirm' in text


@pytest.mark.parametrize(
    "typed",
    [
        "",
        "cr3 phase 0 passed ",
        "CR3 phase 0 passed",
        "cr3  phase 0 passed",
        "yes",
        "cr3 phase 1 passed",
    ],
)
def test_anything_but_the_exact_confirmation_changes_nothing(
    env: Path, monkeypatch: pytest.MonkeyPatch, typed: str
) -> None:
    code, text = run(["pass", "0", "--robot", "cr3", "--config", str(env)], monkeypatch, typed)
    assert code == 1
    assert "Not confirmed. Nothing was changed." in text
    assert level(env) is None
    assert not phase_lock_path(env.parent / "data").exists()


def test_unknown_robot(env: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    code, text = run(
        ["pass", "0", "--robot", "nope", "--config", str(env)], monkeypatch, "nope phase 0 passed"
    )
    assert code == 1
    assert 'There is no robot "nope" in config.yaml.' in text
    assert not phase_lock_path(env.parent / "data").exists()


@pytest.mark.parametrize(
    ("start", "target"), [(None, 1), (None, 2), (0, 2), (1, 1), (2, 2), (1, 0)]
)
def test_phases_must_go_in_order(
    env: Path, monkeypatch: pytest.MonkeyPatch, start: int | None, target: int
) -> None:
    if start is not None:
        write_phase_lock(env.parent / "data", [PhaseRecord("cr3", HOST, start, ())])
    before = phase_lock_path(env.parent / "data").read_bytes() if start is not None else None
    code, text = run(
        ["pass", str(target), "--robot", "cr3", "--config", str(env)],
        monkeypatch,
        f"cr3 phase {target} passed",
    )
    assert code == 1
    if target <= 4:
        shown = "none" if start is None else str(start)
        assert (
            f"Phase {target} cannot be marked as passed on cr3: the last phase passed there is {shown}."  # noqa: E501
            in text
        )
    if before is not None:
        assert phase_lock_path(env.parent / "data").read_bytes() == before


def test_not_at_a_terminal(env: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    code, text = run(
        ["pass", "0", "--robot", "cr3", "--config", str(env)],
        monkeypatch,
        "cr3 phase 0 passed",
        tty=False,
    )
    assert code == 1
    assert "This command must be typed at the PC." in text
    assert level(env) is None


def test_refused_while_a_server_runs(env: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    child = hold_instance(env.parent / "data", need_robot_lock=False)
    try:
        assert child.status == "held"
        code, text = run(
            ["pass", "0", "--robot", "cr3", "--config", str(env)], monkeypatch, "cr3 phase 0 passed"
        )
    finally:
        child.finish()
    assert code == 5
    assert "Stop the dashboard first." in text
    assert level(env) is None


def test_revoke_only_lowers(env: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    write_phase_lock(env.parent / "data", [PhaseRecord("cr3", HOST, 2, ())])
    code, text = run(
        ["revoke", "--robot", "cr3", "--to", "2", "--config", str(env)],
        monkeypatch,
        "cr3 back to 2",
    )
    assert code == 1
    assert level(env) == 2
    code, text = run(
        ["revoke", "--robot", "cr3", "--to", "3", "--config", str(env)],
        monkeypatch,
        "cr3 back to 3",
    )
    assert code == 1
    assert level(env) == 2
    code, text = run(
        ["revoke", "--robot", "cr3", "--to", "0", "--config", str(env)], monkeypatch, "wrong"
    )
    assert code == 1
    assert level(env) == 2
    assert "Not confirmed" in text


def test_revoke_with_the_confirmation_lowers_and_keeps_a_backup(
    env: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    write_phase_lock(env.parent / "data", [PhaseRecord("cr3", HOST, 2, ())])
    code, text = run(
        ["revoke", "--robot", "cr3", "--to", "0", "--config", str(env)],
        monkeypatch,
        "cr3 back to 0",
    )
    assert code == 0, text
    assert level(env) == 0
    assert list((env.parent / "data" / "backups" / "phase-lock").iterdir())
    history = json.loads(phase_lock_path(env.parent / "data").read_text(encoding="utf-8"))[
        "robots"
    ][0]["history"]
    assert history[-1]["action"] == "revoke"
    code, text = run(
        ["revoke", "--robot", "cr3", "--to", "none", "--config", str(env)],
        monkeypatch,
        "cr3 back to none",
    )
    assert code == 0
    assert level(env) is None


def test_an_unreadable_file_is_explained_and_never_discarded(
    env: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = phase_lock_path(env.parent / "data")
    path.parent.mkdir(parents=True)
    path.write_text("{broken", encoding="utf-8")
    code, text = run(["status", "--config", str(env)], monkeypatch)
    assert code == 1
    assert "kept in data/backups/phase-lock/" in text
    for argv, typed in (
        (["pass", "0", "--robot", "cr3"], "cr3 phase 0 passed"),
        (["revoke", "--robot", "cr3", "--to", "none"], "cr3 back to none"),
    ):
        code, text = run([*argv, "--config", str(env)], monkeypatch, typed)
        assert code == 1
    assert path.read_text(encoding="utf-8") == "{broken"


def test_invalid_options_and_missing_config(
    env: Path, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    for argv in (["pass", "9", "--robot", "cr3"], ["fly"], ["pass", "x", "--robot", "cr3"]):
        with pytest.raises(SystemExit) as info:
            run([*argv, "--config", str(env)], monkeypatch, "x")
        assert info.value.code == 2
    code, _text = run(["status", "--config", str(tmp_path / "absent.yaml")], monkeypatch)
    assert code == 4
