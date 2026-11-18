"""The motion calibration (motion.md 16): read at server start, written by the characterise tool.

Calibration is per robot (BOARD.md ruling 62): one document per robot,
``data/state/motion-calibration/<robot_id>.json`` (``format_version`` 1; ruling 49): ``robot_id``,
``host``, ``created_utc``, ``source_zip``, ``coverage``, ``measured``, ``values`` and, once
applied, ``applied_utc``. ``values`` holds the five derived parameters by their names in
motion.md 2: ``TRACK_LAG_S``, ``GUARD_LAG_S``, ``SETTLE_TIMEOUT_S``, ``STOP_PLANNED_TIMEOUT_S``
and ``HEARTBEAT_TIMEOUT_MS``. It is written only through ``write_calibration``, which takes the
file name from the document's own ``robot_id``, and read only by that robot's core: a file for
another robot is never read.

``load_calibration`` applies a document only if its ``robot_id`` and ``host`` equal the
configuration's; it clamps every value to the bounds of motion.md 16. A file it cannot use gives
the provisional values (one measured at a joint speed cap lower than the configured one is such a
file, ruling 95: the arm was not measured at the speed now allowed), and the reason is in
``problems`` so that the caller can publish an ``error`` notice. A usable file whose thresholds
are inconsistent at the robot's configured joint speed cap (ruling 61: the tracking window must be
smaller than the guard window at every speed up to the cap) is **refused**: ``thresholds`` is
``None``, the reason is in ``refusal``, and motion stays unavailable for that robot.
``GUARD_CEILING_DEG`` and the margins are never calibrated.

Storage calls: made at server start by the driver (never on a control thread) and by the tool.
"""

from __future__ import annotations

import math
import re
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
    "Calibration",
    "calibration_path",
    "load_calibration",
    "write_calibration",
]

CALIBRATION_FORMAT_VERSION: Final = 1
CALIBRATION_KIND: Final = "motion-calibration"
PROVISIONAL: Final = "provisional"

# A robot id as config.yaml allows it (core.md 2.1); it is the calibration file's name.
_ROBOT_ID: Final = re.compile(r"[a-z][a-z0-9_-]{0,31}")

# Bounds of motion.md 16, lower and upper.
_TRACK_LAG_BOUNDS_S: Final = (0.05, 0.40)
_GUARD_LAG_ABOVE_TRACK_S: Final = 0.05
_GUARD_LAG_MAX_S: Final = 0.50
_SETTLE_BOUNDS_S: Final = (0.5, 2.0)
_STOP_PLANNED_BOUNDS_S: Final = (1.0, 2.5)
_HEARTBEAT_BOUNDS_MS: Final = (200.0, 300.0)
_CAP_TOLERANCE_DEG_S: Final = 1e-6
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


@dataclass(frozen=True, slots=True)
class Calibration:
    """What ``load_calibration`` found for one robot.

    ``thresholds`` is ``None`` exactly when ``refusal`` is set: the calibration is inconsistent at
    the configured joint speed cap and motion stays unavailable (ruling 61). ``problems`` are the
    reasons a file that should apply could not be used; the provisional values are then in use.
    """

    thresholds: Thresholds | None
    times: CalibratedTimes
    source: str  # "provisional" or words naming the file's record
    problems: tuple[str, ...] = ()
    refusal: str | None = None


def calibration_path(data_dir: Path, robot_id: str) -> Path:
    """``<data dir>/state/motion-calibration/<robot_id>.json``.

    ``ValueError`` for a ``robot_id`` that config.yaml would not allow.
    """
    if not isinstance(robot_id, str) or _ROBOT_ID.fullmatch(robot_id) is None:
        raise ValueError(f"{robot_id!r} is not a robot id.")
    return Path(data_dir) / "state" / "motion-calibration" / f"{robot_id}.json"


def _clamp(value: float, lower: float, upper: float) -> float:
    return min(max(value, lower), upper)


