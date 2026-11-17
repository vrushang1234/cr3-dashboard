"""Standalone fake robot: ``python -m backend.sim [--host H] [--dashboard-port N] ...``."""

from __future__ import annotations

import argparse
import contextlib
import json
import sys
import threading
from collections.abc import Sequence

from backend.sim.fake_robot import FakeRobot
from backend.sim.records import FakeRobotConfig


def main(argv: Sequence[str] | None = None) -> int:
    """Start one fake robot, print one JSON line and serve until interrupted."""
    parser = argparse.ArgumentParser(prog="python -m backend.sim", description=__doc__)
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--dashboard-port", type=int, default=29999)
    parser.add_argument("--motion-port", type=int, default=30003)
    parser.add_argument("--feedback-port", type=int, default=30004)
    args = parser.parse_args(argv)
    config = FakeRobotConfig(
        host=args.host,
        dashboard_port=args.dashboard_port,
        motion_port=args.motion_port,
        feedback_port=args.feedback_port,
    )
    with FakeRobot(config) as robot:
        line = {
            "host": robot.host,
            "dashboard_port": robot.dashboard_port,
            "motion_port": robot.motion_port,
            "feedback_port": robot.feedback_port,
        }
        sys.stdout.write(json.dumps(line) + "\n")
        sys.stdout.flush()
        with contextlib.suppress(KeyboardInterrupt):
            threading.Event().wait()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
