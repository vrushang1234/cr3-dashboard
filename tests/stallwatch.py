"""A record of the moments this test process stood still, attached to every failing test.

Many tests run a fake robot, a core and a motion loop as threads of the pytest process and expect
them to keep real time: feedback every 8 ms, a motion command every 30 ms. Anything that stops the
whole process for tens of milliseconds (a full garbage collection, a long call that keeps the
interpreter lock, the machine being busy) looks to the product like a robot that went silent, and
it rightly reports a fault. Such a failure cannot be told from a real defect by its message alone.

So the process watches itself: a thread sleeps 5 ms at a time and notes every time it woke more
than 40 ms late, and a collector callback notes every collection longer than 20 ms. When a test
fails, what was noted during that test is added to its report (`tests/conftest.py`). A failure
with a stall beside it is the environment; a failure with "none" is not, and must be investigated.

The same report carries what else a failure needs to be read from the one file the owner uploads
from the bench PC (`docs/tasks/M7-hardening.md` 11.2 row 3 and 11.3): the tails of the logs of the
processes the test started and the record of every fake robot it used. Everything attached is
scrubbed by `scrub` first: paths are relative to the checkout or start with `~`, and the user's
name, the PC's name and every address but 127.0.0.1 are replaced.
"""

from __future__ import annotations

import contextlib
import gc
import os
import re
import socket
import threading
import time
from collections import deque
from collections.abc import Callable, Iterable
from pathlib import Path
from typing import Any, Final

STALL_MS: Final = 40.0
GC_PAUSE_MS: Final = 20.0
_SLEEP_S: Final = 0.005

# (perf_counter_ns at the end of the event, duration in ms, what)
_events: deque[tuple[int, float, str]] = deque(maxlen=2000)
# the watch's own state: when the running collection began, and whether the watch has started
_state: Final[dict[str, int]] = {"gc_start_ns": 0, "started": 0}


def _on_gc(phase: str, info: dict[str, Any]) -> None:
    if phase == "start":
        _state["gc_start_ns"] = time.perf_counter_ns()
        return
    now_ns = time.perf_counter_ns()
    pause_ms = (now_ns - _state["gc_start_ns"]) / 1e6
    if pause_ms > GC_PAUSE_MS:
        _events.append((now_ns, pause_ms, f"garbage collection, generation {info['generation']}"))


# The watcher's own sleep, bound when this module is imported: a test that replaces `time.sleep`
# (to prove that a tick never sleeps, say) must not reach the instrument that watches the tests.
# One such test did, in a gate run: the watcher raised that test's AssertionError, the test failed
# for a call its tick never made, and the watcher was dead for the rest of that worker's tests.
_sleep = time.sleep


def _watch() -> None:
    last_ns = time.perf_counter_ns()
    while True:
        _sleep(_SLEEP_S)
        now_ns = time.perf_counter_ns()
        late_ms = (now_ns - last_ns) / 1e6 - _SLEEP_S * 1e3
        if late_ms > STALL_MS:
            _events.append((now_ns, late_ms, "every thread of the process stood still"))
        last_ns = now_ns


def start() -> None:
    """Start watching (once per process)."""
    if _state["started"]:
        return
    _state["started"] = 1
    gc.callbacks.append(_on_gc)
    threading.Thread(target=_watch, name="test-stall-watch", daemon=True).start()


def report_since(start_ns: int) -> str:
    """What was noted since `start_ns`, one line per event, or a line saying there was nothing."""
    lines = [
        f"+{(end_ns - start_ns) / 1e9:7.3f} s  {duration_ms:6.1f} ms  {what}"
        for end_ns, duration_ms, what in list(_events)
        if end_ns >= start_ns
    ]
    if not lines:
        return (
            f"none: no stall over {STALL_MS:.0f} ms and no collection over {GC_PAUSE_MS:.0f} ms. "
            "This failure is not explained by the test process standing still."
        )
    return "\n".join(lines)


