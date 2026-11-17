"""Standalone fake robot: ``python -m backend.sim [--host H] [--dashboard-port N] ...``."""

from __future__ import annotations

import argparse
import contextlib
import json
import os
import sys
import threading
from collections.abc import Sequence

from backend.sim.control import handle_line
from backend.sim.fake_robot import FakeRobot
from backend.sim.records import FakeRobotConfig


def main(argv: Sequence[str] | None = None) -> int:
    """Start one fake robot, print one JSON line and serve until interrupted."""
    parser = argparse.ArgumentParser(prog="python -m backend.sim", description=__doc__)
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--dashboard-port", type=int, default=29999)
    parser.add_argument("--motion-port", type=int, default=30003)
    parser.add_argument("--feedback-port", type=int, default=30004)
    parser.add_argument("--robot-type", type=int, default=3)
    parser.add_argument("--time-scale", type=float, default=1.0)
    parser.add_argument("--feedback-period-s", type=float, default=0.008)
    parser.add_argument("--studio-speed-ratio", type=float, default=50.0)
    parser.add_argument("--initial-enabled", action="store_true")
    parser.add_argument("--initial-powered-off", action="store_true")
    parser.add_argument("--demo-motion", action="store_true")
    parser.add_argument("--control-stdin", action="store_true")
    args = parser.parse_args(argv)
    config = FakeRobotConfig(
        host=args.host,
        dashboard_port=args.dashboard_port,
        motion_port=args.motion_port,
        feedback_port=args.feedback_port,
        robot_type=args.robot_type,
        time_scale=args.time_scale,
        feedback_period_s=args.feedback_period_s,
        studio_speed_ratio=args.studio_speed_ratio,
        initial_enabled=args.initial_enabled and not args.initial_powered_off,
        initial_powered=not args.initial_powered_off,
    )
    with FakeRobot(config) as robot:
        line = {
            "host": robot.host,
            "dashboard_port": robot.dashboard_port,
            "motion_port": robot.motion_port,
            "feedback_port": robot.feedback_port,
            "pid": os.getpid(),
        }
        sys.stdout.write(json.dumps(line) + "\n")
        sys.stdout.flush()
        if args.demo_motion:
            robot.set_demo_motion(True)
        with contextlib.suppress(KeyboardInterrupt):
            if args.control_stdin:
                # End of file on standard input stops the robot and exits 0.
                for raw in sys.stdin:
                    if raw.strip():
                        sys.stdout.write(handle_line(robot, raw) + "\n")
                        sys.stdout.flush()
            else:
                threading.Event().wait()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
