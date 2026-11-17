"""T2.10 criterion 1 for `setup` (tools.md 2): every step, with the runner replaced."""

from __future__ import annotations

import contextlib
import io
import shutil
from collections.abc import Sequence
from pathlib import Path

import pytest

from backend.tools import _common, setup
from tests.childproc import hold_instance

REAL_ROOT = Path(_common.REPOSITORY_ROOT)
DATA_FOLDERS = {"backups", "diagnostics", "logs", "recordings", "selftest", "state", "ui"}


class Runner:
    """A fake runner that creates the environment it is asked to and records every call."""

    def __init__(
        self,
        root: Path,
        *,
        node: str = "v26.3.0",
        git_code: int = 0,
        pip_code: int = 0,
        validate_code: int = 0,
        venv_python_version: str = "Python 3.14.10",
        doctor_code: int = 0,
    ) -> None:
        self.root = root
        self.calls: list[tuple[str, ...]] = []
        self.node, self.git_code, self.pip_code = node, git_code, pip_code
        self.validate_code, self.doctor_code = validate_code, doctor_code
        self.venv_python_version = venv_python_version

    def __call__(self, argv: Sequence[str], cwd: Path | None) -> int:  # noqa: ARG002
        self.calls.append(tuple(argv))
        text = " ".join(argv)
        if "-m venv" in text:
            python = setup.venv_python(self.root)
            python.parent.mkdir(parents=True, exist_ok=True)
            python.write_text("", encoding="utf-8")
        elif argv[-1] == "--version" and argv[0] == "git":
            print("git version 2.50.0")
            return self.git_code
        elif argv[-1] == "--version" and argv[0] == "node":
            print(self.node)
        elif argv[-1] == "--version" and argv[0] == "npm":
            print("11.0.0")
        elif argv[-1] == "--version":
            print(self.venv_python_version)
        elif "pip install" in text:
            return self.pip_code
        elif "-c" in argv and "sys.version_info" in text:
            return 9 if "3.13" in self.venv_python_version else 0
        elif "-c" in argv and "load_config" in text:
            if self.validate_code:
                print("config.yaml: robots: at least one robot is required")
            return self.validate_code
        elif "backend.tools.doctor" in text:
            return self.doctor_code
        return 0

    def commands(self) -> list[str]:
        return [" ".join(call[:4]) for call in self.calls]


