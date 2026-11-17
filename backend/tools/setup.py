"""Install or repair everything after a ``git clone`` or a pull: ``python -m backend.tools.setup``.

Specified in ``docs/architecture/tools.md`` section 2. It runs before the environment exists, so
it and everything it imports use the standard library only.
"""

import argparse
import re
import shutil
import sys
from collections.abc import Sequence
from pathlib import Path
from typing import Final

from backend.tools._common import (
    EXIT_FAILED,
    EXIT_OK,
    EXIT_RUNNING,
    REPOSITORY_ROOT,
    Runner,
    check_python,
    default_data_dir,
    default_runner,
    guard,
    in_repository_venv,
    run_capture,
    running_message,
    say,
    server_running,
    venv_python,
)
from backend.tools.ui_build import UiBuildError, build_and_swap

__all__ = ["main"]

# The folders of core.md 9 that exist before the server has run.
DATA_FOLDERS: Final = ("state", "backups", "recordings", "logs", "diagnostics", "selftest", "ui")

_VALIDATE_CONFIG: Final = (
    "import sys\n"
    "from pathlib import Path\n"
    "from backend.core.config import load_config\n"
    "from backend.core.errors import ConfigError\n"
    "try:\n"
    "    load_config(Path(sys.argv[1]))\n"
    "except ConfigError as exc:\n"
    "    print('\\n'.join(exc.problems))\n"
    "    sys.exit(1)\n"
)
_PYTHON_IS_314: Final = "import sys; sys.exit(0 if sys.version_info[:2] == (3, 14) else 9)"


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="python -m backend.tools.setup",
        description="Install or repair the dashboard after a git clone or a pull.",
    )
    parser.add_argument("--dev", action="store_true", help="also install the development tools")
    parser.add_argument("--skip-ui", action="store_true", help="do not build the user interface")
    parser.add_argument(
        "--recreate-venv", action="store_true", help="delete and recreate the environment"
    )
    return parser


class _Steps:
    """Prints one line per step and counts the failures."""

    def __init__(self) -> None:
        self.failed = 0

    def passed(self, step: str, title: str, message: str) -> None:
        say(f"[PASS] {step} {title}: {message}")

    def info(self, step: str, title: str, message: str) -> None:
        say(f"[INFO] {step} {title}: {message}")

    def warn(self, step: str, title: str, message: str) -> None:
        say(f"[WARN] {step} {title}: {message}")

    def skip(self, step: str, title: str, message: str) -> None:
        say(f"[SKIP] {step} {title}: {message}")

    def fail(self, step: str, title: str, message: str) -> None:
        self.failed += 1
        say(f"[FAIL] {step} {title}: {message}")


def _node_major(root: Path) -> str | None:
    try:
        text = (root / "frontend" / ".nvmrc").read_text(encoding="utf-8")
    except OSError:
        return None
    found = re.search(r"\d+", text)
    return found.group(0) if found else None


def _finish(steps: _Steps) -> int:
    if steps.failed:
        say(f"Setup did not finish: {steps.failed} step(s) failed.")
        return EXIT_FAILED
    say("Setup finished.")
    return EXIT_OK


