"""Move the checkout to another version and rebuild: ``python -m backend.tools.update``.

Specified in ``docs/architecture/tools.md`` section 3. It runs before the environment exists, so
it and everything it imports use the standard library only.
"""

import argparse
import sys
from collections.abc import Sequence

from backend.tools._common import (
    EXIT_FAILED,
    EXIT_RUNNING,
    REPOSITORY_ROOT,
    Runner,
    check_python,
    default_data_dir,
    default_runner,
    guard,
    run_capture,
    running_message,
    say,
    server_running,
)

__all__ = ["main"]


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="python -m backend.tools.update",
        description="Move the checkout to another version, then run setup.",
    )
    parser.add_argument("--to", metavar="REF", default=None, help="a tag or commit to move to")
    parser.add_argument("--no-fetch", action="store_true", help="do not fetch from the remote")
    return parser


def _update(argv: Sequence[str] | None, run: Runner) -> int:
    wrong = check_python()
    if wrong is not None:
        return wrong
    options = _parser().parse_args(list(sys.argv[1:] if argv is None else argv))
    root = REPOSITORY_ROOT

    # U2 server not running
    info = server_running(default_data_dir())
    if info is not None:
        say(running_message(info))
        say("Stop the dashboard before updating (close its window or press Ctrl+C in it).")
        return EXIT_RUNNING

    # U3 clean checkout
    code, text = run_capture(run, ["git", "status", "--porcelain", "--untracked-files=no"], root)
    if code != 0:
        say("git could not read the state of this checkout. Is git installed?")
        return EXIT_FAILED
    changed = [line for line in text.splitlines() if line.strip()]
    if changed:
        say("This checkout has changes that would be lost. Nothing was changed. Changed files:")
        for line in changed:
            say(f"  {line.strip()}")
        return EXIT_FAILED

    # U4 record where we are
    _, head_text = run_capture(run, ["git", "rev-parse", "HEAD"], root)
    commit = head_text.strip() or "unknown"
    on_branch, branch_text = run_capture(
        run, ["git", "symbolic-ref", "--short", "-q", "HEAD"], root
    )
    tag_code, tag_text = run_capture(
        run, ["git", "describe", "--tags", "--exact-match", "HEAD"], root
    )
    if tag_code == 0 and tag_text.strip():
        where = tag_text.strip()
    elif on_branch == 0 and branch_text.strip():
        where = branch_text.strip()
    else:
        where = "detached head"
    say(f"Now at {commit} ({where}). To come back: update --to {commit}")

    # U5 fetch
    if not options.no_fetch:
        code = run(["git", "fetch", "--tags", "origin"], root)
        if code != 0:
            say("git fetch failed. Check the network connection, or run again with --no-fetch.")
            return EXIT_FAILED

    # U6 move
    if options.to is not None:
        code = run(["git", "checkout", "--detach", options.to], root)
        if code != 0:
            say(f"Could not move to {options.to}. Nothing else was changed.")
            return EXIT_FAILED
    elif on_branch == 0:
        code = run(["git", "pull", "--ff-only"], root)
        if code != 0:
            say("git pull could not fast-forward this checkout. Nothing was changed.")
            return EXIT_FAILED
    else:
        # BOARD.md ruling 157(a): the tested version is named by its commit id.
        say(
            "This checkout runs a fixed version. Say which one to move to: "
            "update --to COMMIT (the tested version) or a tag."
        )
        say("Available versions:")
        run(["git", "tag", "--list", "phase-*", "--sort=version:refname"], root)
        return EXIT_FAILED

    # U7 install and build, in a new process so the code just checked out is what runs
    return run([sys.executable, "-m", "backend.tools.setup"], root)


def main(argv: Sequence[str] | None = None, *, run: Runner | None = None) -> int:
    """Run the update and return its exit code (``tools.md`` 1 and 3)."""
    runner = run if run is not None else default_runner
    return guard("update", lambda: _update(argv, runner))


if __name__ == "__main__":
    raise SystemExit(main())
