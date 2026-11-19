"""The points store (``docs/tasks/M6-phase4-points-gripper.md`` section 4, ``core.md`` 9).

Saved positions, one file for real robots and one for simulated robots. A point belongs to a
robot id at a host. ``list`` and ``get`` read memory only. ``create``, ``update`` and ``delete``
write the file (atomically, with a backup) and are called from worker threads of the web layer
only; each publishes its own ``point`` event after the file is written.

This module never touches a robot or a network.
"""

from __future__ import annotations

import logging
import math
import threading
import unicodedata
import uuid
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Final, Literal

from backend.control.planner import FRAME_TOL
from backend.core.errors import CoreError
from backend.core.events import EventBus
from backend.core.storage import read_versioned, write_versioned

__all__ = [
    "MAX_POINTS_PER_ROBOT",
    "POINTS_FORMAT_VERSION",
    "POINT_NAME_MAX",
    "PointCapture",
    "PointError",
    "PointStore",
    "StoredPoint",
    "capture_from",
    "check_name",
    "frames_match",
    "points_path",
]

_log = logging.getLogger("cr3.points")

type Joints = tuple[float, float, float, float, float, float]
type Pose6 = tuple[float, float, float, float, float, float]

MAX_POINTS_PER_ROBOT: Final = 500
POINT_NAME_MAX: Final = 40
POINTS_FORMAT_VERSION: Final = 1

_KIND_REAL: Final = "points"
_KIND_SIM: Final = "points-sim"  # its own backup directory: the two files share a name
_SIM_DIR: Final = "sim"


@dataclass(frozen=True, slots=True)
class PointCapture:
    """What ``save_point`` returns in ``CommandResult.data``, as a record."""

    joints_deg: Joints
    pose: Pose6
    user_index: int
    tool_index: int
    user_frame: Pose6
    tool_frame: Pose6


@dataclass(frozen=True, slots=True)
class StoredPoint:
    """One saved point: the fields of the JSON document."""

    point_id: str
    robot_id: str
    host: str
    name: str
    revision: int
    joints_deg: Joints
    pose: Pose6
    user_index: int
    tool_index: int
    user_frame: Pose6
    tool_frame: Pose6
    created_utc: str
    updated_utc: str


class PointError(CoreError):
    """A refused points operation."""

    code: Literal["not_found", "name_invalid", "name_taken", "too_many"]
    problem: str  # name_invalid: empty, too_long, control_character; name_taken: taken

    def __init__(
        self,
        code: Literal["not_found", "name_invalid", "name_taken", "too_many"],
        message: str,
        problem: str = "",
    ) -> None:
        self.code = code
        self.problem = problem
        super().__init__(message)


def points_path(data_dir: Path, *, simulated: bool) -> Path:
    """``data/points.json`` for real robots, ``data/sim/points.json`` for simulated ones."""
    base = Path(data_dir)
    return base / _SIM_DIR / "points.json" if simulated else base / "points.json"


def check_name(name: str) -> str:
    """The stripped name, or ``PointError("name_invalid", ...)``."""
    if not isinstance(name, str):
        raise PointError("name_invalid", "A point name must be text.", "empty")
    stripped = name.strip()
    if not stripped:
        raise PointError("name_invalid", "A point needs a name.", "empty")
    if len(stripped) > POINT_NAME_MAX:
        raise PointError(
            "name_invalid",
            f"A point name is at most {POINT_NAME_MAX} characters.",
            "too_long",
        )
    if any(unicodedata.category(char) in ("Cc", "Zl", "Zp") for char in stripped):
        raise PointError(
            "name_invalid", "A point name must not contain control characters.", "control_character"
        )
    return stripped


def _six(value: Any, field: str) -> tuple[float, float, float, float, float, float]:
    if isinstance(value, (str, bytes)) or not isinstance(value, Sequence) or len(value) != 6:
        raise ValueError(f"{field} must be six numbers")
    out: list[float] = []
    for item in value:
        if isinstance(item, bool) or not isinstance(item, (int, float)):
            raise ValueError(f"{field} must be six numbers")
        number = float(item)
        if not math.isfinite(number):
            raise ValueError(f"{field} must be six finite numbers")
        out.append(number)
    return (out[0], out[1], out[2], out[3], out[4], out[5])


def _index(value: Any, field: str) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or value < 0:
        raise ValueError(f"{field} must be a whole number of 0 or more")
    return value


