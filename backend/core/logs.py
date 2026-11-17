"""Structured, rotating server logs (core.md 11).

Loggers hand records to a bounded queue; one listener thread formats and writes them, so a
control thread that logs does no formatting and no I/O: it only takes a timestamp and appends the
record to the queue. If the queue is full the record is dropped (and counted) rather than waited
for.
"""

from __future__ import annotations

import json
import logging
import logging.handlers
import queue
import time
from collections.abc import Callable, Mapping
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Final

__all__ = [
    "LOG_BACKUP_COUNT",
    "LOG_FILE_NAME",
    "LOG_MAX_BYTES",
    "JsonLinesFormatter",
    "configure_logging",
]

LOG_FILE_NAME: Final[str] = "server.jsonl"
LOG_MAX_BYTES: Final[int] = 10 * 1024 * 1024
LOG_BACKUP_COUNT: Final[int] = 5
_QUEUE_SIZE: Final[int] = 20000
_LEVELS: Final[Mapping[str, int]] = {
    "debug": logging.DEBUG,
    "info": logging.INFO,
    "warning": logging.WARNING,
}
_UVICORN_LOGGERS: Final[tuple[str, ...]] = ("uvicorn", "uvicorn.error", "uvicorn.access")


def _plain(value: Any) -> Any:
    """``json.dumps`` default: mappings, sequences, enums and anything else as plain values."""
    if isinstance(value, Mapping):
        return dict(value)
    if isinstance(value, (set, frozenset)):
        return sorted(value, key=str)
    if isinstance(value, (tuple, list)):
        return list(value)
    if isinstance(value, bytes | bytearray):
        return bytes(value).hex()
    enum_value = getattr(value, "value", None)
    if enum_value is not None and not callable(enum_value):
        return enum_value
    return str(value)


class JsonLinesFormatter(logging.Formatter):
    """One JSON object per record (core.md 11), ASCII only."""

    def format(self, record: logging.LogRecord) -> str:
        moment = datetime.fromtimestamp(record.created, UTC)
        line: dict[str, Any] = {
            "ts": moment.strftime("%Y-%m-%dT%H:%M:%S.") + f"{moment.microsecond // 1000:03d}Z",
            "t_ns": getattr(record, "t_ns_since_start", 0),
            "level": record.levelname,
            "logger": record.name,
            "thread": record.threadName,
            "msg": record.getMessage(),
        }
        robot_id = getattr(record, "robot_id", None)
        if robot_id is not None:
            line["robot_id"] = robot_id
        data = getattr(record, "data", None)
        if data is not None:
            line["data"] = data
        if record.exc_info:
            line["exc"] = self.formatException(record.exc_info)
        return json.dumps(line, ensure_ascii=True, default=_plain, separators=(",", ":"))


class _ConsoleFormatter(logging.Formatter):
    """``HH:MM:SS LEVEL logger: message``, non-ASCII characters replaced by ``?``."""

    def __init__(self) -> None:
        super().__init__("%(asctime)s %(levelname)s %(name)s: %(message)s", datefmt="%H:%M:%S")

    def format(self, record: logging.LogRecord) -> str:
        return super().format(record).encode("ascii", "replace").decode("ascii")


class _LfRotatingFileHandler(logging.handlers.RotatingFileHandler):
    """A rotating file handler whose lines end in ``\\n`` on Windows as well."""

    def _open(self) -> Any:
        return Path(self.baseFilename).open(self.mode, encoding=self.encoding, newline="\n")


class _NonFormattingQueueHandler(logging.handlers.QueueHandler):
    """Queues the record untouched: no formatting, no I/O on the calling thread."""

    def __init__(self, log_queue: queue.Queue[logging.LogRecord], start_ns: int) -> None:
        super().__init__(log_queue)
        self._start_ns = start_ns
        self.dropped_records = 0

    def prepare(self, record: logging.LogRecord) -> logging.LogRecord:
        record.t_ns_since_start = time.perf_counter_ns() - self._start_ns
        return record

    def enqueue(self, record: logging.LogRecord) -> None:
        try:
            self.queue.put_nowait(record)
        except queue.Full:
            self.dropped_records += 1


def configure_logging(data_dir: Path, *, console_level: str) -> Callable[[], None]:
    """Install the server's logging; returns the function that flushes and stops it.

    ``console_level`` is ``debug``, ``info`` or ``warning``. The file ``logs/server.jsonl`` gets
    ``DEBUG`` for ``cr3.*`` and ``INFO`` for everything else. The uvicorn loggers share the
    handlers and its access log is off.
    """
    level = _LEVELS.get(console_level.lower())
    if level is None:
        raise ValueError(
            f"The console log level must be debug, info or warning, not {console_level!r}."
        )
    log_dir = Path(data_dir) / "logs"
    log_dir.mkdir(parents=True, exist_ok=True)

    file_handler = _LfRotatingFileHandler(
        log_dir / LOG_FILE_NAME,
        maxBytes=LOG_MAX_BYTES,
        backupCount=LOG_BACKUP_COUNT,
        encoding="utf-8",
    )
    file_handler.setFormatter(JsonLinesFormatter())
    console_handler = logging.StreamHandler()
    console_handler.setLevel(level)
    console_handler.setFormatter(_ConsoleFormatter())

    log_queue: queue.Queue[logging.LogRecord] = queue.Queue(maxsize=_QUEUE_SIZE)
    queue_handler = _NonFormattingQueueHandler(log_queue, time.perf_counter_ns())
    listener = logging.handlers.QueueListener(
        log_queue, file_handler, console_handler, respect_handler_level=True
    )

    root = logging.getLogger()
    cr3 = logging.getLogger("cr3")
    previous = (root.level, cr3.level, list(root.handlers))
    root.handlers = [queue_handler]
    root.setLevel(logging.INFO)
    cr3.setLevel(logging.DEBUG)
    uvicorn_state: dict[str, tuple[list[logging.Handler], bool, bool]] = {}
    for name in _UVICORN_LOGGERS:
        logger = logging.getLogger(name)
        uvicorn_state[name] = (list(logger.handlers), logger.propagate, logger.disabled)
        logger.handlers = []
        logger.propagate = True
    logging.getLogger("uvicorn.access").disabled = True
    listener.start()

    def stop() -> None:
        """Flush the queue, stop the listener thread and close the files."""
        if root.handlers == [queue_handler]:
            root.handlers = previous[2]
        root.setLevel(previous[0])
        cr3.setLevel(previous[1])
        for name, (handlers, propagate, disabled) in uvicorn_state.items():
            logger = logging.getLogger(name)
            logger.handlers = handlers
            logger.propagate = propagate
            logger.disabled = disabled
        listener.stop()
        file_handler.close()
        console_handler.close()

    return stop