# -- what else a failing test attaches ---------------------------------------------------------

LOG_TAIL_LINES: Final = 200  # the last lines of each log file
RECORD_ENTRIES: Final = 100  # the last commands of each fake robot
MAX_LOG_FILES: Final = 4  # newest first
MAX_FILE_CHARS: Final = 8_000  # of the tail of one log file
MAX_RECORD_CHARS: Final = 12_000  # of one fake robot's record
MAX_LINE_CHARS: Final = 300
_ROOT: Final = Path(__file__).resolve().parents[1]
_LOG_NAMES: Final = ("*.out", "*.err", "*.log", "server.jsonl")
_SCAN_LIMIT: Final = 3000  # directory entries looked at in one test's folder
_NOT_NAMES: Final = frozenset({"localhost", "root", "user", "users", "admin", "runner"})

# What a test asks to attach: a heading and a function that makes its text when the test fails.
Supplier = Callable[[], str]
Attachment = tuple[str, Supplier]


def _path_forms(path: Path) -> list[str]:
    text = str(path)
    forms = {text, path.as_posix(), text.replace("\\", "\\\\")}
    return sorted((f for f in forms if len(f) > 3), key=len, reverse=True)


def _scrub_rules() -> list[tuple[re.Pattern[str], str]]:
    rules: list[tuple[re.Pattern[str], str]] = []
    rules.extend(
        (re.compile(re.escape(form) + r"[/\\]*", re.IGNORECASE), "") for form in _path_forms(_ROOT)
    )
    rules.extend(
        (re.compile(re.escape(form), re.IGNORECASE), "~") for form in _path_forms(Path.home())
    )
    names = {os.environ.get("USER", ""), os.environ.get("USERNAME", ""), Path.home().name}
    with contextlib.suppress(OSError):  # no terminal
        names.add(os.getlogin())
    names.add(socket.gethostname().split(".")[0])
    rules.extend(
        (re.compile(re.escape(name), re.IGNORECASE), "<name>")
        for name in sorted(names, key=len, reverse=True)
        if len(name) >= 3 and name.lower() not in _NOT_NAMES
    )
    octet = r"(?:25[0-5]|2[0-4]\d|1?\d?\d)"
    rules.append(
        (
            re.compile(
                r"(?<![\d.])(?!127\.0\.0\.1(?![\d.]))(?!0\.0\.0\.0(?![\d.]))"
                rf"{octet}(?:\.{octet}){{3}}(?![\d.])"
            ),
            "<ip>",
        )
    )
    return rules


_rules: list[tuple[re.Pattern[str], str]] = []


def scrub(text: str) -> str:
    """`text` without the checkout's and the home folder's paths, the user's and the PC's name,
    and any address but 127.0.0.1 (the report is uploaded by hand to cloud storage)."""
    if not _rules:
        _rules.extend(_scrub_rules())
    for pattern, replacement in _rules:
        text = pattern.sub(replacement, text)
    return text


def tail_of_file(path: Path, lines: int = LOG_TAIL_LINES, max_chars: int = MAX_FILE_CHARS) -> str:
    """The last `lines` lines of a text file, each cut at `MAX_LINE_CHARS`, at most `max_chars`."""
    try:
        with path.open("rb") as handle:
            handle.seek(0, os.SEEK_END)
            size = handle.tell()
            handle.seek(max(0, size - 4 * max_chars))
            raw = handle.read()
    except OSError as exc:
        return f"(cannot be read: {exc.strerror or type(exc).__name__})"
    out = [
        line if len(line) <= MAX_LINE_CHARS else line[:MAX_LINE_CHARS] + " ..."
        for line in raw.decode("utf-8", "replace").splitlines()[-lines:]
    ]
    text = "\n".join(out)
    return text if len(text) <= max_chars else "... " + text[-max_chars:]


def _mtime(path: Path) -> float:
    try:
        return path.stat().st_mtime
    except OSError:
        return 0.0


