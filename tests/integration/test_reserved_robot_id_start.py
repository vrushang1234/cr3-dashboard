"""Ruling 150(c), through the server's start (T7.16b): a configuration with a reserved Windows
device name as a robot id is refused before anything runs.

`python -m backend.api` exits 4 (the configuration's exit code, as for any invalid configuration),
says on its console which id is refused and why, opens no port, and prints no traceback.
"""

from __future__ import annotations

import socket
import subprocess
import sys
from pathlib import Path

import pytest

from tests.coreutil import config_document, robot_entry, write_config

REPO_ROOT = Path(__file__).resolve().parents[2]
EXIT_CONFIG = 4


def _free_port() -> int:
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        return int(probe.getsockname()[1])


def _start(tmp_path: Path, robot_id: str) -> subprocess.CompletedProcess[str]:
    config = write_config(
        tmp_path / "cfg" / "config.yaml", config_document(robots=[robot_entry(robot_id)])
    )
    return subprocess.run(
        [
            sys.executable,
            "-m",
            "backend.api",
            "--sim",
            "--port",
            str(_free_port()),
            "--data-dir",
            str(tmp_path / "data"),
            "--config",
            str(config),
        ],
        cwd=REPO_ROOT,
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=60,
        check=False,
        stdin=subprocess.DEVNULL,
    )


@pytest.mark.parametrize("robot_id", ["aux", "com1", "lpt9"])
def test_the_server_refuses_to_start_with_a_reserved_robot_id(
    tmp_path: Path, robot_id: str
) -> None:
    done = _start(tmp_path, robot_id)
    output = done.stdout + done.stderr
    assert done.returncode == EXIT_CONFIG, output
    assert f'"{robot_id}"' in output, output
    assert "reserved Windows device name" in output, output
    assert "Traceback" not in output, output
    assert not (tmp_path / "data" / "robots").exists(), "something was written before the refusal"
