"""T2.10 criteria 1 and 6: `doctor` (tools.md 5), against a fake robot and with `--no-robot`."""

from __future__ import annotations

import contextlib
import io
import json
from collections.abc import Sequence
from pathlib import Path
from typing import Any

import pytest

from backend.sim import FakeRobot, TcpModeFault
from backend.tools import doctor
from tests.childproc import hold_instance
from tests.coreutil import config_document, robot_entry, write_config

IDS = [f"D{n:02d}" for n in range(1, 16)]


def fake_runner(argv: Sequence[str], cwd: Path | None) -> int:  # noqa: ARG001
    """git and node are not needed here; print what the real commands would."""
    text = " ".join(argv)
    if "--version" in argv and argv[0] == "node":
        print("v26.3.0")
    elif "--version" in argv and argv[0] == "npm":
        print("11.0.0")
    elif "rev-parse" in text:
        print("0" * 40)
    elif "symbolic-ref" in text:
        print("main")
    elif "describe" in text:
        return 128
    return 0


def run_doctor(argv: list[str]) -> tuple[int, str]:
    out = io.StringIO()
    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(out):
        code = doctor.main(argv, run=fake_runner)
    text = out.getvalue()
    assert "Traceback" not in text
    assert text.isascii()
    return code, text


def report(argv: list[str]) -> tuple[int, dict[str, dict[str, Any]], dict[str, Any]]:
    code, text = run_doctor([*argv, "--json"])
    document = json.loads(text)
    return code, {c["id"]: c for c in document["checks"]}, document


def config_for(tmp_path: Path, fake: FakeRobot | None, *, data: Path | None = None) -> Path:
    if fake is None:
        entry = robot_entry("cr3", "127.0.0.1")
    else:
        entry = robot_entry(
            "cr3",
            "127.0.0.1",
            address={
                "dashboard_port": fake.dashboard_port,
                "motion_port": fake.motion_port,
                "feedback_port": fake.feedback_port,
            },
        )
    document = config_document(robots=[entry], server={"data_dir": str(data or tmp_path / "data")})
    return write_config(tmp_path / "config.yaml", document)


