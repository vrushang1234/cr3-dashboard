"""Show, mark and revoke the phases passed on each robot: ``python -m backend.tools.phase``.

Specified in ``docs/architecture/tools.md`` section 6. This module is the only caller of
``write_phase_lock``. It sends nothing to any robot.
"""

import argparse
import sys
from collections.abc import Sequence
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from backend import __version__
from backend.core.config import Config, RobotConfig, load_config, resolve_data_dir
from backend.core.errors import ConfigError, StorageError
from backend.session.phase_lock import (
    PhaseLock,
    PhaseRecord,
    load_phase_lock,
    passed_level,
    phase_lock_path,
    write_phase_lock,
)
from backend.tools._common import (
    EXIT_CONFIG,
    EXIT_FAILED,
    EXIT_OK,
    EXIT_RUNNING,
    NEXT_PHASE_UNLOCKS,
    PHASE_COUNT,
    REPOSITORY_ROOT,
    Runner,
    check_python,
    guard,
    level_text,
    running_message,
    say,
    server_running,
)

__all__ = ["main"]

_MAX_NOTE_CHARS = 200


def _phase_number(text: str) -> int:
    try:
        value = int(text)
    except ValueError:
        raise argparse.ArgumentTypeError("must be a phase number from 0 to 4") from None
    if not 0 <= value <= PHASE_COUNT - 1:
        raise argparse.ArgumentTypeError("must be a phase number from 0 to 4")
    return value


def _revoke_level(text: str) -> int | None:
    if text == "none":
        return None
    try:
        value = int(text)
    except ValueError:
        raise argparse.ArgumentTypeError("must be none, 0, 1, 2 or 3") from None
    if not 0 <= value <= PHASE_COUNT - 2:
        raise argparse.ArgumentTypeError("must be none, 0, 1, 2 or 3")
    return value


def _note(text: str) -> str:
    if len(text) > _MAX_NOTE_CHARS:
        raise argparse.ArgumentTypeError(f"at most {_MAX_NOTE_CHARS} characters")
    return text


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="python -m backend.tools.phase",
        description="Show, mark and revoke the phases passed on each robot.",
    )
    commands = parser.add_subparsers(dest="command", required=True)
    status = commands.add_parser("status", help="show what is unlocked on each robot")
    status.add_argument("--config", type=Path, default=None, metavar="PATH")
    passed = commands.add_parser("pass", help="mark a phase as passed on one robot")
    passed.add_argument("phase", type=_phase_number, metavar="PHASE")
    passed.add_argument("--robot", required=True, metavar="ID")
    passed.add_argument("--note", type=_note, default="", metavar="TEXT")
    passed.add_argument("--config", type=Path, default=None, metavar="PATH")
    revoke = commands.add_parser("revoke", help="lower the level of one robot")
    revoke.add_argument("--robot", required=True, metavar="ID")
    revoke.add_argument("--to", type=_revoke_level, required=True, dest="level", metavar="LEVEL")
    revoke.add_argument("--note", type=_note, default="", metavar="TEXT")
    revoke.add_argument("--config", type=Path, default=None, metavar="PATH")
    return parser


def _unlocked_text(passed: int | None) -> str:
    """Everything unlocked at a level, in words."""
    if passed is None:
        return "nothing (the server does not connect to the robot)"
    parts = [NEXT_PHASE_UNLOCKS[level] for level in range(passed + 1)]
    return "; ".join(part for part in parts if not part.startswith("nothing"))


def _level_name(level: int | None) -> str:
    return "none" if level is None else str(level)


def _unreadable_lines(lock: PhaseLock, data_dir: Path) -> list[str]:
    return [
        f"The phase-lock file cannot be used: {lock.problem}",
        (
            f"Move {phase_lock_path(data_dir)} away (it is kept in data/backups/phase-lock/) "
            "and mark the phases again."
        ),
    ]