def log_files(folder: Path) -> list[Path]:
    """Log files below `folder` (a test's own temporary folder), newest first, at most four."""
    found: list[Path] = []
    seen = 0
    for base, _dirs, names in os.walk(folder):
        for name in names:
            seen += 1
            if seen <= _SCAN_LIMIT and any(Path(name).match(p) for p in _LOG_NAMES):
                found.append(Path(base) / name)
    found.sort(key=_mtime, reverse=True)
    return found[:MAX_LOG_FILES]


def logs_text(folder: Path) -> str:
    """The tail of each log file below `folder`; empty when there is none."""
    parts = []
    for path in log_files(folder):
        try:
            label = path.relative_to(folder).as_posix()
        except ValueError:
            label = path.name
        parts.append(f"--- {label} (last {LOG_TAIL_LINES} lines)\n{tail_of_file(path)}")
    return "\n".join(parts)


def fake_record_text(robot: Any, start_ns: int, label: str = "fake robot") -> str:
    """One fake robot's state and its last `RECORD_ENTRIES` received commands, newest last."""
    try:
        snap = robot.snapshot()
        head = (
            f"{label}: powered={snap.powered} enabled={snap.enabled} dragging={snap.dragging} "
            f"mode={snap.robot_mode} open={dict(snap.connections_open)} "
            f"total={dict(snap.connections_total)} alarms={snap.controller_alarms}"
        )
        received = robot.received()
    except Exception as exc:  # noqa: BLE001 - an attachment must never hide the failure itself
        return f"{label}: its record cannot be read ({type(exc).__name__}: {exc})"
    rows = [
        f"+{(r.time_ns - start_ns) / 1e9:8.3f} s {r.port[0]}{r.connection_id} {r.text[:120]}"
        for r in received[-RECORD_ENTRIES:]
    ]
    text = "\n".join(
        [head, f"{len(received)} commands received in all; the last {len(rows)}:", *rows]
    )
    return text if len(text) <= MAX_RECORD_CHARS else "... " + text[-MAX_RECORD_CHARS:]


def sections_for(
    extra: Iterable[Attachment],
    folder: Path | None,
    robots: Iterable[Any],
    start_ns: int,
    test_name: str = "test",
) -> list[tuple[str, str]]:
    """The sections a failing test adds: the logs of its processes, the records of its fake
    robots, and what the test asked to attach. Each is scrubbed; one that fails says so."""
    made: list[Attachment] = []
    if folder is not None:
        made.append(("process logs of this test", lambda: logs_text(folder)))
        if os.environ.get(ATTACH_DIR_ENV):  # the larger tail goes to the zip, not the report
            for path in log_files(folder):
                save_attachment(f"{test_name}-{path.name}", tail_of_file(path, 2000, 200_000))
    for index, robot in enumerate(robots, start=1):
        made.append(
            (
                f"fake robot {index} record of this test",
                lambda robot=robot, index=index: fake_record_text(
                    robot, start_ns, f"fake robot {index}"
                ),
            )
        )
    made.extend(extra)
    out: list[tuple[str, str]] = []
    for heading, supplier in made:
        try:
            text = supplier()
        except Exception as exc:  # noqa: BLE001 - see fake_record_text
            text = f"(could not be made: {type(exc).__name__}: {exc})"
        if text:
            out.append((heading, scrub(text)))
    return out


ATTACH_DIR_ENV: Final = "CR3_REPORT_ATTACH_DIR"


def save_attachment(name: str, text: str) -> None:
    """Put `text` (scrubbed) in the folder the bench run's tool names, where it goes into the zip
    beside the report. Nothing is written when the variable is not set."""
    folder = os.environ.get(ATTACH_DIR_ENV)
    if not folder:
        return
    safe = re.sub(r"[^A-Za-z0-9._-]+", "_", name)[:100]
    target = Path(folder) / f"{safe}-{os.getpid()}.txt"
    with contextlib.suppress(OSError):
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(scrub(text), encoding="utf-8")
