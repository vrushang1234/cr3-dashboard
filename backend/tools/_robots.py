"""What the tools that name a robot share: the configuration, the robot, the phase-lock file.

Imports `backend.core` and `backend.session`, so it is only for tools that run on the
environment's Python (`tools.md` 1); `setup` and `update` must not import it.
"""

from __future__ import annotations

from pathlib import Path

from backend.core.config import Config, RobotConfig, load_config, resolve_data_dir
from backend.core.errors import ConfigError
from backend.session.phase_lock import PhaseLock, phase_lock_path
from backend.tools._common import EXIT_CONFIG, REPOSITORY_ROOT, say


def load_tool_config(config_path: Path | None) -> tuple[Config, Path] | int:
    """The configuration and its data directory, or the exit code after the problems were said."""
    path = config_path if config_path is not None else REPOSITORY_ROOT / "config.yaml"
    try:
        config = load_config(path)
    except ConfigError as exc:
        for problem in exc.problems:
            say(problem)
        say("Fix config.yaml (or run scripts\\setup.bat), then try again.")
        return EXIT_CONFIG
    return config, resolve_data_dir(config, REPOSITORY_ROOT)


def find_robot(config: Config, robot_id: str) -> RobotConfig | None:
    for robot in config.robots:
        if robot.id == robot_id:
            return robot
    return None


def unreadable_phase_lock_lines(lock: PhaseLock, data_dir: Path) -> list[str]:
    return [
        f"The phase-lock file cannot be used: {lock.problem}",
        (
            f"Move {phase_lock_path(data_dir)} away (it is kept in data/backups/phase-lock/) "
            "and mark the phases again."
        ),
    ]
