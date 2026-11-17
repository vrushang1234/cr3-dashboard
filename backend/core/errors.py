"""Exceptions raised by the server core."""

from __future__ import annotations

from collections.abc import Sequence
from pathlib import Path


class CoreError(Exception):
    """Base class of every error the core raises on purpose."""


class ConfigError(CoreError):
    """The configuration file is missing, unreadable or invalid.

    ``problems`` holds one ``"{file}: {field}: {problem}"`` line per problem; ``str(e)`` is
    the first one.
    """

    problems: tuple[str, ...]

    def __init__(self, problems: Sequence[str] | str) -> None:
        if isinstance(problems, str):
            problems = (problems,)
        self.problems = tuple(problems)
        super().__init__(self.problems[0] if self.problems else "invalid configuration")


class StorageError(CoreError):
    """A stored file could not be read or written safely."""

    path: Path

    def __init__(self, message: str, path: Path) -> None:
        self.path = Path(path)
        super().__init__(message)


class UnknownRobot(CoreError):
    """A robot id that is not configured."""

    robot_id: str

    def __init__(self, robot_id: str) -> None:
        self.robot_id = robot_id
        super().__init__(f"unknown robot {robot_id!r}")
