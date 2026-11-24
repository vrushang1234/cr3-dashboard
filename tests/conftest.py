"""Shared fixtures: started fake robots that are always stopped, and a thread-leak check."""

from __future__ import annotations

import gc
import itertools
import os
import threading
import time
from collections.abc import Callable, Iterator
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import pytest
from hypothesis import is_hypothesis_test, settings

from backend.core.capabilities import ALL_CAPABILITIES, Capability
from backend.core.config import Config
from backend.core.events import EventBus
from backend.core.robot_core import DOBOT_CR_V3_DRIVER, RobotCore
from backend.sim import FakeRobot, FakeRobotConfig
from tests import netguard, stallwatch
from tests.coreutil import config_document, make_config, robot_entry
from tests.serverutil import ServerRig, build_server, stop_server

FakeRobotFactory = Callable[..., FakeRobot]

# No test may reach a non-loopback address (`tests/netguard.py`). Installed here, so it covers the
# pytest process and every xdist worker; the two variables carry it to the Python processes that
# the tests start (servers, fake robots) through `tests/netguard_site/sitecustomize.py`.
netguard.install()
os.environ[netguard.ENV_ENABLE] = "1"
_SITE = str(Path(__file__).resolve().parent / "netguard_site")
_PATHS = [p for p in os.environ.get("PYTHONPATH", "").split(os.pathsep) if p]
if _SITE not in _PATHS:
    os.environ["PYTHONPATH"] = os.pathsep.join([_SITE, *_PATHS])

# Property tests are deterministic: the same examples on every run, on every machine.
settings.register_profile("cr3", derandomize=True, deadline=None, print_blob=True)
settings.load_profile("cr3")

# Every failing test's report says whether this process stood still during it
# (`tests/stallwatch.py`).
stallwatch.start()
_TEST_START_NS = pytest.StashKey[int]()
# What else a failing test attaches (`stallwatch.sections_for`): the fake robots it used, and the
# attachments it asked for through the `report_attachments` fixture.
_ROBOTS = pytest.StashKey[list[Any]]()
_ATTACHMENTS = pytest.StashKey[list[stallwatch.Attachment]]()


def pytest_runtest_setup(item: pytest.Item) -> None:
    item.stash[_TEST_START_NS] = time.perf_counter_ns()


@pytest.hookimpl(hookwrapper=True)
def pytest_runtest_makereport(item: pytest.Item) -> Iterator[None]:
    outcome: Any = yield
    report = outcome.get_result()
    if report.failed and _TEST_START_NS in item.stash:
        start_ns = item.stash[_TEST_START_NS]
        report.sections.append(
            ("process stalls during this test", stallwatch.report_since(start_ns))
        )
        folder = item.funcargs.get("tmp_path") if hasattr(item, "funcargs") else None
        report.sections.extend(
            stallwatch.sections_for(
                item.stash.get(_ATTACHMENTS, []),
                folder if isinstance(folder, Path) else None,
                item.stash.get(_ROBOTS, []),
                start_ns,
                item.name,
            )
        )


@pytest.fixture
def report_attachments(request: pytest.FixtureRequest) -> Callable[[str, Callable[[], str]], None]:
    """`attach(heading, supplier)`: if this test fails, its report gets a section `heading` with
    the text `supplier()` returns then (scrubbed; one that raises is reported as such)."""
    attached = request.node.stash.setdefault(_ATTACHMENTS, [])

    def attach(heading: str, supplier: Callable[[], str]) -> None:
        attached.append((heading, supplier))

    return attach


@pytest.fixture
def _bounded_gc_pauses(request: pytest.FixtureRequest) -> Iterator[None]:
    """Keep the collector's pauses short while a fake robot runs in this process.

    The server calls `gc.freeze()` once it listens (`backend/api/runtime.py`), so a full
    collection never walks the objects made at start-up. A pytest process is the opposite: after
    thousands of tests its heap is large, and a full collection stops every thread in it for 60 to
    320 ms (measured). A test's fake robot, core and motion loop all live in that one process, so
    such a pause looks to the product exactly like a robot that went silent, and it rightly
    reports stale feedback. While a test has a fake robot or a server, the heap as it stood is
    frozen: a collection then walks only that test's own objects. It is unfrozen afterwards
    (also undoing the freeze of a server started in this process), because a frozen heap hides
    referrers from `gc.get_referrers`, which hypothesis relies on; for the same reason a property
    test is left alone.
    """
    if is_hypothesis_test(request.function):
        yield  # hypothesis needs the referrers; a property test measures no timing
        return
    gc.freeze()
    yield
    gc.unfreeze()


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
def fake_robot_factory(
    request: pytest.FixtureRequest, _bounded_gc_pauses: None
) -> Iterator[FakeRobotFactory]:
    """Build and start a fake robot from a config; every one is stopped afterwards."""
    robots: list[FakeRobot] = []

    def make(config: FakeRobotConfig | None = None, *, start: bool = True) -> FakeRobot:
        robot = FakeRobot(config)
        robots.append(robot)
        request.node.stash.setdefault(_ROBOTS, []).append(robot)  # attached if the test fails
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


