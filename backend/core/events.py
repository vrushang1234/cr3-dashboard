"""The server-wide event bus (core.md section 8).

One bounded, thread-safe ring of the last events. ``publish`` assigns the next ``seq`` (from 1,
no gaps) and appends under a lock; it is cheap enough for control threads. Consumers poll
``since(after_seq)``. Every event is also logged by ``cr3.core.event`` at its own level
(core.md 11); the log call hands the record to the configured handlers and does no formatting
of its own.
"""

import logging
import threading
import time
from collections import deque
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from types import MappingProxyType
from typing import Any, Final, Literal

__all__ = ["DEFAULT_CAPACITY", "Event", "EventBus", "EventLevel"]

_log = logging.getLogger("cr3.core.event")

DEFAULT_CAPACITY: Final[int] = 5000

EventLevel = Literal["info", "warning", "error"]

_LOG_LEVELS: Final[Mapping[str, int]] = MappingProxyType(
    {"info": logging.INFO, "warning": logging.WARNING, "error": logging.ERROR}
)
_EMPTY: Final[Mapping[str, Any]] = MappingProxyType({})


@dataclass(frozen=True, slots=True)
class Event:
    """One event (core.md 8; the API's ``Event``)."""

    seq: int  # 1, 2, 3 ... per server instance, no gaps
    t_ns: int  # time.perf_counter_ns() when published
    utc: datetime  # wall-clock label
    robot_id: str | None
    level: EventLevel
    kind: str
    message: str  # plain ASCII words
    data: Mapping[str, Any]  # immutable: nested mappings are read-only, sequences are tuples


def _freeze(value: Any) -> Any:
    """A read-only copy of a plain value: mappings become read-only, sequences tuples."""
    if isinstance(value, Mapping):
        return MappingProxyType({str(key): _freeze(item) for key, item in value.items()})
    if isinstance(value, (list, tuple)):
        return tuple(_freeze(item) for item in value)
    return value


def _thaw(value: Any) -> Any:
    """A plain ``dict``/``list`` copy of a frozen value, for the log record."""
    if isinstance(value, Mapping):
        return {key: _thaw(item) for key, item in value.items()}
    if isinstance(value, tuple):
        return [_thaw(item) for item in value]
    return value


def _ascii(text: str) -> str:
    """Replace every character outside printable ASCII by ``?``."""
    if text.isascii() and text.isprintable():
        return text
    return "".join(char if " " <= char <= "~" else "?" for char in text)


class EventBus:
    """A bounded ring of the newest events, shared by every thread of the server."""

    def __init__(self, capacity: int = DEFAULT_CAPACITY) -> None:
        """Create an empty ring holding at most ``capacity`` events."""
        if capacity < 1:
            raise ValueError("The event ring needs room for at least one event.")
        self._capacity = capacity
        self._lock = threading.Lock()
        self._ring: deque[Event] = deque(maxlen=capacity)
        self._last_seq = 0

    @property
    def capacity(self) -> int:
        """How many events the ring holds."""
        return self._capacity

    def publish(
        self,
        *,
        kind: str,
        message: str,
        robot_id: str | None = None,
        level: EventLevel = "info",
        data: Mapping[str, Any] | None = None,
    ) -> int:
        """Append one event and return its ``seq``."""
        log_level = _LOG_LEVELS.get(level)
        if log_level is None:
            raise ValueError(f"Unknown event level {level!r}.")
        frozen = _EMPTY if not data else _freeze(data)
        text = _ascii(message)
        t_ns = time.perf_counter_ns()
        utc = datetime.now(UTC)
        with self._lock:
            seq = self._last_seq + 1
            event = Event(
                seq=seq,
                t_ns=t_ns,
                utc=utc,
                robot_id=robot_id,
                level=level,
                kind=kind,
                message=text,
                data=frozen,
            )
            self._ring.append(event)
            self._last_seq = seq
        _log.log(
            log_level,
            "%s: %s",
            kind,
            text,
            extra={"robot_id": robot_id, "data": _thaw(frozen), "event_seq": seq},
        )
        return seq

    def since(self, after_seq: int, *, limit: int = 1000) -> tuple[tuple[Event, ...], bool]:
        """The events after ``after_seq``, oldest first, at most ``limit`` of them.

        The flag is true when event ``after_seq + 1`` has already left the ring, so the caller
        cannot continue its history without a gap; the events returned then start at the oldest
        still held.
        """
        if limit < 1:
            return (), self._overflowed(after_seq)
        with self._lock:
            ring = self._ring
            if not ring:
                return (), after_seq + 1 < self._last_seq + 1 and after_seq < self._last_seq
            first = ring[0].seq
            overflowed = after_seq + 1 < first
            start = max(after_seq + 1, first)
            if start > self._last_seq:
                return (), overflowed
            index = start - first
            selected: Sequence[Event] = [ring[i] for i in range(index, min(len(ring), index + limit))]
        return tuple(selected), overflowed

    def _overflowed(self, after_seq: int) -> bool:
        with self._lock:
            return after_seq + 1 < self._first_seq_locked()

    def _first_seq_locked(self) -> int:
        return self._ring[0].seq if self._ring else self._last_seq + 1

    @property
    def last_seq(self) -> int:
        """The ``seq`` of the newest event; 0 before the first."""
        return self._last_seq

    @property
    def first_seq(self) -> int:
        """The ``seq`` of the oldest event still held; ``last_seq + 1`` while the ring is empty."""
        with self._lock:
            return self._first_seq_locked()
