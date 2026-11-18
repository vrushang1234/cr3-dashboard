"""The motion calibration (motion.md 16): read at server start, written by the characterise tool.

The calibration document is ``data/state/motion-calibration.json`` (``format_version`` 1; BOARD.md
ruling 49): ``robot_id``, ``host``, ``created_utc``, ``source_zip``, ``coverage``, ``measured``,
``values`` and, once applied, ``applied_utc``. ``values`` holds the five derived parameters by
their names in motion.md 2: ``TRACK_LAG_S``, ``GUARD_LAG_S``, ``SETTLE_TIMEOUT_S``,
``STOP_PLANNED_TIMEOUT_S`` and ``HEARTBEAT_TIMEOUT_MS``.

``load_calibration`` applies a document only if its ``robot_id`` and ``host`` equal the
configuration's; it clamps every value to the bounds of motion.md 16. A file it cannot use gives
the provisional values, and the reason is appended to ``problems`` so that the caller can publish
an ``error`` notice. A document for another robot is not a problem: it is simply not this robot's.
``GUARD_CEILING_DEG`` and the margins are never calibrated.

Storage calls: made at server start by the driver (never on a control thread) and by the tool.
"""

from __future__ import annotations

import math
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Final

from backend.core.config import RobotConfig
from backend.core.errors import StorageError
from backend.core.storage import read_versioned, write_versioned
from backend.safety.guard import Thresholds

__all__ = [
    "CALIBRATION_FORMAT_VERSION",
    "CALIBRATION_KIND",
    "PROVISIONAL",
    "CalibratedTimes",
    "calibration_path",
    "load_calibration",
    "write_calibration",
]

CALIBRATION_FORMAT_VERSION: Final = 1
CALIBRATION_KIND: Final = "motion-calibration"
PROVISIONAL: Final = "provisional"

# Bounds of motion.md 16, lower and upper.
_TRACK_LAG_BOUNDS_S: Final = (0.05, 0.40)
_GUARD_LAG_ABOVE_TRACK_S: Final = 0.05
_GUARD_LAG_MAX_S: Final = 0.50
_SETTLE_BOUNDS_S: Final = (0.5, 2.0)
_STOP_PLANNED_BOUNDS_S: Final = (1.0, 2.5)
_HEARTBEAT_BOUNDS_MS: Final = (200.0, 300.0)
_VALUE_KEYS: Final = (
    "TRACK_LAG_S",
    "GUARD_LAG_S",
    "SETTLE_TIMEOUT_S",
    "STOP_PLANNED_TIMEOUT_S",
    "HEARTBEAT_TIMEOUT_MS",
)


@dataclass(frozen=True, slots=True)
class CalibratedTimes:
    """The calibrated times of motion.md 16; the defaults are the provisional values."""

    settle_timeout_s: float = 1.0
    stop_planned_timeout_s: float = 1.5
    heartbeat_timeout_ms: float = 300.0


def calibration_path(data_dir: Path) -> Path:
    """``<data dir>/state/motion-calibration.json``."""
    return Path(data_dir) / "state" / "motion-calibration.json"


def _clamp(value: float, lower: float, upper: float) -> float:
    return min(max(value, lower), upper)


def _number(values: Mapping[str, Any], key: str) -> float:
    value = values.get(key)
    if isinstance(value, bool) or not isinstance(value, int | float) or not math.isfinite(value):
        raise ValueError(f"{key} is missing or not a finite number")
    return float(value)


def _provisional() -> tuple[Thresholds, CalibratedTimes, str]:
    return Thresholds(), CalibratedTimes(), PROVISIONAL


def _source(document: Mapping[str, Any]) -> str:
    """Words naming the document's record: its zip, creation and application times."""
    parts = [
        f"{name} {document[key]}"
        for name, key in (
            ("measured from", "source_zip"),
            ("created", "created_utc"),
            ("applied", "applied_utc"),
        )
        if isinstance(document.get(key), str)
    ]
    text = "calibration file" + (" (" + ", ".join(parts) + ")" if parts else "")
    return "".join(char if " " <= char <= "~" else "?" for char in text)[:200]


def load_calibration(
    data_dir: Path, robot: RobotConfig, *, problems: list[str] | None = None
) -> tuple[Thresholds, CalibratedTimes, str]:
    """The values in use, clamped to the bounds of motion.md 16, and their source.

    The source is ``"provisional"`` or words naming the file's record. Without a usable file for
    this robot the provisional values are returned; when a file exists that should apply to this
    robot but cannot be used, the reason is appended to ``problems``.
    """
    path = calibration_path(data_dir)
    note = problems if problems is not None else []
    try:
        document, _ = read_versioned(
            path,
            kind=CALIBRATION_KIND,
            current_version=CALIBRATION_FORMAT_VERSION,
            data_dir=Path(data_dir),
            fail_closed=True,
        )
    except StorageError as exc:
        note.append(f"{path.name} cannot be used: {exc}")
        return _provisional()
    if document is None:
        return _provisional()
    if document.get("robot_id") != robot.id:
        return _provisional()  # another robot's calibration
    if document.get("host") != robot.address.host:
        note.append(
            f"{path.name} is for robot {robot.id} at {document.get('host')!r}, but the robot is "
            f"configured at {robot.address.host}."
        )
        return _provisional()
    values = document.get("values")
    if not isinstance(values, Mapping):
        note.append(f"{path.name} has no values.")
        return _provisional()
    try:
        raw = {key: _number(values, key) for key in _VALUE_KEYS}
        track = _clamp(raw["TRACK_LAG_S"], *_TRACK_LAG_BOUNDS_S)
        guard = _clamp(raw["GUARD_LAG_S"], track + _GUARD_LAG_ABOVE_TRACK_S, _GUARD_LAG_MAX_S)
        settle = _clamp(raw["SETTLE_TIMEOUT_S"], *_SETTLE_BOUNDS_S)
        stop_planned = _clamp(raw["STOP_PLANNED_TIMEOUT_S"], *_STOP_PLANNED_BOUNDS_S)
        heartbeat = _clamp(raw["HEARTBEAT_TIMEOUT_MS"], *_HEARTBEAT_BOUNDS_MS)
        thresholds = Thresholds(guard_lag_s=guard, track_lag_s=track)
    except ValueError as exc:
        note.append(f"{path.name} cannot be used: {exc}.")
        return _provisional()
    times = CalibratedTimes(
        settle_timeout_s=settle,
        stop_planned_timeout_s=stop_planned,
        heartbeat_timeout_ms=heartbeat,
    )
    return thresholds, times, _source(document)


def write_calibration(data_dir: Path, document: Mapping[str, Any]) -> Path:
    """Store ``document`` as the applied calibration, atomically and with a backup.

    Called only by ``backend/tools/characterise.py``. Returns the path written.
    """
    path = calibration_path(data_dir)
    write_versioned(path, document, kind=CALIBRATION_KIND, data_dir=Path(data_dir), backup=True)
    return path
