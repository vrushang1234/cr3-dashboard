"""The Phase 0 preflight tool: ``python -m backend.tools.preflight``.

It only reads. It connects to the robot's dashboard and feedback ports, runs the checks of
docs/architecture/preflight.md, prints a summary and writes one diagnostics zip for the operator
to upload by hand. Standard library and ``backend.robot`` only.
"""

import argparse
import io
import ipaddress
import logging
import math
import os
import platform
import re
import sys
import time
import traceback
from collections.abc import Sequence
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Final, TextIO

import backend
from backend import __version__
from backend.tools.preflight_checks import Options, Preflight
from backend.tools.preflight_report import (
    CHECKS,
    CheckResult,
    ascii_safe,
    dumps_json,
    render_summary,
    report_json,
    write_zip,
)

__all__ = ["main"]

_log = logging.getLogger("cr3.tools.preflight")

EXIT_OK: Final[int] = 0
EXIT_FAILED: Final[int] = 1
EXIT_WRONG_PYTHON: Final[int] = 3
EXIT_NOT_WRITTEN: Final[int] = 4
EXIT_ROBOT_HELD: Final[int] = 5
EXIT_INTERNAL: Final[int] = 70
EXIT_INTERRUPTED: Final[int] = 130
REQUIRED_PYTHON: Final[tuple[int, int]] = (3, 14)

# The ``details`` keys of preflight.md section 8; a key that could not be filled is null.
DETAIL_KEYS: Final[dict[str, tuple[str, ...]]] = {
    "C03": ("robot_mode",),
    "C05": (
        "bytes_received",
        "chunks",
        "packets_valid",
        "bytes_discarded_before_first_packet",
        "bytes_discarded_later",
        "resync_events",
        "host_rate_hz",
        "controller_delta_ms",
        "host_gap_ms_max",
        "clock_drift_ms",
    ),
    "C06": ("robot_type", "expected"),
    "C07": ("packet", "status_bytes_hex", "moving"),
    "C08": (
        "moving",
        "get_angle",
        "packet_joints",
        "joint_error_deg",
        "get_pose",
        "packet_pose",
        "position_error_mm",
        "angle_error_deg",
    ),
    "C09": ("controller", "servo", "error_status"),
    "C10": ("second_connected", "second_answered", "first_answered_after", "reconnected"),
    "C11": ("first_packets", "second_packets", "second_connected"),
    "C12": (
        "q0",
        "reported_pose",
        "user_index",
        "tool_index",
        "fk_position_error_mm",
        "fk_angle_error_deg",
        "ik_joint_error_deg",
        "neighbours",
        "neighbours_skipped",
        "commands_sent",
        "fk_ms",
        "ik_ms",
        "mode_before",
        "mode_after",
        "alarms_before",
        "alarms_after",
        "stopped_early",
    ),
    "C13": ("reported_angles", "reported_quaternion", "error_xyz_fixed", "error_zyx_fixed"),
    "C14": ("baud_rate", "parity", "stop_bits"),
}

REPOSITORY_ROOT: Final[Path] = Path(backend.__file__).resolve().parent.parent
_LABEL: Final[re.Pattern[str]] = re.compile(r"[A-Za-z0-9_-]{1,32}")


def _label(text: str) -> str:
    """argparse type: letters, digits, '-' and '_' only, at most 32 characters."""
    if _LABEL.fullmatch(text) is None:
        raise argparse.ArgumentTypeError(
            "use letters, digits, '-' and '_' only, at most 32 characters"
        )
    return text


def _capture_seconds(text: str) -> float:
    """argparse type: seconds from 0.5 to 30."""
    try:
        value = float(text)
    except ValueError:
        raise argparse.ArgumentTypeError("must be a number of seconds") from None
    if not math.isfinite(value) or not 0.5 <= value <= 30.0:
        raise argparse.ArgumentTypeError("must be from 0.5 to 30 seconds")
    return value


def _is_loopback(host: str) -> bool:
    """True for ``localhost`` and any address in ``127.0.0.0/8`` or ``::1``: a fake robot."""
    name = host.strip().strip("[]")
    if name.lower() == "localhost":
        return True
    try:
        return ipaddress.ip_address(name).is_loopback
    except ValueError:
        return False


