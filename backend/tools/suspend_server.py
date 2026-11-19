"""Freeze the running dashboard server for seconds: ``python -m backend.tools.suspend_server``.

Specified in ``docs/architecture/tools.md`` section 10 (BOARD.md rulings 102 and 106). The tool
sends nothing to the robot and opens no connection to it; it stops and continues one process of
this PC, the server's, and always lets it run again.
"""

import argparse
import sys
import time
from collections.abc import Sequence
from pathlib import Path
from typing import Final

from backend.core.platform_support import resume_process, suspend_process
from backend.tools._common import (
    EXIT_FAILED,
    EXIT_INTERRUPTED,
    EXIT_OK,
    Runner,
    check_python,
    guard,
    say,
    server_running,
)
from backend.tools._robots import load_tool_config

__all__ = ["main"]

_AFTER_MAX_S: Final = 60.0
_FOR_MIN_S: Final = 0.5
_FOR_MAX_S: Final = 10.0
_SLEEP_STEP_S: Final = 0.01


def _ranged(low: float, high: float):  # noqa: ANN202 - an argparse ``type`` callable
    def parse(text: str) -> float:
        try:
            value = float(text)
        except ValueError:
            raise argparse.ArgumentTypeError(f"{text!r} is not a number") from None
        if not low <= value <= high:  # also False for nan
            raise argparse.ArgumentTypeError(f"must be from {low:g} to {high:g}")
        return value

    return parse


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="suspend_server",
        description="Freeze the running dashboard server for a few seconds, then let it run again.",
    )
    parser.add_argument(
        "--after",
        type=_ranged(0.0, _AFTER_MAX_S),
        required=True,
        metavar="SECONDS",
        help="seconds to wait before the freeze (0 to 60)",
    )
    parser.add_argument(
        "--for",
        dest="freeze_s",
        type=_ranged(_FOR_MIN_S, _FOR_MAX_S),
        required=True,
        metavar="SECONDS",
        help="seconds the server stays frozen (0.5 to 10)",
    )
    parser.add_argument("--config", type=Path, default=None, help="path of config.yaml")
    return parser


def _sleep_until(deadline_s: float) -> None:
    while (left_s := deadline_s - time.perf_counter()) > 0:
        time.sleep(min(left_s, _SLEEP_STEP_S))


def _fmt(seconds: float) -> str:
    return f"{seconds:g}"


def _release(pid: int) -> bool:
    """Let the process run again; say so in one line if that fails. True when it runs."""
    try:
        resume_process(pid)
    except OSError as exc:
        say(
            f"The server process (pid {pid}) could not be let run again: {exc.strerror or exc}. "
            "Close the dashboard's window and start it again."
        )
        return False
    return True


def _suspend_server(argv: Sequence[str] | None) -> int:
    wrong = check_python()
    if wrong is not None:
        return wrong
    options = _parser().parse_args(list(sys.argv[1:] if argv is None else argv))
    loaded = load_tool_config(options.config)
    if isinstance(loaded, int):
        return loaded
    _config, data_dir = loaded
    info = server_running(data_dir)
    if info is None:
        say("No dashboard server is running. Start the dashboard first.")
        return EXIT_FAILED
    pid = int(info.pid)
    if pid <= 0:
        # The lock is held, but the file that names its holder cannot be used.
        say(
            "The server process cannot be frozen: its process id is not known "
            "(data/state/server.json cannot be read). Nothing was changed."
        )
        return EXIT_FAILED
    say(
        f"Freezing the dashboard server (pid {pid}) in {_fmt(options.after)} s "
        f"for {_fmt(options.freeze_s)} s. Ctrl+C cancels."
    )
    try:
        _sleep_until(time.perf_counter() + options.after)
    except KeyboardInterrupt:
        say("Interrupted. Nothing was changed.")
        return EXIT_INTERRUPTED
    frozen_at_s = time.perf_counter()
    interrupted = False
    try:
        try:
            suspend_process(pid)
        except OSError as exc:
            say(
                f"The server process (pid {pid}) cannot be frozen: {exc.strerror or exc}. "
                "Nothing was changed."
            )
            return EXIT_FAILED
        frozen_at_s = time.perf_counter()
        say("FROZEN")
        _sleep_until(frozen_at_s + options.freeze_s)
    except KeyboardInterrupt:
        interrupted = True
    except BaseException:
        # Any other error after the freeze: let the process run, then let the error be reported.
        _release(pid)
        raise
    if not _release(pid):
        return EXIT_FAILED
    say(f"RUNNING AGAIN after {time.perf_counter() - frozen_at_s:.2f} s")
    if interrupted:
        say("Interrupted.")
        return EXIT_INTERRUPTED
    return EXIT_OK


def main(argv: Sequence[str] | None = None, *, run: Runner | None = None) -> int:
    """Run the tool and return its exit code (``tools.md`` 1 and 10). ``run`` is unused: this
    tool starts no other program."""
    del run
    return guard("suspend_server", lambda: _suspend_server(argv))


if __name__ == "__main__":
    raise SystemExit(main())