# -- the server core on a fake robot -------------------------------------------------------------


@dataclass
class CoreRig:
    """A `RobotCore` running against a fake robot, with the objects a test wants to look at."""

    core: RobotCore
    events: EventBus
    fake: FakeRobot
    config: Config
    data_dir: Path


CoreFactory = Callable[..., CoreRig]


@pytest.fixture
def core_factory(tmp_path: Path, fake_robot_factory: FakeRobotFactory) -> Iterator[CoreFactory]:
    """Build a `RobotCore` on a fake robot (a new one unless given); every core is stopped."""
    rigs: list[CoreRig] = []
    folders = itertools.count()
    folders_lock = threading.Lock()  # the scenarios of a batch build rigs from several threads

    def make(
        fake: FakeRobot | None = None,
        *,
        robot_id: str = "cr3",
        granted: frozenset[Capability] = ALL_CAPABILITIES,
        simulated: bool = True,
        start: bool = True,
        alarm_refresh_s: float = 0.5,
        robot_extra: dict[str, Any] | None = None,
        document_extra: dict[str, Any] | None = None,
        fake_config: FakeRobotConfig | None = None,
        idle_disable_s: float | None = None,
        attendance: Callable[[], int] | None = None,
        server_instance_id: str | None = None,
    ) -> CoreRig:
        fake = fake if fake is not None else fake_robot_factory(fake_config)
        with folders_lock:
            folder = tmp_path / f"cfg{next(folders)}"
        entry = robot_entry(
            robot_id,
            "127.0.0.1",
            address={
                "dashboard_port": fake.dashboard_port,
                "motion_port": fake.motion_port,
                "feedback_port": fake.feedback_port,
            },
            alarm_refresh_s=alarm_refresh_s,
            **(robot_extra or {}),
        )
        document = config_document(robots=[entry], **(document_extra or {}))
        config = make_config(folder, document)
        if idle_disable_s is not None:  # the schema's minimum is 60 s; tests shorten it
            server = config.server.model_copy(update={"idle_disable_s": idle_disable_s})
            config = config.model_copy(update={"server": server})
        events = EventBus()
        data_dir = tmp_path / "data"
        core = DOBOT_CR_V3_DRIVER.create(
            config.robots[0],
            config=config,
            granted=granted,
            simulated=simulated,
            events=events,
            data_dir=data_dir,
            end_effector=None,
            attendance=attendance,
            server_instance_id=server_instance_id,
        )
        rig = CoreRig(core, events, fake, config, data_dir)
        rigs.append(rig)
        if start:
            core.start()
        return rig

    yield make
    for rig in rigs:
        rig.core.stop()


# -- the API server on fake robots ----------------------------------------------------------------

ServerFactory = Callable[..., ServerRig]


@pytest.fixture
def server_factory(
    request: pytest.FixtureRequest, tmp_path: Path, _bounded_gc_pauses: None
) -> Iterator[ServerFactory]:
    """Build real servers (uvicorn in a thread) on fake robots; every one is stopped afterwards."""
    rigs: list[ServerRig] = []

    def make(**kwargs: Any) -> ServerRig:
        kwargs.setdefault("fake_config", FakeRobotConfig(time_scale=20.0))
        rig = build_server(tmp_path / f"server{len(rigs)}", **kwargs)
        rigs.append(rig)
        request.node.stash.setdefault(_ROBOTS, []).extend(rig.fakes)  # attached on failure
        return rig

    yield make
    for rig in rigs:
        stop_server(rig)


@pytest.fixture(params=[1, 2], ids=["one-robot", "two-robots"])
def server(request: pytest.FixtureRequest, server_factory: ServerFactory) -> ServerRig:
    """A running server with one or with two fake robots (`PLAN.md` item 47)."""
    return server_factory(robots=request.param)