def _take_robot_lock(console: _Console) -> tuple[Any, int | None]:
    """Take the robot lock (session.md 3) without waiting.

    Returns ``(lock, None)`` with the lock held, or ``(None, 5)`` after the refusal was said.
    The imports are late so that the Python version check runs first on an older interpreter.
    The lock is the one the server and ``reset_check`` take: the same file, the same override.
    """
    from backend.core.platform_support import FileLock, user_state_dir  # noqa: PLC0415
    from backend.session.instance_lock import ROBOT_LOCK_ENV, running_server  # noqa: PLC0415

    override = os.environ.get(ROBOT_LOCK_ENV)
    path = Path(override) if override else user_state_dir() / "cr3-dashboard" / "robot.lock"
    lock = FileLock(path)
    if lock.acquire():
        return lock, None
    # Best effort: server.json of this checkout names the holder if it is a server of this
    # checkout; otherwise the holder is unknown (pid 0, port 0, as the other tools say).
    info = running_server(REPOSITORY_ROOT / "data")
    pid = info.pid if info is not None else 0
    port = info.port if info is not None else 0
    console.line(f"Another dashboard server is already running (process {pid}, port {port}).")
    console.line("Stop the dashboard first. The preflight did not connect to the robot.")
    return None, EXIT_ROBOT_HELD


def _port(text: str) -> int:
    """argparse type: a TCP port from 1 to 65535."""
    try:
        value = int(text)
    except ValueError:
        raise argparse.ArgumentTypeError("must be a port number") from None
    if not 1 <= value <= 65535:
        raise argparse.ArgumentTypeError("must be from 1 to 65535")
    return value


def _parser() -> argparse.ArgumentParser:
    """The command-line parser of preflight.md section 2."""
    parser = argparse.ArgumentParser(
        prog="python -m backend.tools.preflight",
        description="Read-only checks of a Dobot CR3 before the dashboard is used with it.",
    )
    parser.add_argument("--host", default="192.168.5.11", help="robot address")
    parser.add_argument("--dashboard-port", type=_port, default=29999, metavar="N")
    parser.add_argument("--feedback-port", type=_port, default=30004, metavar="N")
    parser.add_argument(
        "--capture-seconds",
        type=_capture_seconds,
        default=3.0,
        metavar="S",
        help="how long to record feedback, 0.5 to 30",
    )
    parser.add_argument(
        "--expect-robot-type",
        type=int,
        default=3,
        metavar="N",
        help="robot type the feedback must report (3 is a CR3)",
    )
    parser.add_argument(
        "--out",
        type=Path,
        default=None,
        metavar="DIR",
        help="where to write the diagnostics file (default: data/diagnostics)",
    )
    parser.add_argument(
        "--label", type=_label, default="robot", help="short name used in the file name"
    )
    parser.add_argument(
        "--no-notes", action="store_true", help="do not ask the operator questions at the end"
    )
    parser.add_argument("--skip-kinematics", action="store_true", help="do not run check C12")
    parser.add_argument(
        "--skip-multi-connection", action="store_true", help="do not run checks C10 and C11"
    )
    return parser


class _Console:
    """ASCII-only writer for standard output."""

    def __init__(self, stream: TextIO) -> None:
        self._stream = stream

    def line(self, text: str = "") -> None:
        """Write one line, replacing every non-ASCII character with '?'."""
        self._stream.write(ascii_safe(text) + "\n")
        self._stream.flush()


def _python_version_text() -> str:
    """The running Python version as ``major.minor.micro``."""
    return ".".join(str(part) for part in tuple(sys.version_info)[:3])