def capture_from(data: Mapping[str, Any]) -> PointCapture:
    """A ``PointCapture`` from ``CommandResult.data``; ``ValueError`` if it is malformed."""
    if not isinstance(data, Mapping):
        raise ValueError("a point capture must be a mapping")
    try:
        return PointCapture(
            joints_deg=_six(data["joints_deg"], "joints_deg"),
            pose=_six(data["pose"], "pose"),
            user_index=_index(data["user_index"], "user_index"),
            tool_index=_index(data["tool_index"], "tool_index"),
            user_frame=_six(data["user_frame"], "user_frame"),
            tool_frame=_six(data["tool_frame"], "tool_frame"),
        )
    except KeyError as exc:
        raise ValueError(f"a point capture needs {exc.args[0]}") from exc


def frames_match(
    point: StoredPoint,
    *,
    user_index: int,
    tool_index: int,
    user_frame: Sequence[float],
    tool_frame: Sequence[float],
) -> bool:
    """True if the active frames are the ones the point was taught in (indices equal, every
    frame component within ``FRAME_TOL``)."""
    if point.user_index != user_index or point.tool_index != tool_index:
        return False
    if len(user_frame) != 6 or len(tool_frame) != 6:
        return False
    pairs = (
        *zip(point.user_frame, user_frame, strict=True),
        *zip(point.tool_frame, tool_frame, strict=True),
    )
    return all(abs(a - b) <= FRAME_TOL for a, b in pairs)


def _now_utc() -> str:
    return datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def _entry_from(
    point_id: str,
    robot_id: str,
    host: str,
    name: str,
    revision: int,
    capture: PointCapture,
    created_utc: str,
    updated_utc: str,
) -> dict[str, Any]:
    return {
        "point_id": point_id,
        "robot_id": robot_id,
        "host": host,
        "name": name,
        "revision": revision,
        "joints_deg": list(capture.joints_deg),
        "pose": list(capture.pose),
        "user_index": capture.user_index,
        "tool_index": capture.tool_index,
        "user_frame": list(capture.user_frame),
        "tool_frame": list(capture.tool_frame),
        "created_utc": created_utc,
        "updated_utc": updated_utc,
    }


def _parse_entry(entry: Any) -> StoredPoint | None:
    """A ``StoredPoint`` from a stored entry, or None if the entry is not usable."""
    if not isinstance(entry, dict):
        return None
    try:
        strings = [entry[key] for key in ("point_id", "robot_id", "host", "name")]
        stamps = [entry[key] for key in ("created_utc", "updated_utc")]
        revision = entry["revision"]
        if not all(isinstance(s, str) for s in (*strings, *stamps)):
            return None
        if isinstance(revision, bool) or not isinstance(revision, int):
            return None
        return StoredPoint(
            point_id=strings[0],
            robot_id=strings[1],
            host=strings[2],
            name=strings[3],
            revision=revision,
            joints_deg=_six(entry["joints_deg"], "joints_deg"),
            pose=_six(entry["pose"], "pose"),
            user_index=_index(entry["user_index"], "user_index"),
            tool_index=_index(entry["tool_index"], "tool_index"),
            user_frame=_six(entry["user_frame"], "user_frame"),
            tool_frame=_six(entry["tool_frame"], "tool_frame"),
            created_utc=stamps[0],
            updated_utc=stamps[1],
        )
    except KeyError, ValueError:
        return None


