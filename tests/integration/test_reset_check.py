"""T5.14 (tools.md 9, BOARD.md ruling 80): the `reset_check` tool, against fake robots.

Black-box: the tool's `main(argv)` runs with a configuration that points at a fake robot, and
what it sent is read from the fake robot's own record of received commands. Every refusal must
leave that record without a `ResetRobot()`; a run sends exactly one.
"""

from __future__ import annotations

import _thread
import contextlib
import io
import json
import re
import sys
import threading
import zipfile
from collections.abc import Callable, Iterator
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import pytest

from backend.core.capabilities import ALL_CAPABILITIES
from backend.core.diagnostics import DiagnosticsContext, export_diagnostics
from backend.core.registry import DeviceRegistry
from backend.session.phase_lock import PhaseRecord, write_phase_lock
from backend.sim import FakeRobot, FakeRobotConfig
from backend.tools import reset_check
from tests.childproc import REPO_ROOT, hold_instance
from tests.conftest import FakeRobotFactory
from tests.coreutil import config_document, make_config, robot_entry, write_config
from tests.support import wait_until

HOST = "127.0.0.1"
CONFIRM = "cr3 reset"
SENT_NOTHING = "Nothing was sent."
MUST_BE_AT_REST = "The arm must be at rest, with no alarm, disabled or enabled and idle."
MOTION = frozenset(
    {
        "enablerobot",
        "disablerobot",
        "clearerror",
        "robotmode",
        "poweron",
        "movj",
        "movl",
        "servoj",
        "speedfactor",
        "startdrag",
        "stopdrag",
    }
)
RESULT_NAME = re.compile(r"cr3-\d{8}T\d{6}Z\.json")


class Tty(io.StringIO):
    """Standard input as a terminal gives it; `on_read` runs when the tool asks for the line."""

    def __init__(self, text: str, on_read: Callable[[], None] | None = None) -> None:
        super().__init__(text)
        self.on_read = on_read

    def isatty(self) -> bool:
        return True

    def readline(self, *args: Any) -> str:
        if self.on_read is not None:
            self.on_read()
        return super().readline(*args)


class Pipe(io.StringIO):
    """Standard input that is not a terminal."""

    def isatty(self) -> bool:
        return False


@dataclass
class Rig:
    fake: FakeRobot
    config: Path
    data: Path
    monkeypatch: pytest.MonkeyPatch

    def run(
        self,
        typed: str | None = CONFIRM,
        *,
        robot: str = "cr3",
        tty: bool = True,
        on_read: Callable[[], None] | None = None,
        stdin: io.StringIO | None = None,
    ) -> tuple[int, str]:
        if stdin is None:
            text = (typed or "") + "\n"
            stdin = Tty(text, on_read) if tty else Pipe(text)
        self.monkeypatch.setattr(sys, "stdin", stdin)
        out = io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(out):
            code = reset_check.main(["--robot", robot, "--config", str(self.config)])
        text = out.getvalue()
        assert "Traceback" not in text
        assert text.isascii()
        return code, text

    def names(self) -> list[str]:
        return [c.name for c in self.fake.received()]

    def resets(self) -> int:
        return self.names().count("resetrobot")

    def results(self) -> list[Path]:
        folder = self.data / "reset-check"
        return sorted(folder.iterdir()) if folder.exists() else []

    def result(self) -> dict[str, Any]:
        files = self.results()
        assert len(files) == 1, files
        assert RESULT_NAME.fullmatch(files[0].name), files[0].name
        return json.loads(files[0].read_text(encoding="utf-8"))

    def when_reset_received(self, action: Callable[[], None]) -> Callable[[], None]:
        """Return an `on_read` hook that starts a thread: it waits for `ResetRobot()`, then acts."""

        def start() -> None:
            def work() -> None:
                wait_until(lambda: self.resets() >= 1, 10.0, "ResetRobot received")
                action()

            threading.Thread(target=work, daemon=True, name="reset-check-test-driver").start()

        return start

    def after_ticks(self, count: int = 3) -> None:
        """Wait until the fake has sent `count` more feedback packets."""
        first = self.fake.snapshot().packets_sent_total
        wait_until(lambda: self.fake.snapshot().packets_sent_total >= first + count, 3.0, "ticks")


def write_phase(data: Path, passed: int | None, robot_id: str = "cr3") -> None:
    write_phase_lock(data, [PhaseRecord(robot_id, HOST, passed, ())])