def main(argv: Sequence[str] | None = None) -> int:
    """Run the preflight and return its exit code (preflight.md section 2)."""
    stdout = sys.stdout
    console = _Console(stdout)
    if tuple(sys.version_info)[:2] != REQUIRED_PYTHON:
        console.line(f"This tool needs Python 3.14. Found {_python_version_text()}.")
        return EXIT_WRONG_PYTHON

    parser = _parser()
    arguments = parser.parse_args(list(sys.argv[1:] if argv is None else argv))

    t0_ns = time.perf_counter_ns()
    started = datetime.now(UTC)
    if 30003 in (arguments.dashboard_port, arguments.feedback_port):
        parser.error("port 30003 (the motion port) may not be used")
    if arguments.dashboard_port == arguments.feedback_port:
        parser.error("--dashboard-port and --feedback-port must differ")
    robot_lock: Any = None
    if not _is_loopback(arguments.host):
        try:
            robot_lock, refused = _take_robot_lock(console)
        except KeyboardInterrupt:
            console.line("Interrupted. No diagnostics file was written.")
            return EXIT_INTERRUPTED
        except Exception:  # noqa: BLE001 - exit code 70, no traceback on the console
            _log.exception("internal error taking the robot lock")
            console.line("The preflight stopped because of an internal error.")
            return EXIT_INTERNAL
        if refused is not None:
            return refused
    try:
        return _main_locked(arguments, t0_ns, started, console)
    finally:
        if robot_lock is not None:
            robot_lock.release()


def _main_locked(
    arguments: argparse.Namespace, t0_ns: int, started: datetime, console: _Console
) -> int:
    """Everything that opens a socket; the caller holds the robot lock until this returns."""
    out_dir = (
        arguments.out if arguments.out is not None else REPOSITORY_ROOT / "data" / "diagnostics"
    )
    options = Options(
        host=arguments.host,
        dashboard_port=arguments.dashboard_port,
        feedback_port=arguments.feedback_port,
        capture_s=arguments.capture_seconds,
        expect_robot_type=arguments.expect_robot_type,
        out_dir=Path(out_dir),
        label=arguments.label,
        notes=not arguments.no_notes,
        skip_kinematics=arguments.skip_kinematics,
        skip_multi_connection=arguments.skip_multi_connection,
    )

    log_buffer = io.StringIO()
    handler = logging.StreamHandler(log_buffer)
    handler.setLevel(logging.DEBUG)
    formatter = logging.Formatter("%(asctime)s.%(msecs)03dZ %(levelname)s %(name)s: %(message)s")
    formatter.converter = time.gmtime
    formatter.default_time_format = "%Y-%m-%dT%H:%M:%S"
    formatter.default_msec_format = None
    handler.setFormatter(formatter)
    root_logger = logging.getLogger("cr3")
    previous_level = root_logger.level
    root_logger.addHandler(handler)
    root_logger.setLevel(logging.DEBUG)
    try:
        return _run(options, t0_ns, started, console, log_buffer)
    except KeyboardInterrupt:
        console.line("Interrupted. No diagnostics file was written.")
        return EXIT_INTERRUPTED
    except Exception:  # noqa: BLE001 - logged with its traceback; exit code 70
        _log.exception("internal error outside the checks")
        console.line("The preflight stopped because of an internal error.")
        return EXIT_INTERNAL
    finally:
        root_logger.removeHandler(handler)
        root_logger.setLevel(previous_level)
        handler.close()


def _header(options: Options) -> list[str]:
    """The three header lines of the console layout."""
    return [
        f"cr3-dashboard preflight {__version__}",
        "This tool only reads. It never enables, moves or changes the robot.",
        (
            f"Target {options.host}  dashboard port {options.dashboard_port}  "
            f"feedback port {options.feedback_port}"
        ),
    ]