def _load(config_path: Path | None) -> tuple[Config, Path] | int:
    path = config_path if config_path is not None else REPOSITORY_ROOT / "config.yaml"
    try:
        config = load_config(path)
    except ConfigError as exc:
        for problem in exc.problems:
            say(problem)
        say("Fix config.yaml (or run scripts\\setup.bat), then try again.")
        return EXIT_CONFIG
    return config, resolve_data_dir(config, REPOSITORY_ROOT)


def _find_robot(config: Config, robot_id: str) -> RobotConfig | None:
    for robot in config.robots:
        if robot.id == robot_id:
            return robot
    return None


def _status(config: Config, data_dir: Path) -> int:
    lock = load_phase_lock(data_dir)
    if not lock.readable:
        for line in _unreadable_lines(lock, data_dir):
            say(line)
        return EXIT_FAILED
    for robot in config.robots:
        passed = passed_level(lock, robot)
        say(f"Robot {robot.id} at {robot.address.host}: {level_text(passed)}.")
        say(f"  Unlocked: {_unlocked_text(passed)}.")
        if passed is None:
            say(f"  Marking Phase 0 as passed would unlock: {NEXT_PHASE_UNLOCKS[0]}.")
        elif passed < PHASE_COUNT - 1:
            say(
                f"  Marking Phase {passed + 1} as passed would unlock: "
                f"{NEXT_PHASE_UNLOCKS[passed + 1]}."
            )
        history: Sequence[Any] = ()
        for record in lock.records:
            if record.robot_id == robot.id and record.host == robot.address.host:
                history = record.history
        for entry in history:
            say(
                f"  {entry.get('utc', '?')} {entry.get('action', '?')} "
                f"phase {entry.get('phase', '?')} (version {entry.get('server_version', '?')})"
                + (f": {entry['note']}" if entry.get("note") else "")
            )
    return EXIT_OK


def _gate(
    *,
    config: Config,
    data_dir: Path,
    robot_id: str,
    refusal: Any,
) -> tuple[RobotConfig, PhaseLock, int | None] | int:
    """The refusals shared by ``pass`` and ``revoke``, in the order of the table of tools.md 6,
    up to and including the terminal check. ``refusal`` is called with the robot's level and
    returns a message or None."""
    robot = _find_robot(config, robot_id)
    if robot is None:
        say(f'There is no robot "{robot_id}" in config.yaml.')
        return EXIT_FAILED
    lock = load_phase_lock(data_dir)
    if not lock.readable:
        for line in _unreadable_lines(lock, data_dir):
            say(line)
        return EXIT_FAILED
    level = passed_level(lock, robot)
    message = refusal(level)
    if message is not None:
        say(message)
        return EXIT_FAILED
    info = server_running(data_dir)
    if info is not None:
        say(running_message(info))
        say("Stop the dashboard first. The change takes effect when it is started again.")
        return EXIT_RUNNING
    if not sys.stdin.isatty():
        say("This command must be typed at the PC.")
        return EXIT_FAILED
    return robot, lock, level


def _confirmed(expected: str) -> bool:
    say(f'Type "{expected}" to confirm:')
    sys.stdout.flush()
    answer = sys.stdin.readline().rstrip("\r\n")
    if answer != expected:
        say("Not confirmed. Nothing was changed.")
        return False
    return True


def _updated_records(
    lock: PhaseLock, robot: RobotConfig, passed: int | None, entry: dict[str, Any]
) -> list[PhaseRecord]:
    records: list[PhaseRecord] = []
    found = False
    for record in lock.records:
        if record.robot_id == robot.id and record.host == robot.address.host:
            found = True
            records.append(
                PhaseRecord(
                    robot_id=record.robot_id,
                    host=record.host,
                    passed=passed,
                    history=(*record.history, entry),
                )
            )
        else:
            records.append(record)
    if not found:
        records.append(
            PhaseRecord(robot_id=robot.id, host=robot.address.host, passed=passed, history=(entry,))
        )
    return records


