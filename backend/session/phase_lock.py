"""The phase lock file and what each level unlocks (``session.md`` 8)."""

from __future__ import annotations

import json
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Final

from backend.core.capabilities import ALL_CAPABILITIES, CAPABILITY_PHASE, Capability
from backend.core.config import RobotConfig
from backend.core.storage import write_versioned

PHASE_LOCK_VERSION: Final = 1
PHASE_LOCK_KIND: Final = "phase-lock"


def phase_lock_path(data_dir: Path) -> Path:
    """``<data dir>/state/phase-lock.json``."""
    return Path(data_dir) / "state" / "phase-lock.json"


@dataclass(frozen=True, slots=True)
class PhaseRecord:
    """The highest phase passed on one robot, with its history.

    ``history`` holds the entries of the file as read, e.g.
    ``{"action": "pass", "phase": 0, "utc": ..., "server_version": ..., "note": ...}``.
    """

    robot_id: str
    host: str
    passed: int | None
    history: tuple[Mapping[str, Any], ...] = ()


@dataclass(frozen=True, slots=True)
class PhaseLock:
    """The phase-lock file as read. Unreadable means every robot is locked."""

    readable: bool
    problem: str | None
    records: tuple[PhaseRecord, ...]


def _unreadable(problem: str) -> PhaseLock:
    return PhaseLock(readable=False, problem=problem, records=())


def _is_int(value: object) -> bool:
    return isinstance(value, int) and not isinstance(value, bool)


def _parse_record(raw: object, index: int) -> PhaseRecord:
    if not isinstance(raw, dict):
        raise ValueError(f"robots[{index}] is not an object")
    robot_id = raw.get("robot_id")
    host = raw.get("host")
    passed = raw.get("passed")
    history = raw.get("history", [])
    if not isinstance(robot_id, str) or not robot_id:
        raise ValueError(f"robots[{index}].robot_id is not a string")
    if not isinstance(host, str) or not host:
        raise ValueError(f"robots[{index}].host is not a string")
    if passed is not None and not (_is_int(passed) and 0 <= passed <= 4):
        raise ValueError(f"robots[{index}].passed must be null or an integer 0 to 4")
    if not isinstance(history, list) or not all(isinstance(e, dict) for e in history):
        raise ValueError(f"robots[{index}].history must be a list of objects")
    return PhaseRecord(
        robot_id=robot_id, host=host, passed=passed, history=tuple(dict(e) for e in history)
    )


def load_phase_lock(data_dir: Path) -> PhaseLock:
    """Read the file. Never raises, never writes, renames or backs up anything."""
    path = phase_lock_path(data_dir)
    try:
        raw_bytes = path.read_bytes()
    except FileNotFoundError:
        return PhaseLock(readable=True, problem=None, records=())
    except OSError as exc:
        return _unreadable(f"{path.name} cannot be read: {exc.strerror or exc}")
    try:
        document = json.loads(raw_bytes.decode("utf-8"))
    except UnicodeDecodeError, ValueError:
        return _unreadable(f"{path.name} is not valid JSON.")
    if not isinstance(document, dict):
        return _unreadable(f"{path.name} is not a JSON object.")
    version = document.get("format_version")
    if not _is_int(version):
        return _unreadable(f"{path.name} has no integer format_version.")
    if version > PHASE_LOCK_VERSION:
        return _unreadable(f"{path.name} was written by a newer version of this software.")
    if version < PHASE_LOCK_VERSION:
        return _unreadable(f"{path.name} has an unsupported format_version ({version}).")
    robots = document.get("robots")
    if not isinstance(robots, list):
        return _unreadable(f"{path.name}: robots is not a list.")
    try:
        records = tuple(_parse_record(item, index) for index, item in enumerate(robots))
    except ValueError as exc:
        return _unreadable(f"{path.name}: {exc}.")
    seen: set[tuple[str, str]] = set()
    for record in records:
        key = (record.robot_id, record.host)
        if key in seen:
            return _unreadable(
                f"{path.name}: duplicate record for {record.robot_id} at {record.host}."
            )
        seen.add(key)
    return PhaseLock(readable=True, problem=None, records=records)


def passed_level(lock: PhaseLock, robot: RobotConfig) -> int | None:
    """The highest phase passed on this robot; both id and host must match the record."""
    if not lock.readable:
        return None
    for record in lock.records:
        if record.robot_id == robot.id and record.host == robot.address.host:
            return record.passed
    return None


def grant_for(passed: int | None, *, simulated: bool) -> frozenset[Capability]:
    """Capabilities unlocked at a level: introduced by phase P, unlocked when passed >= P - 1."""
    if simulated:
        return ALL_CAPABILITIES
    if passed is None:
        return frozenset()
    return frozenset(c for c, phase in CAPABILITY_PHASE.items() if passed >= phase - 1)


def write_phase_lock(data_dir: Path, records: Sequence[PhaseRecord]) -> None:
    """Write the file with a backup. Called by ``backend/tools/phase.py`` only."""
    document = {
        "format_version": PHASE_LOCK_VERSION,
        "robots": [
            {
                "robot_id": record.robot_id,
                "host": record.host,
                "passed": record.passed,
                "history": [dict(entry) for entry in record.history],
            }
            for record in records
        ],
    }
    write_versioned(
        phase_lock_path(data_dir), document, kind=PHASE_LOCK_KIND, data_dir=data_dir, backup=True
    )
