"""A characterisation run against fake robots, and the diagnostics bundle it produces (T5.8).

`make_bundle` runs the jogs of `motion.md` 16 (joint, direction, speed fraction: 48 cells) on
four fake robots at once, one speed fraction per robot, through the real core, exports a real
diagnostics zip, and puts the four robots' records into the member of robot `r0`, which is the one
the tool reads. Nothing is faked: every record was made by `MotionLoop` against the fake follower.
"""

from __future__ import annotations

import contextlib
import io
import json
import sys
import threading
import time
import zipfile
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from backend.core.diagnostics import DiagnosticsContext, export_diagnostics
from backend.core.state_machine import CommandKind, RobotState
from backend.sim import FakeRobot
from backend.tools import characterise
from tests.coreutil import config_document, robot_entry, write_config
from tests.motionutil import (
    JOG_CAP_DEG_S,
    WIDE_LIMITS,
    fake_config,
    motion_registry,
    new_id,
)
from tests.phase2 import command
from tests.support import wait_until

FRACTIONS = (0.05, 0.25, 0.5, 1.0)
HOLD_S = 1.5  # leaves at least 1.0 s at cruise after the ramp (motion.md 16)


@dataclass
class Bundle:
    zip_path: Path
    tau_factor: float
    records: list[dict[str, Any]]
    config_path: Path
    data_dir: Path


def _wait_idle(registry: Any, robot_id: str) -> None:
    wait_until(
        lambda: (
            registry.snapshot(robot_id).control.motion is None
            and registry.snapshot(robot_id).control.at_rest
            and registry.snapshot(robot_id).state is RobotState.ENABLED_IDLE
        ),
        40.0,
        f"{robot_id} idle",
    )


def _jog_run(registry: Any, robot_id: str, fraction: float, hold_s: float) -> None:
    """Joint 1 to 6, both directions, at one speed fraction: 12 released jogs."""
    registry.submit(command(CommandKind.SET_SPEED, robot_id, fraction=fraction))
    for joint in range(1, 7):
        for direction in (1, -1):
            motion_id = new_id()
            result = registry.submit(
                command(
                    CommandKind.JOG_START,
                    robot_id,
                    motion_id=motion_id,
                    joint=joint,
                    direction=direction,
                    effective_ns=time.perf_counter_ns(),
                    late=False,
                )
            )
            assert result.accepted, (robot_id, joint, direction, result.code)
            end = time.perf_counter() + hold_s
            while time.perf_counter() < end:
                registry.submit(
                    command(
                        CommandKind.MOTION_HEARTBEAT,
                        robot_id,
                        motion_id=motion_id,
                        effective_ns=time.perf_counter_ns(),
                    )
                )
                time.sleep(0.1)
            registry.submit(
                command(CommandKind.MOTION_STOP, robot_id, motion_id=motion_id, reason="released")
            )
            _wait_idle(registry, robot_id)


def make_bundle(tmp_path: Path, tau_factor: float, *, hold_s: float = HOLD_S) -> Bundle:
    """Run the 48 jogs on four fake robots, export diagnostics, merge the records into `r0`."""
    fakes: list[FakeRobot] = [FakeRobot(fake_config(WIDE_LIMITS)) for _ in FRACTIONS]
    for fake in fakes:
        fake.faults.follower_tau_factor = tau_factor
        fake.start()
    registry = motion_registry(tmp_path, fakes)
    errors: list[BaseException] = []
    try:
        registry.start()
        for i in range(len(fakes)):
            rid = f"r{i}"
            wait_until(lambda rid=rid: registry.snapshot(rid).state is RobotState.DISABLED, 8.0)
            wait_until(lambda rid=rid: registry.snapshot(rid).control.at_rest, 8.0)
            assert registry.submit(command(CommandKind.ENABLE, rid, confirmation_ok=True)).accepted
        for i in range(len(fakes)):
            rid = f"r{i}"
            wait_until(lambda rid=rid: registry.snapshot(rid).state is RobotState.ENABLED_IDLE, 8.0)
            wait_until(lambda rid=rid: registry.snapshot(rid).motion_link.state.value == "up", 8.0)

        def worker(i: int) -> None:
            try:
                _jog_run(registry, f"r{i}", FRACTIONS[i], hold_s)
            except BaseException as exc:  # noqa: BLE001 - re-raised below, in the test thread
                errors.append(exc)

        threads = [threading.Thread(target=worker, args=(i,), daemon=True) for i in range(4)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join(120.0)
        if errors:
            raise errors[0]
        context = DiagnosticsContext(
            config={"config_version": 1},
            ui_build=None,
            instance_id="inst",
            sim=True,
            descriptors={rid: {"id": rid} for rid in registry.robot_ids},
            server_start_ns=time.perf_counter_ns() - 10**12,
            robot_state_json=lambda snap: {"robot_id": snap.robot_id},
        )
        source = export_diagnostics(
            registry, data_dir=tmp_path / "data", context=context, note="characterisation"
        )
    finally:
        registry.stop()
        for fake in fakes:
            fake.stop()
    rows: list[dict[str, Any]] = []
    with zipfile.ZipFile(source) as archive:
        members = {name: archive.read(name) for name in archive.namelist()}
    for rid in ("r0", "r1", "r2", "r3"):
        text = members[f"robots/{rid}/motion_records.jsonl"].decode("utf-8")
        rows += [json.loads(line) for line in text.splitlines() if line.strip()]
    # Ruling 94(c): `characterise report` uses only a real robot's records of one server run. The
    # fake robots here stand for one real robot in one deliberate session, so their records are
    # given the fields such a session writes (not simulated, one server instance); everything
    # else (host, cap, reach, payload, the measurements) is as the core recorded it.
    for row in rows:
        row["simulated"] = False
        row["server_instance_id"] = "inst"
    merged = "".join(json.dumps(row) + "\n" for row in rows)
    members["robots/r0/motion_records.jsonl"] = merged.encode("utf-8")
    out = tmp_path / f"characterisation-tau{tau_factor:g}.zip"
    with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as archive:
        for name, data in members.items():
            archive.writestr(name, data)
    return Bundle(out, tau_factor, rows, tmp_path / "config.yaml", tmp_path / "data")


def cap_for(fraction: float) -> float:
    return fraction * JOG_CAP_DEG_S


class Tty(io.StringIO):
    """Standard input as a terminal would give it (the phase tool's tests do the same)."""

    def isatty(self) -> bool:
        return True


def run_tool(
    argv: list[str],
    monkeypatch: Any,
    typed: str | None = None,
    *,
    tty: bool = True,
) -> tuple[int, str]:
    """Run `backend.tools.characterise.main(argv)` with `typed` on its standard input."""
    stdin = Tty((typed or "") + "\n") if tty else io.StringIO((typed or "") + "\n")
    monkeypatch.setattr(sys, "stdin", stdin)
    out = io.StringIO()
    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(out):
        code = characterise.main(argv)
    text = out.getvalue()
    assert "Traceback" not in text
    assert text.isascii()
    return code, text


def write_tool_config(folder: Path, robot_id: str = "r0", host: str = "127.0.0.1") -> Path:
    """A configuration with one robot and an absolute data folder inside `folder`."""
    document = config_document(
        robots=[robot_entry(robot_id, host)], server={"data_dir": str(folder / "data")}
    )
    return write_config(folder / "config.yaml", document)
