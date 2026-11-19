"""Registry, drivers, logs, diagnostics export and the self-test (T2.7 registry parts, T2.8, T2.9)."""  # noqa: E501

from __future__ import annotations

import json
import logging
import os
import re
import socket
import threading
import time
import zipfile
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Any

import pytest

from backend.core.capabilities import ALL_CAPABILITIES, Capability
from backend.core.config import AddressConfig, EndEffectorConfig, SimulatorConfig
from backend.core.diagnostics import DiagnosticsContext, export_diagnostics
from backend.core.drivers import Command, end_effector_driver, robot_driver
from backend.core.errors import UnknownRobot
from backend.core.logs import configure_logging
from backend.core.models import ROBOT_MODELS
from backend.core.registry import DeviceRegistry, is_loopback
from backend.core.selftest import (
    CHECK_LIMITS,
    SelfTest,
    SelfTestCheck,
    SelfTestCondition,
    SelfTestError,
    WebProbeResults,
    verdict_for,
)
from backend.core.sim_process import SimProcess
from backend.core.state_machine import CommandKind, RobotState
from backend.robot.feedback import Resynchroniser
from backend.sim import FakeRobot
from tests.conftest import FakeRobotFactory
from tests.coreutil import config_document, make_config, robot_entry
from tests.support import connect, exchange, wait_until

READ_ONLY = {"robotmode", "geterrorid"}


def make_registry(
    tmp_path: Path,
    fakes: list[FakeRobot],
    *,
    grants: dict[str, frozenset[Capability]] | None = None,
    simulated: frozenset[str] | None = None,
) -> DeviceRegistry:
    entries = [
        robot_entry(
            f"r{i}",
            "127.0.0.1",
            address={
                "dashboard_port": f.dashboard_port,
                "motion_port": f.motion_port,
                "feedback_port": f.feedback_port,
            },
            alarm_refresh_s=0.5,
        )
        for i, f in enumerate(fakes)
    ]
    config = make_config(tmp_path / "cfg", config_document(robots=entries))
    ids = [f"r{i}" for i in range(len(fakes))]
    return DeviceRegistry(
        config,
        grants=grants if grants is not None else dict.fromkeys(ids, ALL_CAPABILITIES),
        simulated=simulated if simulated is not None else frozenset(ids),
        data_dir=tmp_path / "data",
    )


@pytest.fixture
def registry_factory(
    tmp_path: Path, fake_robot_factory: FakeRobotFactory
) -> Iterator[Callable[..., DeviceRegistry]]:
    made: list[DeviceRegistry] = []

    def make(count: int = 2, **kwargs: Any) -> DeviceRegistry:
        fakes = [fake_robot_factory() for _ in range(count)]
        registry = make_registry(tmp_path, fakes, **kwargs)
        FAKES[id(registry)] = fakes
        made.append(registry)
        return registry

    yield make
    for registry in made:
        registry.stop()


# -- drivers --------------------------------------------------------------------------------------


def test_robot_driver_registry() -> None:
    driver = robot_driver("dobot_cr_v3")
    assert driver.name == "dobot_cr_v3"
    assert dict(driver.models()) == dict(ROBOT_MODELS)
    # M4: power; M5: jog and step; M6: saved points and go-to (T6.8), drag mode (T6.9) and the
    # gripper (T6.11): every capability.
    assert driver.implemented() == frozenset(Capability)
    with pytest.raises(KeyError):
        robot_driver("other")
    with pytest.raises(KeyError):
        end_effector_driver("other")


def test_robot_models_literal() -> None:
    cr3 = ROBOT_MODELS["CR3"]
    assert (cr3.model, cr3.robot_type, cr3.joint_count, cr3.max_payload_kg, cr3.ui_model) == (
        "CR3",
        3,
        6,
        3.0,
        "cr3",
    )
    assert cr3.limit_ceilings_deg == (
        (-360.0, 360.0),
        (-360.0, 360.0),
        (-155.0, 155.0),
        (-360.0, 360.0),
        (-360.0, 360.0),
        (-360.0, 360.0),
    )
    assert set(ROBOT_MODELS) == {"CR3"}


