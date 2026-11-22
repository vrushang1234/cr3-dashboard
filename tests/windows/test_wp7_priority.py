"""WP7 (`M7-hardening.md` 11.3): priority classes (ruling 31).

The server is started with `--sim` and `process_priority` set to `normal`, `above_normal` and
`high`. `doctor` (D15) reports the class in force in the server; the simulator child's class is
read through `platform_support.process_priority`. Each must equal the setting.

Off Windows the same run records what `doctor` says (the setting, "not applicable on this system")
and asserts exactly that. Windows-only lines: the two class assertions.

The row also names "the health route". It carries no priority field (the class is reported by
`doctor` D15, the self-test result and the diagnostics bundle), so the probe reads `doctor`.
Reported as a gap in the row.
"""

from __future__ import annotations

import json
from collections.abc import Iterator
from pathlib import Path

import pytest

from backend.core.platform_support import process_priority
from tests.coreutil import config_document, robot_entry, write_config
from tests.integration.test_doctor_robot import _robot_lock as _doctor_robot_lock  # noqa: F401
from tests.integration.test_doctor_robot import report
from tests.integration.test_priority_reported import descendants_of
from tests.integration.test_server_process import ServerProcess
from tests.support import wait_until
from tests.windows.probeutil import WINDOWS, Probe

pytestmark = pytest.mark.serial  # b: measures what the system reports and records it


@pytest.fixture
def started() -> Iterator[list[ServerProcess]]:
    processes: list[ServerProcess] = []
    yield processes
    for process in processes:
        process.kill()


@pytest.mark.parametrize("setting", ["normal", "above_normal", "high"])
def test_the_class_in_force_equals_the_setting(
    tmp_path: Path, started: list[ServerProcess], setting: str, probe: Probe
) -> None:
    config = write_config(
        tmp_path / "cfg" / "config.yaml",
        config_document(
            robots=[robot_entry("r0", "127.0.0.1")],
            server={"data_dir": str(tmp_path / "data"), "process_priority": setting},
        ),
    )
    server = ServerProcess(tmp_path, "--sim", config=config)
    started.append(server)
    server.wait_healthy()
    info = json.loads((server.data_dir / "state" / "server.json").read_text(encoding="utf-8"))
    _code, checks, _doc = report(["--config", str(config), "--no-robot"])
    d15 = checks["D15"]
    probe.record("doctor_d15_status", d15["status"])
    probe.record("doctor_d15_message", d15["message"])
    if not WINDOWS:
        assert d15["status"] == "INFO"
        assert d15["message"] == f"{setting}; not applicable on this system"
        return
    real_pid = int(info["pid"])  # Windows only from here
    simulators: list[int] = []

    def found() -> bool:
        simulators[:] = descendants_of(real_pid)
        return bool(simulators)

    wait_until(found, 10.0, "a simulator process below the server")
    server_class = process_priority(real_pid)
    sim_classes = sorted({process_priority(pid) for pid in simulators})
    probe.record("server_class", server_class)
    probe.record("simulator_classes", ", ".join(sim_classes))
    assert d15["status"] == "PASS", d15
    assert server_class == setting
    assert sim_classes == [setting]
