"""T7.8: each entry of the control line's ``received`` reply carries ``time_ns``.

The value is the fake robot's own ``perf_counter_ns()`` when the command was complete (the
``ReceivedCommand.time_ns`` it already keeps). The four older fields are unchanged.
"""

import json
import time
from collections.abc import Callable

from backend.sim import FakeRobot
from backend.sim.control import handle_line, handle_request
from tests.support import connect, exchange

FakeRobotFactory = Callable[..., FakeRobot]


def test_received_entries_carry_the_arrival_time(fake_robot_factory: FakeRobotFactory) -> None:
    robot = fake_robot_factory()
    before = time.perf_counter_ns()
    with connect("127.0.0.1", robot.dashboard_port) as sock:
        exchange(sock, "RobotMode()")
        exchange(sock, "GetAngle()")
    after = time.perf_counter_ns()
    got = handle_request(robot, "received", {})
    assert [(r["port"], r["connection_id"], r["text"], r["name"]) for r in got] == [
        ("dashboard", 1, "RobotMode()", "robotmode"),
        ("dashboard", 1, "GetAngle()", "getangle"),
    ]
    times = [r["time_ns"] for r in got]
    assert all(isinstance(t, int) for t in times)
    assert before <= times[0] <= times[1] <= after
    assert times == [r.time_ns for r in robot.received()]


def test_the_line_protocol_reply_holds_it_too(fake_robot_factory: FakeRobotFactory) -> None:
    robot = fake_robot_factory()
    with connect("127.0.0.1", robot.dashboard_port) as sock:
        exchange(sock, "RobotMode()")
    reply = json.loads(handle_line(robot, json.dumps({"id": 7, "op": "received", "args": {}})))
    assert reply["ok"] is True
    assert set(reply["result"][0]) == {"port", "connection_id", "text", "name", "time_ns"}