def _run(
    options: Options,
    t0_ns: int,
    started: datetime,
    console: _Console,
    log_buffer: io.StringIO,
) -> int:
    """Run the checks, write the zip, print the summary; return the exit code."""
    header = _header(options)
    for line in header:
        console.line(line)
    console.line()
    _log.info(
        "preflight %s started against %s (dashboard %d, feedback %d)",
        __version__,
        options.host,
        options.dashboard_port,
        options.feedback_port,
    )

    runner = Preflight(
        options, t0_ns=t0_ns, progress=console.line, stdin=sys.stdin, stdout=sys.stdout
    )
    internal_error: str | None = None
    try:
        runner.run()
    except KeyboardInterrupt:
        runner.close_all()
        console.line("Interrupted. No diagnostics file was written.")
        return EXIT_INTERRUPTED
    except Exception:  # noqa: BLE001 - logged and written to internal_error.txt; exit code 70
        _log.exception("internal error")
        runner.close_all()
        internal_error = traceback.format_exc()

    results = _all_results(runner.results)
    decision_32 = runner.decision_32()
    file_name = f"preflight-{started.strftime('%Y%m%dT%H%M%SZ')}-{options.label}.zip"
    try:
        final_path = (options.out_dir / file_name).resolve()
    except OSError:
        final_path = options.out_dir / file_name
    verdict_failed = any(result.status == "FAIL" for result in results)
    exit_code = EXIT_FAILED if verdict_failed else EXIT_OK
    if internal_error is not None:
        exit_code = EXIT_INTERNAL

    def summary(diagnostics_line: str, upload_line: str | None) -> list[str]:
        return render_summary(header, results, decision_32, diagnostics_line, upload_line)

    report_lines = summary(
        f"Diagnostics file: {final_path}", "Please upload this file so the results can be reviewed."
    )
    duration_s = (time.perf_counter_ns() - t0_ns) / 1e9
    report = report_json(
        version=__version__,
        started_utc=started.strftime("%Y-%m-%dT%H:%M:%SZ"),
        duration_s=round(duration_s, 3),
        python=platform.python_version(),
        platform_text=platform.platform(),
        target={
            "host": options.host,
            "dashboard_port": options.dashboard_port,
            "feedback_port": options.feedback_port,
            "label": options.label,
        },
        options={
            "capture_seconds": options.capture_s,
            "expect_robot_type": options.expect_robot_type,
            "notes": options.notes,
            "skip_kinematics": options.skip_kinematics,
            "skip_multi_connection": options.skip_multi_connection,
        },
        results=results,
        exit_code=exit_code,
        decision_32=decision_32,
        notes=runner.notes,
    )
    _log.info("preflight finished: exit code %d", exit_code)
    members = _members(runner, report, report_lines, log_buffer, internal_error)

    try:
        written = write_zip(options.out_dir, file_name, members)
    except OSError as exc:
        _log.warning("diagnostics file not written: %s", exc)
        if internal_error is not None:
            console.line(
                "The preflight stopped because of an internal error, and the diagnostics file "
                "could not be written."
            )
            return EXIT_INTERNAL
        reason = exc.strerror or str(exc)
        console.line()
        for line in summary(
            f"Diagnostics file: could not be written to {options.out_dir} ({reason}).", None
        )[len(header) + 1 :]:
            console.line(line)
        return EXIT_NOT_WRITTEN

    if internal_error is not None:
        console.line(
            "The preflight stopped because of an internal error. Details are in the diagnostics "
            f"file: {written}"
        )
        return EXIT_INTERNAL

    console.line()
    for line in summary(
        f"Diagnostics file: {written}", "Please upload this file so the results can be reviewed."
    )[len(header) + 1 :]:
        console.line(line)
    return exit_code


def _all_results(results: dict[str, CheckResult]) -> list[CheckResult]:
    """All fifteen checks in id order; checks that never ran (internal error) are skipped."""
    complete: list[CheckResult] = []
    for check_id, name, title in CHECKS:
        result = results.get(check_id)
        if result is None:
            result = CheckResult(check_id=check_id, name=name, title=title)
            result.add("skipped.internal_error", "SKIP", "Skipped because of an internal error.")
        for key in DETAIL_KEYS.get(check_id, ()):
            result.details.setdefault(key, None)
        complete.append(result)
    return complete


def _members(
    runner: Preflight,
    report: dict[str, Any],
    report_lines: list[str],
    log_buffer: io.StringIO,
    internal_error: str | None,
) -> list[tuple[str, bytes]]:
    """The members of the diagnostics zip (preflight.md section 8)."""
    transcript = "".join(dumps_json(record) + "\n" for record in runner.transcript)
    chunks = {"format_version": 1, "chunks": runner.feedback_chunks}
    members = [
        ("report.txt", ("\n".join(report_lines) + "\n").encode("utf-8")),
        ("report.json", (dumps_json(report, indent=2) + "\n").encode("utf-8")),
        ("feedback_raw.bin", bytes(runner.feedback_raw)),
        ("feedback_chunks.json", (dumps_json(chunks) + "\n").encode("utf-8")),
        ("transcript.jsonl", transcript.encode("utf-8")),
        ("preflight.log", log_buffer.getvalue().encode("utf-8")),
    ]
    if internal_error is not None:
        members.append(("internal_error.txt", internal_error.encode("utf-8")))
    return members


if __name__ == "__main__":
    raise SystemExit(main())