@pytest.fixture(autouse=True)
def _robot_lock(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("CR3_ROBOT_LOCK_PATH", str(tmp_path / "robot.lock"))


def test_json_report_has_every_check_in_order(tmp_path: Path) -> None:
    _code, checks, document = report(["--config", str(config_for(tmp_path, None)), "--no-robot"])
    assert document["format_version"] == 1
    assert "verdict" in document
    assert list(checks) == IDS
    for check in checks.values():
        assert set(check) >= {"id", "title", "status", "message"}
        assert check["status"] in ("PASS", "WARN", "FAIL", "INFO", "SKIP")
        assert check["message"].isascii()


def test_no_robot_skips_d12_to_d14_and_touches_nothing(
    tmp_path: Path, fake_robot: FakeRobot
) -> None:
    _, checks, _ = report(["--config", str(config_for(tmp_path, fake_robot)), "--no-robot"])
    for check_id in ("D12", "D13", "D14"):
        assert checks[check_id]["status"] == "SKIP"
    assert fake_robot.snapshot().connections_total == {"dashboard": 0, "motion": 0, "feedback": 0}
    assert checks["D06"]["status"] in ("PASS", "INFO")


def test_the_robot_checks_pass_against_a_fake_robot_and_send_only_robot_mode(
    tmp_path: Path, fake_robot: FakeRobot
) -> None:
    _, checks, _ = report(["--config", str(config_for(tmp_path, fake_robot))])
    for check_id in ("D12", "D13", "D14"):
        assert checks[check_id]["status"] == "PASS", checks[check_id]
    assert {r.name for r in fake_robot.received()} == {"robotmode"}
    totals = fake_robot.snapshot().connections_total
    assert totals["motion"] == 0
    # every socket is closed before it returns
    from tests.support import wait_until  # noqa: PLC0415

    wait_until(
        lambda: sum(fake_robot.snapshot().connections_open.values()) == 0, 5.0, "sockets closed"
    )


def test_a_robot_not_in_tcp_mode_fails_d13(tmp_path: Path, fake_robot: FakeRobot) -> None:
    fake_robot.faults.tcp_mode = TcpModeFault.ERROR_REPLY
    code, checks, _ = report(["--config", str(config_for(tmp_path, fake_robot))])
    assert checks["D13"]["status"] == "FAIL"
    assert code == 1
    assert {r.name for r in fake_robot.received()} <= {"robotmode"}


def test_a_closed_port_fails_d12_with_an_instruction(tmp_path: Path, fake_robot: FakeRobot) -> None:
    fake_robot.set_listening("dashboard", False)
    _, checks, _ = report(["--config", str(config_for(tmp_path, fake_robot))])
    assert checks["D12"]["status"] == "FAIL"
    assert checks["D12"]["message"]


def test_an_invalid_configuration_fails_d06_and_skips_the_robot_checks(tmp_path: Path) -> None:
    path = tmp_path / "config.yaml"
    path.write_text("config_version: 1\nrobots: []\nserver: {port: 80}\n", encoding="utf-8")
    code, checks, _ = report(["--config", str(path)])
    assert checks["D06"]["status"] == "FAIL"
    assert code == 1
    assert "server.port" in checks["D06"]["message"] or "robots" in checks["D06"]["message"]
    for check_id in ("D12", "D13", "D14"):
        assert checks[check_id]["status"] == "SKIP"


def test_a_missing_configuration_fails_d06(tmp_path: Path) -> None:
    _, checks, _ = report(["--config", str(tmp_path / "absent.yaml"), "--no-robot"])
    assert checks["D06"]["status"] == "FAIL"


def test_while_a_server_runs_the_robot_checks_are_skipped_and_nothing_connects(
    tmp_path: Path, fake_robot: FakeRobot
) -> None:
    data = tmp_path / "data"
    child = hold_instance(data, need_robot_lock=False, port=9)  # nothing answers /health on port 9
    try:
        assert child.status == "held"
        _, checks, _ = report(["--config", str(config_for(tmp_path, fake_robot, data=data))])
    finally:
        child.finish()
    for check_id in ("D12", "D13", "D14"):
        assert checks[check_id]["status"] == "SKIP"
    assert checks["D08"]["status"] == "FAIL"  # the lock is held but health does not answer
    assert fake_robot.snapshot().connections_total == {"dashboard": 0, "motion": 0, "feedback": 0}


def test_a_data_directory_that_cannot_be_written_fails_d07(tmp_path: Path) -> None:
    blocker = tmp_path / "blocked"
    blocker.write_text("x", encoding="utf-8")
    path = config_for(tmp_path, None, data=blocker / "data")
    _, checks, _ = report(["--config", str(path), "--no-robot"])
    assert checks["D07"]["status"] == "FAIL"


def test_the_phase_lock_check_reads_the_file(tmp_path: Path) -> None:
    from backend.session.phase_lock import PhaseRecord, phase_lock_path, write_phase_lock  # noqa: PLC0415

    data = tmp_path / "data"
    write_phase_lock(data, [PhaseRecord("cr3", "127.0.0.1", 1, ())])
    _, checks, _ = report(["--config", str(config_for(tmp_path, None, data=data)), "--no-robot"])
    assert checks["D10"]["status"] in ("PASS", "INFO")
    assert "Phase 1 passed" in checks["D10"]["message"]
    assert "Phase 2" in checks["D10"]["message"]
    phase_lock_path(data).write_text("{broken", encoding="utf-8")
    _, checks, _ = report(["--config", str(config_for(tmp_path, None, data=data)), "--no-robot"])
    assert checks["D10"]["status"] == "FAIL"
    assert phase_lock_path(data).read_text(encoding="utf-8") == "{broken"  # doctor changes nothing


def test_the_text_report_is_one_line_per_check(tmp_path: Path) -> None:
    _, text = run_doctor(["--config", str(config_for(tmp_path, None)), "--no-robot"])
    lines = [line for line in text.splitlines() if line.startswith("[")]
    assert [line.split()[1] for line in lines] == IDS
    assert all(
        line.startswith(("[PASS]", "[WARN]", "[FAIL]", "[INFO]", "[SKIP]")) for line in lines
    )