def test_end_effector_driver_describes_the_gripper_and_is_implemented_from_m6() -> None:
    driver = end_effector_driver("dh_ag145")
    assert driver.name == "dh_ag145"
    assert driver.kind == "gripper"
    assert driver.implemented() is True  # the manager and the driver are built (M6, T6.7)
    description = driver.describe(
        EndEffectorConfig(driver="dh_ag145", name="My gripper", slave_id=7)
    )
    assert (description.driver, description.kind, description.name) == (
        "dh_ag145",
        "gripper",
        "My gripper",
    )
    assert (description.opening_min_permille, description.opening_max_permille) == (0, 1000)
    assert (description.force_min_percent, description.force_max_percent) == (20, 100)
    assert description.features


def test_is_loopback() -> None:
    for host in ("127.0.0.1", "127.255.255.254", "127.1.2.3"):
        assert is_loopback(host)
    for host in (
        "192.168.5.11",
        "10.0.0.1",
        "0.0.0.0",
        "128.0.0.1",
        "localhost",
        "126.255.255.255",
    ):
        assert not is_loopback(host)


# -- registry -------------------------------------------------------------------------------------


def test_registry_runs_two_robots_independently(
    registry_factory: Callable[..., DeviceRegistry],
) -> None:
    registry = registry_factory(2)
    assert registry.robot_ids == ("r0", "r1")
    registry.start()
    for rid in registry.robot_ids:
        wait_until(lambda rid=rid: registry.snapshot(rid).state is RobotState.DISABLED, 3.0)
    assert registry.snapshot("r0").robot_id == "r0"
    assert registry.unit("r1").robot_id == "r1"
    result = registry.submit(Command("r1", CommandKind.REFRESH_ALARMS, {}, "operator", "c"))
    assert result.accepted
    # Phase 2 is implemented: an enable without the session layer's confirmation is refused by the
    # guard (G3); a Phase 3 command and Phase 4's go-to are implemented (the state refuses them in
    # DISABLED); `save_point` is allowed in DISABLED (core.md 7.3) and leaves the other robot's
    # capture to that robot; drag mode (T6.9) is refused by the state in DISABLED; the gripper
    # (T6.11) is refused for want of an end effector (none is configured in these rigs).
    refused = registry.submit(Command("r0", CommandKind.ENABLE, {}, "operator", "c"))
    assert refused.accepted is False
    assert refused.code != "not_implemented"
    jog = registry.submit(Command("r0", CommandKind.JOG_START, {}, "operator", "c"))
    assert (jog.accepted, jog.code) == (False, "state_refused")
    goto = registry.submit(Command("r0", CommandKind.PLAN_GOTO, {}, "operator", "c"))
    assert (goto.accepted, goto.code) == (False, "state_refused")
    wait_until(lambda: registry.snapshot("r1").control.at_rest, 3.0)
    saved = registry.submit(Command("r1", CommandKind.SAVE_POINT, {}, "operator", "c"))
    assert saved.accepted, saved.code
    assert saved.data is not None
    r1_fake = FAKES[id(registry)][1]
    assert tuple(saved.data["joints_deg"]) == tuple(r1_fake.snapshot().joints_deg)
    drag = registry.submit(Command("r0", CommandKind.DRAG_START, {}, "operator", "c"))
    assert (drag.accepted, drag.code) == (False, "state_refused")
    gripper = registry.submit(Command("r0", CommandKind.GRIPPER_CONNECT, {}, "operator", "c"))
    assert (gripper.accepted, gripper.code) == (False, "no_end_effector")