def _number(values: Mapping[str, Any], key: str) -> float:
    value = values.get(key)
    if isinstance(value, bool) or not isinstance(value, int | float) or not math.isfinite(value):
        raise ValueError(f"{key} is missing or not a finite number")
    return float(value)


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
    data_dir: Path, robot: RobotConfig, *, joint_speed_cap_deg_s: float
) -> Calibration:
    """The values in use for ``robot``, clamped to the bounds of motion.md 16, and their source.

    Reads only ``robot``'s own file. Without a usable file the provisional values are returned
    (with the reason in ``problems`` when a file exists but cannot be used). The thresholds are
    validated at ``joint_speed_cap_deg_s``, the configured joint speed cap; a calibration that is
    inconsistent there is refused (``thresholds`` ``None``, ``refusal`` set). ``ValueError`` if the
    cap itself is not a speed the thresholds accept (above 0, at most 36 deg/s).
    """
    provisional_thresholds = Thresholds(joint_speed_cap_deg_s=joint_speed_cap_deg_s)

    def provisional(*problems: str) -> Calibration:
        return Calibration(provisional_thresholds, CalibratedTimes(), PROVISIONAL, problems)

    path = calibration_path(data_dir, robot.id)
    try:
        document, _ = read_versioned(
            path,
            kind=CALIBRATION_KIND,
            current_version=CALIBRATION_FORMAT_VERSION,
            data_dir=Path(data_dir),
            fail_closed=True,
        )
    except StorageError as exc:
        return provisional(str(exc))
    if document is None:
        return provisional()
    if document.get("robot_id") != robot.id:
        return provisional(
            f"{path.name} is for robot {document.get('robot_id')!r}, not {robot.id}."
        )
    if document.get("host") != robot.address.host:
        return provisional(
            f"{path.name} is for robot {robot.id} at {document.get('host')!r}, but the robot is "
            f"configured at {robot.address.host}."
        )
    measured = document.get("measured")
    try:
        measured_cap = _number(measured, "v_cap_deg_s") if isinstance(measured, Mapping) else None
    except ValueError:
        measured_cap = None
    if measured_cap is None:
        return provisional(f"{path.name} does not say the joint speed cap it was measured at.")
    if measured_cap < joint_speed_cap_deg_s - _CAP_TOLERANCE_DEG_S:
        return provisional(
            f"{path.name} was measured at a joint speed cap of {measured_cap:g} deg/s, below the "
            f"configured {joint_speed_cap_deg_s:g} deg/s: the arm was not measured at the speed "
            "now allowed."
        )
    values = document.get("values")
    if not isinstance(values, Mapping):
        return provisional(f"{path.name} has no values.")
    try:
        raw = {key: _number(values, key) for key in _VALUE_KEYS}
    except ValueError as exc:
        return provisional(f"{path.name}: {exc}.")
    track = _clamp(raw["TRACK_LAG_S"], *_TRACK_LAG_BOUNDS_S)
    guard = _clamp(raw["GUARD_LAG_S"], track + _GUARD_LAG_ABOVE_TRACK_S, _GUARD_LAG_MAX_S)
    times = CalibratedTimes(
        settle_timeout_s=_clamp(raw["SETTLE_TIMEOUT_S"], *_SETTLE_BOUNDS_S),
        stop_planned_timeout_s=_clamp(raw["STOP_PLANNED_TIMEOUT_S"], *_STOP_PLANNED_BOUNDS_S),
        heartbeat_timeout_ms=_clamp(raw["HEARTBEAT_TIMEOUT_MS"], *_HEARTBEAT_BOUNDS_MS),
    )
    source = _source(document)
    try:
        thresholds = Thresholds(
            guard_lag_s=guard, track_lag_s=track, joint_speed_cap_deg_s=joint_speed_cap_deg_s
        )
    except ValueError as exc:
        return Calibration(None, times, source, (), f"{path.name}: {exc}")
    return Calibration(thresholds, times, source)


def write_calibration(data_dir: Path, document: Mapping[str, Any]) -> tuple[Path, Path | None]:
    """Store ``document`` as its robot's applied calibration, atomically and with a backup.

    The file is the one of the document's own ``robot_id``; ``ValueError`` if that is not a robot
    id. Called only by ``backend/tools/characterise.py``. Returns the path written and the
    backup of the previous file, if there was one.
    """
    path = calibration_path(data_dir, document.get("robot_id"))  # type: ignore[arg-type]
    backup = write_versioned(
        path, document, kind=CALIBRATION_KIND, data_dir=Path(data_dir), backup=True
    )
    return path, backup