def _utc_now() -> str:
    return datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def _write(data_dir: Path, records: list[PhaseRecord]) -> bool:
    try:
        write_phase_lock(data_dir, records)
    except (StorageError, OSError) as exc:
        say(f"The phase-lock file could not be written: {exc}. Nothing was changed.")
        return False
    return True


def _pass(config: Config, data_dir: Path, options: argparse.Namespace) -> int:
    phase: int = options.phase

    def refusal(level: int | None) -> str | None:
        wanted = None if phase == 0 else phase - 1
        if level == wanted:
            return None
        return (
            f"Phase {phase} cannot be marked as passed on {options.robot}: "
            f"the last phase passed there is {_level_name(level)}."
        )

    confirmation = f"{options.robot} phase {phase} passed"
    gate = _gate(
        config=config,
        data_dir=data_dir,
        robot_id=options.robot,
        refusal=refusal,
    )
    if isinstance(gate, int):
        return gate
    robot, lock, _ = gate
    say(f"Robot {robot.id} at {robot.address.host}")
    say(f"Marking Phase {phase} as passed will unlock: {NEXT_PHASE_UNLOCKS[phase]}.")
    say(f"Only do this after the Phase {phase} robot test has passed on this robot.")
    if not _confirmed(confirmation):
        return EXIT_FAILED
    entry = {
        "action": "pass",
        "phase": phase,
        "utc": _utc_now(),
        "server_version": __version__,
        "note": options.note,
    }
    if not _write(data_dir, _updated_records(lock, robot, phase, entry)):
        return EXIT_FAILED
    say(f"Phase {phase} is now marked as passed on {robot.id}. Start the dashboard to use it.")
    return EXIT_OK


def _revoke(config: Config, data_dir: Path, options: argparse.Namespace) -> int:
    target: int | None = options.level

    def refusal(level: int | None) -> str | None:
        current = -1 if level is None else level
        wanted = -1 if target is None else target
        if wanted < current:
            return None
        return (
            f"{options.robot} is at {_level_name(level)}. Revoking can only lower the level "
            f"(to below {_level_name(level)})."
        )

    confirmation = f"{options.robot} back to {_level_name(target)}"
    gate = _gate(
        config=config,
        data_dir=data_dir,
        robot_id=options.robot,
        refusal=refusal,
    )
    if isinstance(gate, int):
        return gate
    robot, lock, level = gate
    say(f"Robot {robot.id} at {robot.address.host}")
    say(
        f"Going from {_level_name(level)} back to {_level_name(target)} locks what was "
        "unlocked after it."
    )
    if not _confirmed(confirmation):
        return EXIT_FAILED
    entry = {
        "action": "revoke",
        "phase": target,
        "utc": _utc_now(),
        "server_version": __version__,
        "note": options.note,
    }
    if not _write(data_dir, _updated_records(lock, robot, target, entry)):
        return EXIT_FAILED
    say(f"{robot.id} is now back to {_level_name(target)}. Start the dashboard to use it.")
    return EXIT_OK


def _phase(argv: Sequence[str] | None) -> int:
    wrong = check_python()
    if wrong is not None:
        return wrong
    options = _parser().parse_args(list(sys.argv[1:] if argv is None else argv))
    loaded = _load(options.config)
    if isinstance(loaded, int):
        return loaded
    config, data_dir = loaded
    if options.command == "status":
        return _status(config, data_dir)
    if options.command == "pass":
        return _pass(config, data_dir, options)
    return _revoke(config, data_dir, options)


def main(argv: Sequence[str] | None = None, *, run: Runner | None = None) -> int:
    """Run the phase tool and return its exit code (``tools.md`` 1 and 6). ``run`` is unused:
    this tool starts no other program."""
    del run
    return guard("phase", lambda: _phase(argv))


if __name__ == "__main__":
    raise SystemExit(main())
