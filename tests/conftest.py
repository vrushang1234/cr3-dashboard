"""Shared fixtures: started fake robots that are always stopped, and a thread-leak check."""

from __future__ import annotations

import threading
from collections.abc import Callable, Iterator

import pytest
from hypothesis import settings

from backend.sim import FakeRobot, FakeRobotConfig

FakeRobotFactory = Callable[..., FakeRobot]

# Property tests are deterministic: the same examples on every run, on every machine.
settings.register_profile("cr3", derandomize=True, deadline=None, print_blob=True)
settings.load_profile("cr3")


# Dashboard ports of fake robots that deliberately outlive a single test (module-scoped).
_PERSISTENT: set[str] = set()


@pytest.fixture(scope="module")
def module_fake_robot() -> Iterator[FakeRobot]:
    """A default fake robot shared by the tests of one module (for expensive, read-only runs)."""
    robot = FakeRobot()
    robot.start()
    _PERSISTENT.add(str(robot.dashboard_port))
    yield robot
    robot.stop()
    _PERSISTENT.discard(str(robot.dashboard_port))


@pytest.fixture
def fake_robot_factory() -> Iterator[FakeRobotFactory]:
    """Build and start a fake robot from a config; every one is stopped afterwards."""
    robots: list[FakeRobot] = []

    def make(config: FakeRobotConfig | None = None, *, start: bool = True) -> FakeRobot:
        robot = FakeRobot(config)
        robots.append(robot)
        if start:
            robot.start()
        return robot

    yield make
    for robot in robots:
        robot.stop()


@pytest.fixture
def fake_robot(fake_robot_factory: FakeRobotFactory) -> FakeRobot:
    """A started default fake robot on ephemeral ports."""
    return fake_robot_factory()


@pytest.fixture(autouse=True)
def _no_leaked_fake_robot_threads() -> Iterator[None]:
    """After every test, no thread of any fake robot may still be alive."""
    yield
    leaked = [
        t.name
        for t in threading.enumerate()
        if t.name.startswith("fake-robot-") and t.name.split("-")[2] not in _PERSISTENT
    ]
    assert not leaked, f"fake robot threads outlived the test: {leaked}"