def _setup(argv: Sequence[str] | None, run: Runner) -> int:
    wrong = check_python()
    if wrong is not None:
        return wrong
    options = _parser().parse_args(list(sys.argv[1:] if argv is None else argv))
    root = REPOSITORY_ROOT
    data_dir = default_data_dir()
    steps = _Steps()

    # S1 Python
    version = ".".join(str(part) for part in tuple(sys.version_info[:3]))
    if in_repository_venv():
        steps.fail(
            "S1",
            "Python",
            "Run scripts\\setup.bat (or scripts/setup.sh), which uses the system's Python.",
        )
        return _finish(steps)
    steps.passed("S1", "Python", f"{version}.")

    # S2 server not running
    info = server_running(data_dir)
    if info is not None:
        say(f"[FAIL] S2 Server: {running_message(info)} Stop the dashboard before setting up.")
        return EXIT_RUNNING
    steps.passed("S2", "Server", "no dashboard server is running.")

    # S3 git
    code, text = run_capture(run, ["git", "--version"])
    if code == 0:
        steps.passed("S3", "Git", f"{text.strip() or 'found'}.")
    else:
        steps.warn("S3", "Git", "git was not found. Only the update script needs it.")

    # S4 Node.js
    if options.skip_ui:
        steps.skip("S4", "Node.js", "skipped with --skip-ui.")
    else:
        major = _node_major(root)
        install = (
            f"Install Node.js {major} from nodejs.org for your own account, then run this again."
        )
        if major is None:
            steps.fail("S4", "Node.js", "frontend/.nvmrc cannot be read.")
            return _finish(steps)
        code, text = run_capture(run, ["node", "--version"])
        found = re.search(r"\d+", text)
        if code != 0:
            steps.fail("S4", "Node.js", f"node was not found. {install}")
            return _finish(steps)
        if found is not None and found.group(0) != major:
            steps.fail("S4", "Node.js", f"{text.strip()} is installed, not {major}. {install}")
            return _finish(steps)
        npm_code, npm_text = run_capture(run, ["npm", "--version"])
        if npm_code != 0:
            steps.fail("S4", "Node.js", f"npm did not run. {install}")
            return _finish(steps)
        steps.passed(
            "S4", "Node.js", f"{text.strip() or major}, npm {npm_text.strip() or 'found'}."
        )

    # S5 environment
    python = venv_python(root)
    venv_folder = root / ".venv"
    if options.recreate_venv and venv_folder.exists():
        shutil.rmtree(venv_folder, ignore_errors=True)
        if venv_folder.exists():
            steps.fail(
                "S5", "Environment", "The old .venv could not be deleted. Close programs using it."
            )
            return _finish(steps)
    if not python.exists():
        code = run([sys.executable, "-m", "venv", ".venv"], root)
        if code != 0:
            steps.fail("S5", "Environment", f"python -m venv failed (exit code {code}).")
            return _finish(steps)
        steps.passed("S5", "Environment", "created .venv.")
    elif run([str(python), "-c", _PYTHON_IS_314], root) != 0:
        steps.fail(
            "S5",
            "Environment",
            ".venv does not use Python 3.14. Run this again with --recreate-venv.",
        )
        return _finish(steps)
    else:
        steps.passed("S5", "Environment", ".venv uses Python 3.14.")

    # S6 packages
    lock = "requirements-dev.lock" if options.dev else "requirements.lock"
    code = run([str(python), "-m", "pip", "install", "--require-hashes", "-r", lock], root)
    if code != 0:
        steps.fail("S6", "Packages", f"pip install failed (exit code {code}). Check the network.")
        return _finish(steps)
    code = run([str(python), "-m", "pip", "check"], root)
    if code != 0:
        steps.fail("S6", "Packages", "pip check found broken requirements.")
        return _finish(steps)
    steps.passed("S6", "Packages", f"installed from {lock}.")

    # S7 user interface
    if options.skip_ui:
        steps.skip("S7", "User interface", "skipped with --skip-ui.")
    else:
        try:
            build = build_and_swap(root, data_dir, run)
        except UiBuildError as exc:
            steps.fail(
                "S7",
                "User interface",
                f"{exc.problem} The previous build, if any, is still in place.",
            )
            return _finish(steps)
        steps.passed("S7", "User interface", f"build {build.build_id} is current.")

    # S8 configuration (a failure here is reported at the end, after S9)
    config_path = root / "config.yaml"
    example_path = root / "config.example.yaml"
    config_ok = True
    if not config_path.exists():
        try:
            shutil.copyfile(example_path, config_path)
        except OSError as exc:
            steps.fail(
                "S8",
                "Configuration",
                f"config.example.yaml cannot be copied: {exc.strerror or exc}.",
            )
            config_ok = False
        else:
            steps.info(
                "S8", "Configuration", "config.yaml did not exist; copied from config.example.yaml."
            )
    if config_ok:
        code = run([str(python), "-c", _VALIDATE_CONFIG, str(config_path)], root)
        if code == 0:
            steps.passed("S8", "Configuration", "config.yaml is valid.")
        else:
            steps.fail(
                "S8", "Configuration", "config.yaml is not valid. Fix the fields listed above."
            )

    # S9 data directories
    try:
        data_dir.mkdir(parents=True, exist_ok=True)
        for name in DATA_FOLDERS:
            (data_dir / name).mkdir(exist_ok=True)
    except OSError as exc:
        steps.fail("S9", "Data folders", f"{data_dir} cannot be prepared: {exc.strerror or exc}.")
    else:
        steps.passed("S9", "Data folders", f"{data_dir} is ready.")

    # S10 doctor
    code = run([str(python), "-m", "backend.tools.doctor", "--no-robot"], root)
    if code == 0:
        steps.passed("S10", "Doctor", "no check failed.")
    else:
        steps.fail("S10", "Doctor", "the doctor reported failures. Read its report above.")
    return _finish(steps)


def main(argv: Sequence[str] | None = None, *, run: Runner | None = None) -> int:
    """Run the setup and return its exit code (``tools.md`` 1 and 2)."""
    runner = run if run is not None else default_runner
    return guard("setup", lambda: _setup(argv, runner))


if __name__ == "__main__":
    raise SystemExit(main())