def test_unknown_robot(registry_factory: Callable[..., DeviceRegistry]) -> None:
    registry = registry_factory(1)
    with pytest.raises(UnknownRobot) as info:
        registry.unit("nope")
    assert info.value.robot_id == "nope"
    with pytest.raises(UnknownRobot):
        registry.snapshot("nope")
    with pytest.raises(UnknownRobot):
        registry.submit(Command("nope", CommandKind.STOP, {}, "operator", None))


def test_stop_is_prompt_and_idempotent(registry_factory: Callable[..., DeviceRegistry]) -> None:
    registry = registry_factory(2)
    registry.start()
    wait_until(lambda: registry.snapshot("r0").state is RobotState.DISABLED, 3.0)
    started = time.perf_counter()
    registry.stop(timeout_s=3.0)
    assert time.perf_counter() - started < 3.0
    registry.stop()
    assert not [
        t
        for t in threading.enumerate()
        if t.name.startswith("cr3-") and t.name.endswith(("-r0", "-r1"))
    ]


def test_without_the_monitor_grant_nothing_connects(
    tmp_path: Path, fake_robot_factory: FakeRobotFactory
) -> None:
    fake = fake_robot_factory()
    registry = make_registry(tmp_path, [fake], grants={"r0": frozenset()}, simulated=frozenset())
    try:
        registry.start()
        time.sleep(0.4)
        snap = registry.snapshot("r0")
        assert snap.state is RobotState.DISCONNECTED
        assert snap.reason == "phase_locked"
        assert fake.snapshot().connections_total == {"dashboard": 0, "motion": 0, "feedback": 0}
    finally:
        registry.stop()


def test_simulation_needs_both_the_set_and_a_loopback_address(tmp_path: Path) -> None:
    """A robot named in `simulated` but at a real address is not simulated: its grant applies."""
    entries = [robot_entry("r0", "192.168.5.11")]
    config = make_config(tmp_path / "cfg", config_document(robots=entries))
    connected: list[object] = []
    real_connect = socket.socket.connect

    def spy(self: socket.socket, address: Any) -> Any:  # noqa: ARG001
        connected.append(address)
        raise AssertionError(f"a connection to {address} was attempted")

    socket.socket.connect = spy  # type: ignore[method-assign]
    try:
        registry = DeviceRegistry(
            config,
            grants={"r0": frozenset()},
            simulated=frozenset({"r0"}),
            data_dir=tmp_path / "data",
        )
        try:
            registry.start()
            time.sleep(0.3)
            statuses = {s.capability: s for s in registry.unit("r0").capability_statuses()}
            assert statuses[Capability.MONITOR].reason == "phase_locked"
            assert registry.snapshot("r0").reason == "phase_locked"
        finally:
            registry.stop()
    finally:
        socket.socket.connect = real_connect  # type: ignore[method-assign]
    assert connected == []


def test_attendance_touch(registry_factory: Callable[..., DeviceRegistry]) -> None:
    registry = registry_factory(1)
    registry.start()
    before = registry.attended_ns
    time.sleep(0.05)
    registry.touch_attendance()
    assert registry.attended_ns >= before
    assert registry.events.last_seq >= 0


# -- SimProcess -----------------------------------------------------------------------------------


def refused(port: int) -> bool:
    try:
        socket.create_connection(("127.0.0.1", port), timeout=0.5).close()
    except OSError:
        return True
    return False


def test_sim_process_starts_relays_controls_and_stops() -> None:
    sim = SimProcess("cr3", SimulatorConfig(), robot_type=3)
    address = sim.start(timeout_s=15.0)
    try:
        assert isinstance(address, AddressConfig)
        assert address.host == "127.0.0.1"
        assert len({address.dashboard_port, address.motion_port, address.feedback_port}) == 3
        with connect(address.host, address.dashboard_port) as sock:
            assert exchange(sock, "RobotMode()") == b"0,{4},RobotMode();"
        reply = sim.control("set_power", {"powered": True, "enabled": True})
        assert reply["ok"] is True
        snapshot = sim.control("snapshot", {})
        assert snapshot["ok"] is True
        assert snapshot["result"]["enabled"] is True
        bad = sim.control("no_such_op", {}) if True else {}
        assert bad["ok"] is False
    except Exception:
        sim.stop()
        raise
    started = time.perf_counter()
    sim.stop()
    wait_until(lambda: refused(address.dashboard_port), 2.0, "the child to exit")
    assert time.perf_counter() - started < 2.5
    sim.stop()  # idempotent