@pytest.fixture(autouse=True)
def _robot_lock(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("CR3_ROBOT_LOCK_PATH", str(tmp_path / "robot.lock"))


@pytest.fixture
def make_rig(
    tmp_path: Path, fake_robot_factory: FakeRobotFactory, monkeypatch: pytest.MonkeyPatch
) -> Callable[..., Rig]:
    def make(*, enabled: bool = False, phase: int | None = 2) -> Rig:
        fake = fake_robot_factory(FakeRobotConfig(initial_enabled=enabled))
        entry = robot_entry(
            "cr3",
            HOST,
            address={
                "dashboard_port": fake.dashboard_port,
                "motion_port": fake.motion_port,
                "feedback_port": fake.feedback_port,
            },
        )
        data = tmp_path / "data"
        document = config_document(robots=[entry], server={"data_dir": str(data)})
        config = write_config(tmp_path / "config.yaml", document)
        if phase is not None:
            write_phase(data, phase)
        return Rig(fake, config, data, monkeypatch)

    return make


@pytest.fixture
def rig(make_rig: Callable[..., Rig]) -> Rig:
    return make_rig()


def assert_nothing_sent(rig: Rig) -> None:
    assert rig.resets() == 0, rig.names()
    assert not (set(rig.names()) & MOTION), rig.names()
    assert rig.results() == []


# -- 1. every refusal ------------------------------------------------------------------------


def test_unknown_robot(rig: Rig) -> None:
    code, text = rig.run(robot="nope")
    assert code == 1
    assert 'There is no robot "nope" in config.yaml.' in text
    assert rig.fake.snapshot().connections_total == {"dashboard": 0, "motion": 0, "feedback": 0}
    assert_nothing_sent(rig)


@pytest.mark.parametrize("phase", [None, 0, 1])
def test_phase_two_not_passed(make_rig: Callable[..., Rig], phase: int | None) -> None:
    rig = make_rig(phase=phase)
    code, text = rig.run()
    assert code == 1
    assert "ResetRobot cannot be checked on cr3 before Phase 2 has passed there." in text
    assert rig.fake.snapshot().connections_total == {"dashboard": 0, "motion": 0, "feedback": 0}
    assert_nothing_sent(rig)


def test_a_server_is_running(rig: Rig) -> None:
    child = hold_instance(rig.data, need_robot_lock=False, pid=4242, port=8123)
    try:
        assert child.status == "held"
        code, text = rig.run()
    finally:
        child.finish()
    assert code == 5
    assert "4242" in text
    assert "8123" in text
    assert "Stop the dashboard first." in text
    assert rig.fake.snapshot().connections_total == {"dashboard": 0, "motion": 0, "feedback": 0}
    assert_nothing_sent(rig)


def test_standard_input_is_not_a_terminal(rig: Rig) -> None:
    code, text = rig.run(tty=False)
    assert code == 1
    assert "This command must be typed at the PC." in text
    assert_nothing_sent(rig)


@pytest.mark.parametrize("closed", [["dashboard"], ["feedback"], ["dashboard", "feedback"]])
def test_ports_unreachable(rig: Rig, closed: list[str]) -> None:
    for port in closed:
        rig.fake.set_listening(port, False)  # type: ignore[arg-type]
    code, text = rig.run()
    assert code == 1
    assert f"Cannot reach the robot at {HOST}: " in text
    assert text.rstrip().endswith(SENT_NOTHING)
    assert_nothing_sent(rig)


def test_the_arm_is_moving(rig: Rig) -> None:
    rig.fake.set_joint_speeds((5.0, 0.0, 0.0, 0.0, 0.0, 0.0))
    code, text = rig.run()
    assert code == 1
    assert MUST_BE_AT_REST in text
    assert "Found: " in text
    assert text.rstrip().endswith(SENT_NOTHING)
    assert_nothing_sent(rig)


def test_the_mode_is_neither_4_nor_5(rig: Rig) -> None:
    rig.fake.faults.feedback_field_overrides = {"robot_mode": 7}
    code, text = rig.run()
    assert code == 1
    assert MUST_BE_AT_REST in text
    assert "7" in text.split("Found: ", 1)[1]
    assert_nothing_sent(rig)


def test_an_alarm_with_mode_4(rig: Rig) -> None:
    rig.fake.set_alarms(controller=[22])
    rig.fake.faults.feedback_field_overrides = {"robot_mode": 4}  # the alarm alone is refused
    code, text = rig.run()
    assert code == 1
    assert MUST_BE_AT_REST in text
    assert "22" in text.split("Found: ", 1)[1]
    assert_nothing_sent(rig)


def test_an_alarm(rig: Rig) -> None:
    rig.fake.set_alarms(controller=[22])
    code, text = rig.run()
    assert code == 1
    assert MUST_BE_AT_REST in text
    assert text.rstrip().endswith(SENT_NOTHING)
    assert_nothing_sent(rig)


def test_feedback_is_silent(rig: Rig) -> None:
    rig.fake.faults.feedback_silent = True
    code, text = rig.run()
    assert code == 1
    assert MUST_BE_AT_REST in text
    assert_nothing_sent(rig)


def test_feedback_goes_stale(rig: Rig) -> None:
    rig.fake.faults.feedback_stop_after_packets = 30
    code, text = rig.run()
    assert code == 1
    assert MUST_BE_AT_REST in text
    assert_nothing_sent(rig)


@pytest.mark.parametrize(
    "typed", ["", "yes", "cr3 reset ", "CR3 reset", "cr3  reset", " cr3 reset", "cr3 resets"]
)
def test_wrong_confirmation(rig: Rig, typed: str) -> None:
    code, text = rig.run(typed)
    assert code == 1
    assert "Not confirmed. Nothing was sent." in text
    assert_nothing_sent(rig)


def test_the_confirmation_is_asked_with_the_facts(rig: Rig) -> None:
    code, text = rig.run("no")
    assert code == 1
    assert "cr3" in text
    assert HOST in text
    assert "disabled" in text
    assert "106.075" in text  # the first joint angle
    assert (
        "This sends ResetRobot() to the robot once. Keep a hand at the emergency stop. "
        "Nobody is near the arm."
    ) in text
    assert 'Type "cr3 reset"' in text


def test_the_arm_starts_moving_while_the_operator_types(rig: Rig) -> None:
    def start_moving() -> None:
        rig.fake.set_joint_speeds((5.0, 0.0, 0.0, 0.0, 0.0, 0.0))

    code, text = rig.run(on_read=start_moving)
    assert code == 1
    assert MUST_BE_AT_REST in text.rsplit("Type", 1)[1]  # said after the question was asked
    assert text.rstrip().endswith(SENT_NOTHING)
    assert "Not confirmed" not in text
    assert_nothing_sent(rig)


def test_an_alarm_appears_while_the_operator_types(rig: Rig) -> None:
    def alarm() -> None:
        rig.fake.set_alarms(controller=[22])

    code, text = rig.run(on_read=alarm)
    assert code == 1
    assert MUST_BE_AT_REST in text.rsplit("Type", 1)[1]
    assert_nothing_sent(rig)


def test_the_mode_changes_while_the_operator_types(make_rig: Callable[..., Rig]) -> None:
    rig = make_rig(enabled=True)

    def mode_changes() -> None:
        rig.fake.faults.feedback_field_overrides = {"robot_mode": 7}

    code, text = rig.run(on_read=mode_changes)
    assert code == 1
    assert MUST_BE_AT_REST in text.rsplit("Type", 1)[1]
    assert_nothing_sent(rig)


# -- 2. the order of refusals --------------------------------------------------------------


def test_order_unknown_robot_before_the_terminal(rig: Rig) -> None:
    code, text = rig.run(robot="nope", tty=False)
    assert code == 1
    assert 'There is no robot "nope" in config.yaml.' in text
    assert "typed at the PC" not in text


def test_order_unknown_robot_before_the_server(rig: Rig) -> None:
    child = hold_instance(rig.data, need_robot_lock=False)
    try:
        code, text = rig.run(robot="nope")
    finally:
        child.finish()
    assert code == 1
    assert 'There is no robot "nope" in config.yaml.' in text
    assert "Stop the dashboard first." not in text


def test_order_phase_before_the_server_and_the_terminal(make_rig: Callable[..., Rig]) -> None:
    rig = make_rig(phase=1)
    child = hold_instance(rig.data, need_robot_lock=False)
    try:
        code, text = rig.run(tty=False)
    finally:
        child.finish()
    assert code == 1
    assert "before Phase 2 has passed there." in text
    assert "Stop the dashboard first." not in text
    assert "typed at the PC" not in text


def test_order_server_before_the_terminal(rig: Rig) -> None:
    child = hold_instance(rig.data, need_robot_lock=False)
    try:
        code, text = rig.run(tty=False)
    finally:
        child.finish()
    assert code == 5
    assert "Stop the dashboard first." in text
    assert "typed at the PC" not in text


def test_order_terminal_before_unreachable_ports(rig: Rig) -> None:
    rig.fake.set_listening("dashboard", False)
    rig.fake.set_listening("feedback", False)
    code, text = rig.run(tty=False)
    assert code == 1
    assert "This command must be typed at the PC." in text
    assert "Cannot reach" not in text


def test_order_unreachable_ports_before_the_rest_rule(rig: Rig) -> None:
    rig.fake.set_alarms(controller=[22])
    rig.fake.set_listening("feedback", False)
    code, text = rig.run()
    assert code == 1
    assert "Cannot reach the robot" in text
    assert MUST_BE_AT_REST not in text


def test_order_the_rest_rule_before_the_confirmation(rig: Rig) -> None:
    rig.fake.set_alarms(controller=[22])
    code, text = rig.run("wrong text")
    assert code == 1
    assert MUST_BE_AT_REST in text
    assert "Not confirmed" not in text
    assert "Type" not in text


def test_several_things_wrong_with_the_arm_are_all_named(rig: Rig) -> None:
    rig.fake.set_alarms(controller=[22])
    rig.fake.faults.feedback_field_overrides = {"robot_mode": 7}
    code, text = rig.run()
    assert code == 1
    found = text.split("Found: ", 1)[1]
    assert "22" in found
    assert "7" in found
    assert_nothing_sent(rig)


# -- 3. the good runs ----------------------------------------------------------------------


def assert_good_run(rig: Rig, code: int, text: str, mode: int) -> dict[str, Any]:
    assert code == 0, text
    assert rig.resets() == 1, rig.names()
    assert [c.text for c in rig.fake.received() if c.name == "resetrobot"] == ["ResetRobot()"]
    assert not (set(rig.names()) & MOTION), rig.names()
    assert set(rig.names()) <= {"resetrobot", "geterrorid"}, rig.names()
    for n in range(1, 6):
        assert re.search(rf"^\[PASS\] R0{n} ", text, re.MULTILINE), text
    assert "[FAIL]" not in text
    assert "[WARN]" not in text
    document = rig.result()
    assert document["format_version"] == 1
    assert document["robot_id"] == "cr3"
    assert document["host"] == HOST
    assert isinstance(document["server_version"], str)
    assert re.fullmatch(r"\d{4}-\d\d-\d\dT\d\d:\d\d:\d\dZ", document["started_utc"])
    assert document["mode_before"] == mode
    assert document["enabled_before"] is (mode == 5)
    assert len(document["angles_before_deg"]) == 6
    assert document["angles_before_deg"][0] == pytest.approx(106.075, abs=0.01)
    assert document["command"] == "ResetRobot()"
    assert document["sent"] == "yes"  # ruling 115(d): "unknown" is for a write that did not return
    assert "ResetRobot" in document["reply_raw"]
    assert document["reply_error_id"] == 0
    assert 0 <= document["reply_time_ms"] < 1500
    seen = document["modes_seen"]
    assert [item["mode"] for item in seen] == [mode]
    assert 0 <= seen[0]["first_ms"] < 500
    assert document["mode_after"] == mode
    assert 0 <= document["largest_move_deg"] <= 0.05
    assert document["largest_move_joint"] in range(1, 7)
    assert 0 < document["longest_feedback_gap_ms"] <= 100
    assert document["errors_after"]["controller"] == []
    assert not any(document["errors_after"]["servo"])
    assert document["observation_s"] == pytest.approx(3.0, abs=0.5)
    assert document["interrupted"] is False
    assert [c["id"] for c in document["checks"]] == ["R01", "R02", "R03", "R04", "R05"]
    assert all(c["status"] == "PASS" and c["text"] for c in document["checks"])
    return document


def test_good_run_with_the_arm_disabled(rig: Rig) -> None:
    code, text = rig.run()
    assert_good_run(rig, code, text, 4)
    assert "disabled" in text
    assert "ResetRobot()" in text


def test_good_run_with_the_arm_enabled(make_rig: Callable[..., Rig]) -> None:
    rig = make_rig(enabled=True)
    code, text = rig.run()
    assert_good_run(rig, code, text, 5)
    assert "enabled" in text


def test_only_one_result_file_in_data_reset_check(rig: Rig) -> None:
    code, _text = rig.run()
    assert code == 0
    assert [p.parent for p in rig.results()] == [rig.data / "reset-check"]
    assert not list((rig.data / "reset-check").glob("*.tmp*"))


# -- 4. each check failing on its own ------------------------------------------------------


def line(text: str, check: str) -> str:
    found = [x for x in text.splitlines() if re.match(rf"^\[(PASS|FAIL|WARN)\] {check} ", x)]
    assert len(found) == 1, text
    return found[0]


def statuses(document: dict[str, Any]) -> dict[str, str]:
    return {c["id"]: c["status"] for c in document["checks"]}


def test_r01_the_reply_carries_an_error_id(rig: Rig) -> None:
    rig.fake.faults.error_id_by_command = {"resetrobot": -1}
    code, text = rig.run()
    assert code == 1
    assert line(text, "R01").startswith("[FAIL] R01 ")
    assert "-1" in line(text, "R01")
    assert rig.resets() == 1
    document = rig.result()
    assert statuses(document)["R01"] == "FAIL"
    assert document["reply_error_id"] == -1
    assert "-1" in document["reply_raw"]
    assert "FAIL" in text.rstrip().splitlines()[-1]


def test_r01_the_reply_names_another_command(rig: Rig) -> None:
    rig.fake.faults.raw_reply_by_command = {"resetrobot": b"0,{},ClearError();"}
    code, text = rig.run()
    assert code == 1
    assert line(text, "R01").startswith("[FAIL] R01 ")
    assert "ClearError" in line(text, "R01")
    assert rig.resets() == 1
    assert statuses(rig.result())["R01"] == "FAIL"


def test_r01_no_reply_at_all_and_never_a_second_command(rig: Rig) -> None:
    rig.fake.faults.silent_commands = frozenset({"resetrobot"})
    code, text = rig.run()
    assert code == 1
    assert line(text, "R01").startswith("[FAIL] R01 ")
    assert "no reply within" in line(text, "R01")
    assert rig.resets() == 1  # never sent again, whatever happened
    document = rig.result()
    assert statuses(document)["R01"] == "FAIL"
    assert document["reply_error_id"] is None


def test_r01_the_connection_closes_on_the_command(rig: Rig) -> None:
    rig.fake.faults.close_on_commands = frozenset({"resetrobot"})
    code, text = rig.run()
    assert code == 1
    assert line(text, "R01").startswith("[FAIL] R01 ")
    assert rig.resets() == 1
    assert statuses(rig.result())["R01"] == "FAIL"


def test_r02_the_arm_moves_after_the_command(rig: Rig) -> None:
    joints = list(rig.fake.snapshot().joints_deg)
    joints[2] += 1.0

    def move() -> None:
        rig.fake.set_joints(joints)

    code, text = rig.run(on_read=rig.when_reset_received(move))
    assert code == 1
    assert line(text, "R02").startswith("[FAIL] R02 ")
    assert "J3" in line(text, "R02")
    document = rig.result()
    assert statuses(document)["R02"] == "FAIL"
    assert document["largest_move_joint"] == 3
    assert document["largest_move_deg"] == pytest.approx(1.0, abs=0.05)
    assert rig.resets() == 1


def test_r02_a_move_inside_the_limit_passes(rig: Rig) -> None:
    joints = list(rig.fake.snapshot().joints_deg)
    joints[0] += 0.03
    code, text = rig.run(on_read=rig.when_reset_received(lambda: rig.fake.set_joints(joints)))
    assert code == 0, text
    assert line(text, "R02").startswith("[PASS] R02 ")


def test_r03_the_mode_ends_different(make_rig: Callable[..., Rig]) -> None:
    rig = make_rig(enabled=True)

    def disable() -> None:
        rig.fake.set_power(powered=True, enabled=False)

    code, text = rig.run(on_read=rig.when_reset_received(disable))
    assert code == 1
    assert line(text, "R03").startswith("[FAIL] R03 ")
    document = rig.result()
    assert statuses(document)["R03"] == "FAIL"
    assert document["mode_before"] == 5
    assert document["mode_after"] == 4
    assert rig.resets() == 1


def test_r03_the_mode_differs_then_returns_is_a_warning(make_rig: Callable[..., Rig]) -> None:
    rig = make_rig(enabled=True)

    def blip() -> None:
        rig.fake.faults.feedback_field_overrides = {"robot_mode": 7}
        rig.after_ticks(4)
        rig.fake.faults.feedback_field_overrides = {}

    code, text = rig.run(on_read=rig.when_reset_received(blip))
    assert code == 0, text
    assert line(text, "R03").startswith("[WARN] R03 ")
    assert "7" in line(text, "R03")
    assert "[FAIL]" not in text
    document = rig.result()
    assert statuses(document)["R03"] == "WARN"
    assert statuses(document) == {
        "R01": "PASS",
        "R02": "PASS",
        "R03": "WARN",
        "R04": "PASS",
        "R05": "PASS",
    }
    assert {item["mode"] for item in document["modes_seen"]} == {5, 7}
    assert document["mode_after"] == 5
    assert rig.resets() == 1


def test_r04_an_alarm_after_the_command(rig: Rig) -> None:
    def alarm() -> None:
        rig.fake.set_alarms(controller=[22])

    code, text = rig.run(on_read=rig.when_reset_received(alarm))
    assert code == 1
    assert line(text, "R04").startswith("[FAIL] R04 ")
    assert "22" in line(text, "R04")
    document = rig.result()
    assert statuses(document)["R04"] == "FAIL"
    assert "22" in json.dumps(document["errors_after"])
    assert rig.resets() == 1


def test_r05_a_feedback_gap_over_100_ms(rig: Rig) -> None:
    def pause() -> None:
        rig.fake.faults.feedback_pause_s = 0.4

    code, text = rig.run(on_read=rig.when_reset_received(pause))
    assert code == 1
    assert line(text, "R05").startswith("[FAIL] R05 ")
    document = rig.result()
    assert statuses(document)["R05"] == "FAIL"
    assert document["longest_feedback_gap_ms"] > 100
    assert rig.resets() == 1


def test_a_failed_run_still_ends_with_the_result_line(rig: Rig) -> None:
    rig.fake.faults.error_id_by_command = {"resetrobot": -1}
    code, text = rig.run()
    assert code == 1
    last = text.rstrip().splitlines()[-1]
    assert "FAIL" in last
    assert "Phase 3" in last


# -- Ctrl+C --------------------------------------------------------------------------------


def test_ctrl_c_while_waiting_for_the_confirmation_sends_nothing(rig: Rig) -> None:
    def interrupt() -> None:
        raise KeyboardInterrupt

    code, _text = rig.run(on_read=interrupt)
    assert code == 130
    assert_nothing_sent(rig)


@pytest.mark.serial  # d: sends the tool Ctrl+C (SIGINT)
def test_ctrl_c_during_the_observation_cuts_it_short(rig: Rig) -> None:
    def interrupt() -> None:
        _thread.interrupt_main()

    code, text = rig.run(on_read=rig.when_reset_received(interrupt))
    assert code == 130, text
    assert rig.resets() == 1
    document = rig.result()
    assert document["interrupted"] is True
    assert document["observation_s"] < 2.5
    assert document["command"] == "ResetRobot()"


@pytest.mark.serial  # d: sends the tool Ctrl+C (SIGINT)
def test_ctrl_c_with_the_reply_withheld(rig: Rig) -> None:
    rig.fake.faults.silent_commands = frozenset({"resetrobot"})

    def interrupt() -> None:
        _thread.interrupt_main()

    code, text = rig.run(on_read=rig.when_reset_received(interrupt))
    assert code == 130, text
    assert rig.resets() == 1  # never a second one
    document = rig.result()
    assert document["interrupted"] is True
    assert statuses(document)["R01"] == "FAIL"


# -- 6. the locks --------------------------------------------------------------------------


def test_the_tool_holds_the_locks_while_it_waits(rig: Rig, tmp_path: Path) -> None:
    seen: dict[str, str] = {}

    def probe() -> None:
        same = hold_instance(rig.data, need_robot_lock=True)
        seen["checkout and robot"] = same.status
        same.finish()
        other_data = hold_instance(tmp_path / "other-data", need_robot_lock=True)
        seen["robot lock only"] = other_data.status
        other_data.finish()
        server = hold_instance(rig.data, need_robot_lock=False)
        seen["checkout lock only"] = server.status
        server.finish()

    code, _text = rig.run("no", on_read=probe)
    assert code == 1
    assert seen == {
        "checkout and robot": "busy",
        "robot lock only": "busy",
        "checkout lock only": "busy",
    }
    after = hold_instance(rig.data, need_robot_lock=True)
    try:
        assert after.status == "held"  # released when the tool ended
    finally:
        after.finish()


# -- 5. the diagnostics bundle -------------------------------------------------------------


@pytest.fixture
def two_robot_registry(
    tmp_path: Path, fake_robot_factory: FakeRobotFactory
) -> Iterator[DeviceRegistry]:
    fakes = [fake_robot_factory() for _ in range(2)]
    entries = [
        robot_entry(
            robot_id,
            HOST,
            address={
                "dashboard_port": f.dashboard_port,
                "motion_port": f.motion_port,
                "feedback_port": f.feedback_port,
            },
            alarm_refresh_s=0.5,
        )
        for robot_id, f in zip(("cr3", "cr3-2"), fakes, strict=True)
    ]
    config = make_config(tmp_path / "cfg", config_document(robots=entries))
    registry = DeviceRegistry(
        config,
        grants={"cr3": ALL_CAPABILITIES, "cr3-2": ALL_CAPABILITIES},
        simulated=frozenset({"cr3", "cr3-2"}),
        data_dir=tmp_path / "data",
    )
    registry.start()
    yield registry
    registry.stop()


def test_the_bundle_carries_this_robots_reset_check_files_only(
    two_robot_registry: DeviceRegistry, tmp_path: Path
) -> None:
    import time  # noqa: PLC0415

    folder = tmp_path / "data" / "reset-check"
    folder.mkdir(parents=True)
    files = {
        "cr3-20261118T120000Z.json": '{"robot_id": "cr3", "n": 1}\n',
        "cr3-20261118T130000Z.json": '{"robot_id": "cr3", "n": 2}\n',
        "cr3-2-20261118T120000Z.json": '{"robot_id": "cr3-2", "n": 1}\n',
    }
    for name, text in files.items():
        (folder / name).write_text(text, encoding="utf-8")
    registry = two_robot_registry
    context = DiagnosticsContext(
        config={"config_version": 1},
        ui_build=None,
        instance_id="inst",
        sim=True,
        descriptors={rid: {"id": rid} for rid in registry.robot_ids},
        server_start_ns=time.perf_counter_ns(),
        robot_state_json=lambda snap: {"robot_id": snap.robot_id},
    )
    path = export_diagnostics(registry, data_dir=tmp_path / "data", context=context, note="")
    with zipfile.ZipFile(path) as archive:
        names = set(archive.namelist())
        got = {n: archive.read(n).decode("utf-8") for n in names if "/reset-check/" in n}
    assert got == {
        "robots/cr3/reset-check/cr3-20261118T120000Z.json": files["cr3-20261118T120000Z.json"],
        "robots/cr3/reset-check/cr3-20261118T130000Z.json": files["cr3-20261118T130000Z.json"],
        "robots/cr3-2/reset-check/cr3-2-20261118T120000Z.json": files[
            "cr3-2-20261118T120000Z.json"
        ],
    }


def test_the_bundle_has_no_reset_check_member_without_files(
    two_robot_registry: DeviceRegistry, tmp_path: Path
) -> None:
    import time  # noqa: PLC0415

    registry = two_robot_registry
    context = DiagnosticsContext(
        config={"config_version": 1},
        ui_build=None,
        instance_id="inst",
        sim=True,
        descriptors={rid: {"id": rid} for rid in registry.robot_ids},
        server_start_ns=time.perf_counter_ns(),
        robot_state_json=lambda snap: {"robot_id": snap.robot_id},
    )
    path = export_diagnostics(registry, data_dir=tmp_path / "data", context=context, note="")
    with zipfile.ZipFile(path) as archive:
        assert not [n for n in archive.namelist() if "reset-check" in n]


# -- 7. the wrappers -----------------------------------------------------------------------


@pytest.mark.parametrize(
    ("name", "passes"), [("reset_check.sh", '"$@"'), ("reset_check.bat", "%*")]
)
def test_the_wrappers_call_the_tool_and_pass_arguments_through(name: str, passes: str) -> None:
    text = (REPO_ROOT / "scripts" / name).read_text(encoding="utf-8")
    assert "-m backend.tools.reset_check" in text
    assert passes in text
    assert text.count("backend.tools.reset_check") == 1
    assert "backend.tools.reset_check" in text.split(passes)[0].splitlines()[-1]