class PointStore:
    """The points of one file; thread-safe."""

    def __init__(self, path: Path, *, events: EventBus) -> None:
        """Load ``path`` by the rules of ``core.md`` 9.

        A newer ``format_version`` raises ``StorageError`` and the file is never overwritten. A
        corrupt file is set aside and the newest valid backup loaded, with a warning notice.
        """
        self._path = Path(path)
        self._events = events
        if self._path.parent.name == _SIM_DIR:
            self._data_dir = self._path.parent.parent
            self._kind = _KIND_SIM
        else:
            self._data_dir = self._path.parent
            self._kind = _KIND_REAL
        self._lock = threading.Lock()
        existed = self._path.exists()
        document, backup_used = read_versioned(
            self._path,
            kind=self._kind,
            current_version=POINTS_FORMAT_VERSION,
            data_dir=self._data_dir,
        )
        entries: list[Any] = []
        if document is not None:
            raw = document.get("points", [])
            if isinstance(raw, list):
                entries = list(raw)
        # Every entry is kept in the file untouched: those of other robots and hosts, and those
        # this version cannot use at all, an entry that is not even an object included.
        self._entries: list[Any] = entries
        if backup_used is not None:
            events.publish(
                kind="notice",
                level="warning",
                message=(
                    f"{self._path.name} was corrupt and was set aside; "
                    f"the backup {backup_used} was loaded."
                ),
                data={"code": "points_restored_from_backup", "backup": backup_used},
            )
        elif document is None and existed:
            events.publish(
                kind="notice",
                level="warning",
                message=(
                    f"{self._path.name} was corrupt and was set aside; "
                    "no valid backup exists, so there are no saved points."
                ),
                data={"code": "points_file_corrupt"},
            )

    # -- reads (memory only) ---------------------------------------------------------------

    def list(self, robot_id: str, host: str) -> tuple[StoredPoint, ...]:
        """The robot's points in order of creation."""
        with self._lock:
            return self._of(robot_id, host)

    def get(self, robot_id: str, host: str, point_id: str) -> StoredPoint:
        """One point; ``PointError("not_found", ...)`` if the robot has none of that id."""
        with self._lock:
            for point in self._of(robot_id, host):
                if point.point_id == point_id:
                    return point
        raise PointError("not_found", "There is no such point.")

    def _of(self, robot_id: str, host: str) -> tuple[StoredPoint, ...]:
        found: list[StoredPoint] = []
        for entry in self._entries:
            if not self._is_of(entry, robot_id, host):
                continue
            point = _parse_entry(entry)
            if point is not None:
                found.append(point)
        return tuple(found)

    # -- writes ----------------------------------------------------------------------------

    def create(self, robot_id: str, host: str, name: str, capture: PointCapture) -> StoredPoint:
        """Add a point (revision 1). ``name_invalid``, ``name_taken``, ``too_many``."""
        clean = check_name(name)
        with self._lock:
            current = self._of(robot_id, host)
            if len(current) >= MAX_POINTS_PER_ROBOT:
                raise PointError(
                    "too_many",
                    f"A robot has room for {MAX_POINTS_PER_ROBOT} points.",
                    "too_many",
                )
            self._require_free(current, clean, except_id=None)
            now = _now_utc()
            entry = _entry_from(str(uuid.uuid4()), robot_id, host, clean, 1, capture, now, now)
            self._commit([*self._entries, entry])
            point = _parse_entry(entry)
            assert point is not None
            self._publish("saved", point)
            return point

    def update(
        self,
        robot_id: str,
        host: str,
        point_id: str,
        *,
        name: str | None = None,
        capture: PointCapture | None = None,
    ) -> StoredPoint:
        """Rename and/or re-teach a point; its revision rises by one."""
        if name is None and capture is None:
            raise ValueError("update needs a name, a capture or both")
        clean = check_name(name) if name is not None else None
        with self._lock:
            current = self._of(robot_id, host)
            old = next((p for p in current if p.point_id == point_id), None)
            if old is None:
                raise PointError("not_found", "There is no such point.")
            if clean is not None:
                self._require_free(current, clean, except_id=point_id)
            taught = capture or PointCapture(
                old.joints_deg, old.pose, old.user_index, old.tool_index,
                old.user_frame, old.tool_frame,
            )  # fmt: skip
            entry = _entry_from(
                old.point_id,
                old.robot_id,
                old.host,
                clean if clean is not None else old.name,
                old.revision + 1,
                taught,
                old.created_utc,
                _now_utc(),
            )
            entries = [
                entry if self._is_of(e, robot_id, host) and e.get("point_id") == point_id else e
                for e in self._entries
            ]
            self._commit(entries)
            point = _parse_entry(entry)
            assert point is not None
            self._publish("updated", point)
            return point

    def delete(self, robot_id: str, host: str, point_id: str) -> None:
        """Remove a point."""
        with self._lock:
            old = next((p for p in self._of(robot_id, host) if p.point_id == point_id), None)
            if old is None:
                raise PointError("not_found", "There is no such point.")
            entries = [
                e
                for e in self._entries
                if not (self._is_of(e, robot_id, host) and e.get("point_id") == point_id)
            ]
            self._commit(entries)
            self._publish("deleted", old)

    # -- helpers (the lock is held) --------------------------------------------------------

    @staticmethod
    def _is_of(entry: Any, robot_id: str, host: str) -> bool:
        """An entry of this robot at this host; an entry that is not an object is nobody's."""
        return (
            isinstance(entry, dict)
            and entry.get("robot_id") == robot_id
            and entry.get("host") == host
        )

    @staticmethod
    def _require_free(current: Sequence[StoredPoint], name: str, *, except_id: str | None) -> None:
        folded = name.casefold()
        for point in current:
            if point.point_id != except_id and point.name.casefold() == folded:
                raise PointError(
                    "name_taken", f"Another point is already called {point.name!r}.", "taken"
                )

    def _commit(self, entries: list[Any]) -> None:
        """Write the file; memory changes only if the write succeeded."""
        document = {"format_version": POINTS_FORMAT_VERSION, "points": entries}
        write_versioned(self._path, document, kind=self._kind, data_dir=self._data_dir, backup=True)
        self._entries = entries

    def _publish(self, what: str, point: StoredPoint) -> None:
        self._events.publish(
            kind="point",
            message=f"Point {what}.",
            robot_id=point.robot_id,
            data={
                "what": what,
                "point_id": point.point_id,
                "name": point.name,
                "revision": point.revision,
            },
        )