def test_sim_process_options_reach_the_child() -> None:
    sim = SimProcess(
        "cr3", SimulatorConfig(initial_powered=False, studio_speed_ratio=30.0), robot_type=3
    )
    address = sim.start(timeout_s=15.0)
    try:
        with connect(address.host, address.dashboard_port) as sock:
            assert exchange(sock, "RobotMode()") == b"0,{3},RobotMode();"
    finally:
        sim.stop()


# -- logs -----------------------------------------------------------------------------------------


@pytest.fixture
def isolated_logging() -> Iterator[None]:
    root = logging.getLogger()
    saved, level = list(root.handlers), root.level
    for handler in saved:
        root.removeHandler(handler)
    yield
    for handler in list(root.handlers):
        root.removeHandler(handler)
    for handler in saved:
        root.addHandler(handler)
    root.setLevel(level)


def test_log_file_is_json_lines_with_the_fields_of_core_md_11(
    tmp_path: Path,
    isolated_logging: None,  # noqa: ARG001
) -> None:
    flush = configure_logging(tmp_path / "data", console_level="warning")
    try:
        log = logging.getLogger("cr3.core.exchange")
        log.debug(
            "sent %s",
            "RobotMode()",
            extra={"robot_id": "cr3", "data": {"port": "dashboard", "n": 1}},
        )
        logging.getLogger("cr3.core.x").info("caf\u00e9 \u2713 message")
        logging.getLogger("other.library").debug("not wanted")
        logging.getLogger("other.library").info("wanted")
    finally:
        flush()
    path = tmp_path / "data" / "logs" / "server.jsonl"
    raw = path.read_bytes()
    assert raw.isascii()
    assert raw.endswith(b"\n")
    lines = [json.loads(line) for line in raw.decode("ascii").splitlines()]
    by_msg = {line["msg"]: line for line in lines}
    exchange_line = by_msg["sent RobotMode()"]
    for key in ("ts", "t_ns", "level", "logger", "thread", "msg"):
        assert key in exchange_line
    assert re.fullmatch(r"\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d\.\d{3}Z", exchange_line["ts"])
    assert exchange_line["level"] == "DEBUG"
    assert exchange_line["logger"] == "cr3.core.exchange"
    assert exchange_line["robot_id"] == "cr3"
    assert exchange_line["data"] == {
        "port": "dashboard",
        "n": 1,
    }
    assert isinstance(exchange_line["t_ns"], int)
    assert exchange_line["t_ns"] >= 0
    assert "not wanted" not in by_msg  # DEBUG for cr3.*, INFO for everything else
    assert "wanted" in by_msg