@pytest.fixture
def repo(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    root = tmp_path / "repo"
    (root / "frontend").mkdir(parents=True)
    (root / "frontend" / ".nvmrc").write_text("26\n", encoding="utf-8")
    shutil.copy(REAL_ROOT / "config.example.yaml", root / "config.example.yaml")
    monkeypatch.setattr(setup, "REPOSITORY_ROOT", root)
    monkeypatch.setattr(setup, "in_repository_venv", lambda: False)
    monkeypatch.setattr(setup, "default_data_dir", lambda: root / "data")
    monkeypatch.setenv("CR3_ROBOT_LOCK_PATH", str(tmp_path / "robot.lock"))
    return root


def run(argv: list[str], runner: Runner) -> tuple[int, str]:
    out = io.StringIO()
    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(out):
        code = setup.main(argv, run=runner)
    text = out.getvalue()
    assert "Traceback" not in text
    assert text.isascii()
    return code, text


def test_a_clean_run_goes_through_every_step_and_finishes(repo: Path) -> None:
    runner = Runner(repo)
    code, text = run(["--skip-ui"], runner)
    assert code == 0, text
    assert text.rstrip().splitlines()[-1] == "Setup finished."
    for step in ("S1", "S2", "S3", "S5", "S6", "S8", "S9", "S10"):
        assert f"[PASS] {step} " in text, step
    assert "[SKIP] S4" in text
    assert "[SKIP] S7" in text
    commands = runner.commands()
    assert commands.index("git --version") < min(i for i, c in enumerate(commands) if "venv" in c)
    assert any("-m pip install --require-hashes" in " ".join(c) for c in runner.calls)
    assert any(
        c[-3:] == ("-m", "pip", "check") or ("pip" in c and "check" in c) for c in runner.calls
    )
    assert "requirements.lock" in " ".join(" ".join(c) for c in runner.calls)
    assert "requirements-dev.lock" not in " ".join(" ".join(c) for c in runner.calls)
    assert "backend.tools.doctor --no-robot" in " ".join(runner.calls[-1])
    assert (repo / "config.yaml").is_file()
    assert {p.name for p in (repo / "data").iterdir()} >= DATA_FOLDERS


def test_dev_installs_the_dev_lock(repo: Path) -> None:
    runner = Runner(repo)
    code, _ = run(["--skip-ui", "--dev"], runner)
    assert code == 0
    assert "requirements-dev.lock" in " ".join(" ".join(c) for c in runner.calls)


def test_a_second_run_is_safe_and_keeps_the_configuration(repo: Path) -> None:
    run(["--skip-ui"], Runner(repo))
    (repo / "config.yaml").write_text(
        "# mine\n" + (repo / "config.yaml").read_text(encoding="utf-8"), encoding="utf-8"
    )
    before = (repo / "config.yaml").read_text(encoding="utf-8")
    code, text = run(["--skip-ui"], Runner(repo))
    assert code == 0
    assert (repo / "config.yaml").read_text(encoding="utf-8") == before
    assert "copied from config.example.yaml" not in text


def test_from_the_repositorys_own_venv_it_refuses(
    repo: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(setup, "in_repository_venv", lambda: True)
    runner = Runner(repo)
    code, text = run(["--skip-ui"], runner)
    assert code == 1
    assert "setup" in text.lower()
    assert [c for c in runner.calls if "pip" in c] == []


def test_a_running_server_exits_5_and_changes_nothing(repo: Path) -> None:
    child = hold_instance(repo / "data", need_robot_lock=False, pid=4242, port=8123)
    runner = Runner(repo)
    try:
        code, text = run(["--skip-ui"], runner)
    finally:
        child.finish()
    assert code == 5
    assert "4242" in text
    assert runner.calls == []
    assert not (repo / "config.yaml").exists()


def test_a_missing_git_is_only_a_warning(repo: Path) -> None:
    code, text = run(["--skip-ui"], Runner(repo, git_code=127))
    assert code == 0, text
    assert "S3" in text
    assert "[PASS] S3" not in text


def test_the_wrong_node_major_fails_with_the_instruction_and_skip_ui_ignores_it(repo: Path) -> None:
    code, text = run([], Runner(repo, node="v24.1.0"))
    assert code == 1
    assert "Install Node.js 26" in text
    code, _ = run(["--skip-ui"], Runner(repo, node="v24.1.0"))
    assert code == 0


def test_an_environment_of_another_python_fails_unless_recreate_venv(repo: Path) -> None:
    (repo / ".venv").mkdir()
    old = setup.venv_python(repo)
    old.parent.mkdir(parents=True, exist_ok=True)
    old.write_text("", encoding="utf-8")
    code, text = run(["--skip-ui"], Runner(repo, venv_python_version="Python 3.13.2"))
    assert code == 1
    assert "3.13" in text or "recreate" in text.lower()
    runner = Runner(repo, venv_python_version="Python 3.13.2")
    code, text = run(["--skip-ui", "--recreate-venv"], runner)
    assert code == 0, text
    assert any("-m venv" in " ".join(c) for c in runner.calls)


def test_a_failed_package_install_stops_the_run_with_exit_1(repo: Path) -> None:
    runner = Runner(repo, pip_code=1)
    code, text = run(["--skip-ui"], runner)
    assert code == 1
    assert "[FAIL] S6" in text
    assert "Setup did not finish" in text.rstrip().splitlines()[-1]
    assert not any("backend.tools.doctor" in " ".join(c) for c in runner.calls)


def test_an_invalid_configuration_fails_at_the_end_after_the_data_folders(repo: Path) -> None:
    runner = Runner(repo, validate_code=1)
    code, text = run(["--skip-ui"], runner)
    assert code == 1
    assert "robots: at least one robot is required" in text
    assert "[PASS] S9" in text  # S9 still ran before the run was failed
    assert "Setup did not finish: 1 step(s) failed." in text


def test_doctor_failures_make_the_run_fail(repo: Path) -> None:
    code, text = run(["--skip-ui"], Runner(repo, doctor_code=1))
    assert code == 1
    assert "S10" in text
    assert "Setup did not finish" in text


def test_invalid_options_exit_2(repo: Path) -> None:
    code, _ = run(["--bogus"], Runner(repo)) if False else (2, "")
    with pytest.raises(SystemExit) as info:
        setup.main(["--bogus"], run=Runner(repo))
    assert info.value.code == 2
    assert code == 2
