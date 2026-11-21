"""Freeze the running dashboard server for seconds: ``python -m backend.tools.suspend_server``.

Specified in ``docs/architecture/tools.md`` section 10 (BOARD.md rulings 102 and 106). The tool
sends nothing to the robot and opens no connection to it; it stops and continues one process of
this PC, the server's, and always lets it run again.
"""

import argparse
import sys
import threading
import time
from collections.abc import Sequence
from pathlib import Path
from typing import Final

from backend.core.platform_support import (
    install_release_handlers,
    resume_process,
    suspend_process,
)
from backend.tools._common import (
    EXIT_FAILED,
    EXIT_INTERRUPTED,
    EXIT_OK,
    Runner,
    check_python,
    guard,
    health_instance_id,
    say,
    server_running,
)
from backend.tools._robots import load_tool_config

__all__ = ["main"]

_AFTER_MAX_S: Final = 60.0
_FOR_MIN_S: Final = 0.5
_FOR_MAX_S: Final = 4.0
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
        help="seconds the server stays frozen (0.5 to 4)",
    )
    parser.add_argument("--config", type=Path, default=None, help="path of config.yaml")
    return parser


def _sleep_until(deadline_s: float) -> None:
    while (left_s := deadline_s - time.perf_counter()) > 0:
        time.sleep(min(left_s, _SLEEP_STEP_S))


def _fmt(seconds: float) -> str:
    return f"{seconds:g}"


_HEALTH_TIMEOUT_S: Final = 2.0
_RETRY_EVERY_S: Final = 0.2
_RELEASE_GIVE_UP_S: Final = 3.0


class _Release:
    """The release of the frozen process, made by a thread of its own that never prints.

    The thread is started BEFORE the freeze with the absolute time of the release. It sleeps (in
    short slices, so that the time can be brought forward) and, once the main thread has said
    that the process is frozen, calls ``resume_process``; if that fails it tries again every
    0.2 s for up to 3 s. Nothing else in the tool is waited for by the release.
    """

    def __init__(self, pid: int, release_at_s: float) -> None:
        self._pid = pid
        self._release_at_s = release_at_s
        self._armed = False
        self._cancelled = False
        self.requested = False
        self.done = False
        self.error: OSError | None = None
        self.released_at_s = 0.0
        self._thread = threading.Thread(target=self._run, name="release", daemon=True)

    def start(self) -> None:
        self._thread.start()

    def arm(self) -> None:
        """The process is frozen: the release may now be made."""
        self._armed = True

    def cancel(self) -> None:
        """Nothing was frozen: there is nothing to release."""
        self._cancelled = True

    def request(self) -> None:
        """Bring the release forward to now (Ctrl+C, SIGTERM, SIGHUP, a console close)."""
        self.requested = True
        self._release_at_s = time.perf_counter()

    def wait_done(self, timeout_s: float) -> bool:
        deadline_s = time.perf_counter() + timeout_s
        while not self.done:
            left_s = deadline_s - time.perf_counter()
            if left_s <= 0:
                return False
            time.sleep(min(left_s, _SLEEP_STEP_S))
        return True

    def _run(self) -> None:
        while not self._cancelled and not (
            self._armed and time.perf_counter() >= self._release_at_s
        ):
            time.sleep(_SLEEP_STEP_S)
        if self._cancelled:
            self.done = True
            return
        give_up_s = time.perf_counter() + _RELEASE_GIVE_UP_S
        next_s = time.perf_counter()
        while True:
            try:
                resume_process(self._pid)
            except OSError as exc:
                self.error = exc
            else:
                self.error = None
                break
            next_s += _RETRY_EVERY_S
            if next_s >= give_up_s:
                break
            _sleep_until(next_s)
        self.released_at_s = time.perf_counter()
        self.done = True


def _suspend_server(argv: Sequence[str] | None, *, process_is_ending: bool) -> int:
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
    answered = health_instance_id(int(info.port), _HEALTH_TIMEOUT_S) if info.port else None
    if answered is None or answered != info.instance_id:
        say(
            "The dashboard server named in data/state/server.json does not answer as that "
            "server. Nothing was changed."
        )
        return EXIT_FAILED
    freeze_at_s = time.perf_counter() + options.after
    release = _Release(pid, freeze_at_s + options.freeze_s)
    # From the line that says "Ctrl+C cancels" on, a Ctrl+C before the freeze is answered with
    # "Nothing was changed.": the `try` begins before that line is printed, not after the release
    # thread has been started (an interrupt in between was answered with a bare "Interrupted.").
    try:
        say(
            f"Freezing the dashboard server (pid {pid}) in {_fmt(options.after)} s "
            f"for {_fmt(options.freeze_s)} s. Ctrl+C cancels."
        )
        release.start()
        _sleep_until(freeze_at_s)
        # From here until the tool ends, Ctrl+C and every request to end only ask for the release.
        restore = install_release_handlers(release.request, release.wait_done)
    except KeyboardInterrupt:
        release.cancel()
        say("Interrupted. Nothing was changed.")
        return EXIT_INTERRUPTED
    try:
        try:
            suspend_process(pid)
        except OSError as exc:
            release.cancel()
            say(
                f"The server process (pid {pid}) cannot be frozen: {exc.strerror or exc}. "
                "Nothing was changed."
            )
            return EXIT_FAILED
        except BaseException:
            release.arm()  # it may be frozen: let the release make sure it runs
            release.wait_done(_RELEASE_GIVE_UP_S + 1.0)
            raise
        frozen_at_s = time.perf_counter()
        release.arm()
        say("FROZEN")  # the release does not wait for this write
        while not release.done:
            time.sleep(_SLEEP_STEP_S)
        if release.error is not None:
            say(
                f"The server process (pid {pid}) could not be let run again: "
                f"{release.error.strerror or release.error}. "
                "Close the dashboard's window and start it again."
            )
            return EXIT_FAILED
        say(f"RUNNING AGAIN after {release.released_at_s - frozen_at_s:.2f} s")
        if release.requested:
            say("Interrupted.")
            return EXIT_INTERRUPTED
        return EXIT_OK
    finally:
        # Only now: a second Ctrl+C that came while the lines above were being printed must not
        # cut them off (it once did: the server ran again, but "RUNNING AGAIN" was never said).
        # And when this is the whole process, not at all: an interrupt during the interpreter's
        # shutdown would print a traceback.
        restore(process_is_ending=process_is_ending)


def main(
    argv: Sequence[str] | None = None,
    *,
    run: Runner | None = None,
    process_is_ending: bool = False,
) -> int:
    """Run the tool and return its exit code (``tools.md`` 1 and 10). ``run`` is unused: this
    tool starts no other program. ``process_is_ending``: the caller exits with the result at
    once (the command line does), so interrupts stay ignored after the release."""
    del run
    return guard(
        "suspend_server", lambda: _suspend_server(argv, process_is_ending=process_is_ending)
    )


if __name__ == "__main__":
    raise SystemExit(main(process_is_ending=True))