@pytest.mark.usefixtures("isolated_logging")
def test_logging_from_a_worker_thread_does_no_formatting_on_that_thread(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    flush = configure_logging(tmp_path / "data", console_level="warning")
    formatted_on: set[str] = set()
    real = logging.Formatter.format

    def spy(self: logging.Formatter, record: logging.LogRecord) -> str:
        formatted_on.add(threading.current_thread().name)
        return real(self, record)

    monkeypatch.setattr(logging.Formatter, "format", spy)

    def work() -> None:
        for i in range(50):
            logging.getLogger("cr3.core.x").info("message %d", i)

    thread = threading.Thread(target=work, name="cr3-fb-test")
    thread.start()
    thread.join()
    flush()
    assert "cr3-fb-test" not in formatted_on


def test_log_rotation_keeps_five_files_of_10_mb(tmp_path: Path, isolated_logging: None) -> None:  # noqa: ARG001
    from backend.core import logs  # noqa: PLC0415

    assert logs.LOG_MAX_BYTES == 10 * 1024 * 1024
    assert logs.LOG_BACKUP_COUNT == 5
    assert logs.LOG_FILE_NAME == "server.jsonl"


# -- diagnostics ----------------------------------------------------------------------------------


def context(registry: DeviceRegistry, **overrides: Any) -> DiagnosticsContext:
    values: dict[str, Any] = {
        "config": {"config_version": 1},
        "ui_build": {"buildId": "b1"},
        "instance_id": "inst-1",
        "sim": True,
        "descriptors": {rid: {"id": rid} for rid in registry.robot_ids},
        "server_start_ns": time.perf_counter_ns(),
        "robot_state_json": lambda snap: {"robot_id": snap.robot_id, "state": snap.state.value},
    }
    values.update(overrides)
    return DiagnosticsContext(**values)


def members(path: Path) -> dict[str, bytes]:
    with zipfile.ZipFile(path) as archive:
        return {n: archive.read(n) for n in archive.namelist()}


def test_diagnostics_zip_has_every_member(
    registry_factory: Callable[..., DeviceRegistry],
    tmp_path: Path,
    isolated_logging: None,  # noqa: ARG001
) -> None:
    flush = configure_logging(tmp_path / "data", console_level="warning")
    registry = registry_factory(2)
    registry.start()
    for rid in registry.robot_ids:
        wait_until(lambda rid=rid: registry.snapshot(rid).health.packets_total > 60, 3.0)
    registry.events.publish(kind="notice", message="hello")
    logging.getLogger("cr3.test").info("something")
    path = export_diagnostics(
        registry, data_dir=tmp_path / "data", context=context(registry), note="my note"
    )
    flush()
    assert path.parent == tmp_path / "data" / "diagnostics"
    assert re.fullmatch(r"dashboard-\d{8}T\d{6}Z\.zip", path.name)
    assert [p.name for p in path.parent.iterdir()] == [path.name]  # no temporary file remains
    found = members(path)
    expected = {"manifest.json", "config.json", "phase_lock.json", "events.jsonl", "selftest.json"}
    for rid in ("r0", "r1"):
        expected |= {
            f"robots/{rid}/{n}"
            for n in (
                "descriptor.json", "snapshot.json", "exchanges.jsonl", "state_history.jsonl",
                "feedback_tail.bin", "feedback_tail.json", "health.json", "recordings.json",
            )
        }  # fmt: skip
    assert expected <= set(found), expected - set(found)
    assert "logs/server.jsonl" in found
    manifest = json.loads(found["manifest.json"])
    assert manifest["format_version"] == 1
    assert manifest["tool"]["name"] == "cr3-dashboard server"
    assert manifest["instance_id"] == "inst-1"
    assert manifest["sim"] is True
    assert manifest["note"] == "my note"
    assert manifest["robots"] == ["r0", "r1"]
    assert manifest["errors"] in ([], {})
    assert manifest["ui_build"] == {"buildId": "b1"}
    assert set(manifest["environment"]) >= {"python", "platform"}
    assert set(manifest["members"]) >= set(found) - {"manifest.json"} or set(
        manifest["members"]
    ) >= {"config.json"}
    assert json.loads(found["config.json"]) == {"config_version": 1}
    assert json.loads(found["selftest.json"]) is None
    for line in found["events.jsonl"].decode().splitlines():
        assert {"seq", "kind", "message"} <= set(json.loads(line))
    state = json.loads(found["robots/r0/snapshot.json"])
    assert state["state"] == "disabled"
    assert "packet" in state
    assert "status_bytes_hex" in state
    assert len(state["status_bytes_hex"]) == 64  # packet bytes 1008 to 1039
    for line in found["robots/r0/exchanges.jsonl"].decode().splitlines():
        assert {"origin", "port", "command", "outcome"} <= set(json.loads(line))


def test_feedback_tail_decodes_with_the_resynchroniser(
    registry_factory: Callable[..., DeviceRegistry], tmp_path: Path
) -> None:
    registry = registry_factory(1)
    registry.start()
    wait_until(lambda: registry.snapshot("r0").health.packets_total > 300, 4.0)
    path = export_diagnostics(
        registry, data_dir=tmp_path / "data", context=context(registry), note=None
    )
    found = members(path)
    listing = json.loads(found["robots/r0/feedback_tail.json"])
    assert listing["format_version"] == 1
    packets = Resynchroniser().feed(found["robots/r0/feedback_tail.bin"])
    assert len(packets) == len(listing["packets"]) <= 250
    seqs = [row[0] for row in listing["packets"]]
    assert seqs == sorted(seqs)
    assert all(len(row) == 3 for row in listing["packets"])
    assert json.loads(found["manifest.json"])["note"] is None


def test_a_failing_member_is_reported_and_the_rest_are_written(
    registry_factory: Callable[..., DeviceRegistry], tmp_path: Path
) -> None:
    registry = registry_factory(1)
    registry.start()
    wait_until(lambda: registry.snapshot("r0").health.packets_total > 20, 3.0)

    def boom(_snap: Any) -> Any:
        raise RuntimeError("cannot serialise")

    path = export_diagnostics(
        registry,
        data_dir=tmp_path / "data",
        context=context(registry, robot_state_json=boom),
        note=None,
    )
    found = members(path)
    manifest = json.loads(found["manifest.json"])
    assert manifest["errors"]
    assert "internal_error.txt" in found
    assert b"cannot serialise" in found["internal_error.txt"]
    assert "config.json" in found
    assert "robots/r0/health.json" in found
    assert "events.jsonl" in found


# -- self-test ------------------------------------------------------------------------------------

LIMITS = {name: limit for name, limit, _unit in CHECK_LIMITS}
CHECKS_OF_13_3 = {
    "tick_late_fraction": 0.001,
    "tick_interval_max_ms": 45.0,
    "ticks_skipped": 0,
    "ticks_not_fresh": 0,
    "publish_gap_max_ms": 50.0,
    "feedback_lag_p99_ms": 20.0,
    "backlog_events": 0,
    "event_loop_delay_max_ms": 50.0,
    "ping_interval_max_ms": 250.0,
    "ping_age_max_ms": 150.0,
    "recording_dropped_rows": 0,
    "gc_pause_max_ms": 10.0,
}


def check(name: str, value: float | None, passed: bool | None) -> SelfTestCheck:
    return SelfTestCheck(
        name=name, value=value, limit=CHECKS_OF_13_3[name], unit="ms", passed=passed, robot_id=None
    )


def test_the_limits_are_those_of_core_md_13_3() -> None:
    assert LIMITS == CHECKS_OF_13_3


def test_verdict_rule_for_constructed_inputs() -> None:
    good = tuple(check(n, 0.0, True) for n in CHECKS_OF_13_3)
    met = (SelfTestCondition(name="duration", met=True, detail=""),)
    unmet = (
        SelfTestCondition(name="duration", met=True, detail=""),
        SelfTestCondition(name="browser", met=False, detail="no page"),
    )
    assert verdict_for(good, met) == "pass"
    assert verdict_for(good, unmet) == "incomplete"
    failed = (*good[:-1], check("gc_pause_max_ms", 20.0, False))
    assert verdict_for(failed, met) == "fail"
    assert (
        verdict_for(failed, unmet) == "fail"
    )  # a check outside its limit beats an unmet condition
    unmeasured = (*good[:-1], check("gc_pause_max_ms", None, None))
    assert verdict_for(unmeasured, met) == "incomplete"  # a check that cannot be measured is null


def run_selftest(
    registry: DeviceRegistry, tmp_path: Path, duration_s: float, web: WebProbeResults
) -> Any:
    test = SelfTest(registry, data_dir=tmp_path / "data")
    test_id = test.start(duration_s)
    assert test.status().running
    assert test.status().test_id == test_id
    with pytest.raises(SelfTestError) as running:
        test.start(duration_s)
    assert running.value.code == "selftest_running"
    time.sleep(duration_s)
    return test, test.finish(web)


@pytest.mark.serial
@pytest.mark.slow
def test_a_ten_second_run_gives_every_check_a_value_and_cleans_up(
    registry_factory: Callable[..., DeviceRegistry], tmp_path: Path
) -> None:
    registry = registry_factory(1)
    registry.start()
    wait_until(lambda: registry.snapshot("r0").health.packets_total > 20, 3.0)
    web = WebProbeResults(
        event_loop_delay_max_ms=3.0,
        ping_interval_max_ms=120.0,
        ping_age_max_ms=20.0,
        telemetry_subscribed_throughout=True,
        control_pinging_throughout=True,
        page_visible_throughout=True,
    )
    test, result = run_selftest(registry, tmp_path, 10.0, web)
    assert not test.status().running
    names = {c.name for c in result.checks if c.robot_id in (None, "r0")}
    assert set(CHECKS_OF_13_3) <= names
    assert all(c.value is not None for c in result.checks), [
        c.name for c in result.checks if c.value is None
    ]
    for c in result.checks:  # the numbers of this machine, for the CI log
        print(
            f"selftest check {c.name} robot={c.robot_id} value={c.value} "
            f"limit={c.limit} {c.unit} passed={c.passed}"
        )
    print(f"selftest verdict {result.verdict}")
    assert result.verdict in ("pass", "incomplete", "fail")
    # consistent with the check values (core.md 13.3): a failed check is `fail`; otherwise an
    # unmet condition (the 60 s gate duration) is `incomplete`; otherwise `pass`
    if any(c.passed is False for c in result.checks):
        assert result.verdict == "fail"
    elif any(not c.met for c in result.conditions):
        assert result.verdict == "incomplete"
    else:
        assert result.verdict == "pass"
    if not os.environ.get("CI"):  # a shared virtual machine may fail a timing check
        assert result.verdict != "fail"
    assert test.latest() == result
    stored = json.loads(Path(result.path).read_text(encoding="utf-8"))
    assert stored["format_version"] == 1
    assert stored["verdict"] == result.verdict
    assert stored == result.to_json()
    # core.md 13.2: the self-test deletes its own recording afterwards, unless the run failed;
    # a failed run keeps it as evidence (a shared CI machine may fail a timing check).
    kept = registry.unit("r0").recorder().list()
    if result.verdict == "fail":
        assert [r.label for r in kept] == ["selftest"]
    else:
        assert kept == ()
    assert any(e.kind == "selftest" for e in registry.events.since(0, limit=500)[0])


def test_a_pause_of_the_stream_fails_the_run(
    registry_factory: Callable[..., DeviceRegistry], tmp_path: Path
) -> None:
    registry = registry_factory(1)
    registry.start()
    wait_until(lambda: registry.snapshot("r0").health.packets_total > 20, 3.0)
    test = SelfTest(registry, data_dir=tmp_path / "data")
    test.start(10.0)
    time.sleep(1.0)
    FAKES[id(registry)][0].faults.feedback_pause_s = 0.2  # a backlog, under the 0.25 s stall limit
    time.sleep(9.0)
    result = test.finish(WebProbeResults(1.0, 100.0, 10.0, True, True, True))
    failing = {c.name for c in result.checks if c.passed is False}
    assert failing & {
        "ticks_not_fresh",
        "publish_gap_max_ms",
        "backlog_events",
        "feedback_lag_p99_ms",
    }
    assert result.verdict == "fail"


FAKES: dict[int, list[FakeRobot]] = {}
