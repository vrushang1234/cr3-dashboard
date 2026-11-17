"""Vendor alarm tables and alarm descriptions (protocol.md section 9)."""

import json
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Final, Literal

from backend.robot.errors import AlarmTableError
from backend.robot.wire import ErrorIds

__all__ = ["DEFAULT_TABLE_DIR", "AlarmInfo", "AlarmTable", "DescribedAlarm"]

DEFAULT_TABLE_DIR: Final[Path] = (
    Path(__file__).resolve().parent.parent.parent / "third_party" / "dobot" / "python-sdk-v3"
)

_CONTROLLER_FILE: Final[str] = "alarm_controller.json"
_SERVO_FILE: Final[str] = "alarm_servo.json"
_SPECIAL_CONTROLLER: Final[dict[int, str]] = {
    -2: "Collision detected",
    -3: "SafeSkin collision detected",
}

Source = Literal["controller", "servo"]


@dataclass(frozen=True, slots=True)
class AlarmInfo:
    """What the vendor table says about one alarm id."""

    alarm_id: int
    source: Source
    known: bool
    level: int | None
    description: str
    cause: str
    solution: str


@dataclass(frozen=True, slots=True)
class DescribedAlarm:
    """An alarm from a ``GetErrorID()`` reply with its table entry."""

    info: AlarmInfo
    joint: int | None  # 1..6 for a servo alarm, None for a controller alarm

    def summary(self) -> str:
        """``"controller {id}: {description}"`` or ``"joint {j} servo {id}: {description}"``."""
        if self.joint is None:
            return f"controller {self.info.alarm_id}: {self.info.description}"
        return f"joint {self.joint} servo {self.info.alarm_id}: {self.info.description}"


def _clean(value: Any) -> str:
    """Strip a text field and reduce inner runs of whitespace to one space."""
    if not isinstance(value, str):
        return ""
    return " ".join(value.split())


def _unknown(alarm_id: int, source: Source) -> AlarmInfo:
    """The entry for an id that is not in its table."""
    return AlarmInfo(
        alarm_id=alarm_id,
        source=source,
        known=False,
        level=None,
        description=f"unknown alarm {alarm_id}",
        cause="",
        solution="",
    )


def _load_file(path: Path, source: Source) -> dict[int, AlarmInfo]:
    """Read one vendor table; the first entry of a duplicated id wins."""
    try:
        text = path.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError) as exc:
        raise AlarmTableError(f"The alarm table {path} could not be read.") from exc
    try:
        data = json.loads(text)
    except ValueError as exc:
        raise AlarmTableError(f"The alarm table {path} is not valid JSON.") from exc
    if not isinstance(data, list):
        raise AlarmTableError(f"The alarm table {path} is not a list of alarms.")
    table: dict[int, AlarmInfo] = {}
    for entry in data:
        if not isinstance(entry, dict):
            raise AlarmTableError(f"The alarm table {path} holds an entry that is not an object.")
        alarm_id = entry.get("id")
        english = entry.get("en")
        if isinstance(alarm_id, bool) or not isinstance(alarm_id, int):
            raise AlarmTableError(f"The alarm table {path} holds an entry without an integer id.")
        if not isinstance(english, dict):
            raise AlarmTableError(f"The alarm table {path} holds an entry without English text.")
        if alarm_id in table:
            continue
        level = entry.get("level")
        table[alarm_id] = AlarmInfo(
            alarm_id=alarm_id,
            source=source,
            known=True,
            level=level if isinstance(level, int) and not isinstance(level, bool) else None,
            description=_clean(english.get("description")),
            cause=_clean(english.get("cause")),
            solution=_clean(english.get("solution")),
        )
    return table


class AlarmTable:
    """The controller and servo alarm tables, kept as separate namespaces."""

    def __init__(self, controller: dict[int, AlarmInfo], servo: dict[int, AlarmInfo]) -> None:
        """Wrap already loaded tables; use :meth:`load` to read the vendor files."""
        self._controller = dict(controller)
        self._servo = dict(servo)

    @classmethod
    def load(cls, directory: Path | None = None) -> AlarmTable:
        """Read ``alarm_controller.json`` and ``alarm_servo.json`` from ``directory``.

        The default is ``DEFAULT_TABLE_DIR``. Raises ``AlarmTableError`` if either file is
        missing, is not valid JSON, or is not a list of objects with an integer ``id`` and an
        ``en`` object.
        """
        base = DEFAULT_TABLE_DIR if directory is None else Path(directory)
        controller = _load_file(base / _CONTROLLER_FILE, "controller")
        servo = _load_file(base / _SERVO_FILE, "servo")
        return cls(controller, servo)

    @property
    def controller_count(self) -> int:
        """Distinct ids in the controller table."""
        return len(self._controller)

    @property
    def servo_count(self) -> int:
        """Distinct ids in the servo table."""
        return len(self._servo)

    def controller(self, alarm_id: int) -> AlarmInfo:
        """Look up a controller alarm id (including -2 and -3). Never raises."""
        special = _SPECIAL_CONTROLLER.get(alarm_id)
        if special is not None:
            return AlarmInfo(
                alarm_id=alarm_id,
                source="controller",
                known=True,
                level=None,
                description=special,
                cause="",
                solution="",
            )
        return self._controller.get(alarm_id) or _unknown(alarm_id, "controller")

    def servo(self, alarm_id: int) -> AlarmInfo:
        """Look up a servo alarm id. Never raises."""
        return self._servo.get(alarm_id) or _unknown(alarm_id, "servo")

    def describe(self, error_ids: ErrorIds) -> tuple[DescribedAlarm, ...]:
        """Describe every alarm: controller alarms in reply order, then servo alarms J1..J6."""
        result: list[DescribedAlarm] = [
            DescribedAlarm(info=self.controller(alarm_id), joint=None)
            for alarm_id in error_ids.controller
        ]
        for joint, ids in enumerate(error_ids.servo, start=1):
            result.extend(
                DescribedAlarm(info=self.servo(alarm_id), joint=joint) for alarm_id in ids
            )
        return tuple(result)
