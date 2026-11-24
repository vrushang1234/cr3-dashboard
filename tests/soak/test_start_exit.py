"""S3, start and exit (M7 section 8.4): the server started with ``--sim`` and ended again, many
times, one scene and one way of ending in turn, every cycle judged.

    SOAK_CYCLES=200 python -m pytest tests/soak/test_start_exit.py -m soak -n 0 -p no:cacheprovider

``SOAK_CYCLES`` (200) and ``SOAK_OUT`` (``data/soak/``). Scenes in turn: nothing; a jog running;
drag mode ours; a gripper holding an object. Ends in turn: Ctrl+C (SIGINT) and the termination
signal (SIGTERM); Windows' Ctrl+Break and the closing of the console window are the bench PC's
(`tests/windows`), not made here.

Per cycle, from outside the process:

* it is gone at most 4.5 s after the request (`session.md` 10.1 and 10.2);
* no ``server.json``, no held instance lock and no child process (the fake robots) remain;
* the next start listens within 10 s;
* from the server's own log of what it sent to the robot after the request (the console lines
  ``exchange: <Command>(...)``): the arm was disabled (`DisableRobot`), drag mode was ended
  (`StopDrag`) when it was on, and with a gripper connected exactly one `ModbusClose` and no
  register write (`SetHoldRegs`) went out.

What this cannot do (a finding on section 8.4, reported with T7.8): with ``--sim`` the fake robot
is a child of the server and ends with it, so "the fake arm reads disabled and not in drag mode"
and "the fake robot holds no Modbus master after the exit" cannot be read from the fake after the
exit. They are judged from the commands the server sent, which is what the fake would have
answered, not from the fake's own state.
"""

# ruff: noqa: PLC0415
from __future__ import annotations

import os
import re
import signal
import time
from pathlib import Path
from typing import Any

import pytest

from tests.soak.session import Client, StepFailed
from tests.soakutil import PYTHON, Criterion, Result, ServerProcess, Sim, ui_dir_for

SCENES = ("nothing", "jog", "drag", "gripper")
ENDS = ("sigint", "sigterm")
EXIT_LIMIT_S = 4.5
LISTEN_LIMIT_S = 10.0
_EXCHANGE = re.compile(r"exchange: (\w+)\(")


def _commands_after(text: str) -> list[str]:
    return _EXCHANGE.findall(text)


def lock_free(data_dir: Path) -> bool:
    """True when nobody holds ``state/server.lock`` (a non-blocking attempt, released at once)."""
    path = data_dir / "state" / "server.lock"
    if not path.exists():
        return True
    if os.name == "nt":  # pragma: no cover - the bench PC's
        import msvcrt

        with path.open("a+b") as handle:
            try:
                msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
            except OSError:
                return False
            msvcrt.locking(handle.fileno(), msvcrt.LK_UNLCK, 1)
            return True
    import fcntl

    with path.open("a+b") as handle:
        try:
            fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            return False
        fcntl.flock(handle, fcntl.LOCK_UN)
        return True


def stray_pids() -> set[int]:
    """Processes that look like a server or a fake robot (Linux): the command line has
    ``backend.api`` or ``backend.sim``. Taken before a start and after the exit."""
    found: set[int] = set()
    if os.name == "nt":
        return found
    for entry in Path("/proc").iterdir():
        if not entry.name.isdigit():
            continue
        try:
            text = (entry / "cmdline").read_bytes().decode("utf-8", "replace")
        except OSError:
            continue
        if "backend.api" in text or "backend.sim" in text:
            found.add(int(entry.name))
    return found


def one_cycle(
    index: int, work: Path, scene: str, end: str, ui: Path | None, inject: str = ""
) -> dict[str, Any]:
    """One start, scene and exit. Whatever raises out of it, the server it started is gone."""
    known = stray_pids()
    server = ServerProcess(work / f"c{index}", ui_dir=ui, robots=("cr3",), inject=inject)
    record: dict[str, Any] = {"cycle": index, "scene": scene, "end": end, "problems": []}
    problems: list[str] = record["problems"]
    record["listen_s"] = round(server.start(), 3)  # a failed start leaves nothing
    try:
        return _cycle_after_start(server, record, problems, known, scene, end)
    except BaseException:
        server.abort()
        raise


def _cycle_after_start(
    server: ServerProcess,
    record: dict[str, Any],
    problems: list[str],
    known: set[int],
    scene: str,
    end: str,
) -> dict[str, Any]:
    if record["listen_s"] > LISTEN_LIMIT_S:
        problems.append(f"listened after {record['listen_s']} s")
    client = Client(server, "s3")
    sim = Sim(server)
    children: list[int] = []
    gripper = scene == "gripper"
    drag = scene == "drag"
    enabled = scene != "nothing"
    try:
        client.lock("cr3")
        if gripper:  # Connect gripper is accepted only with the arm disabled (api.md 4)
            client.post("/robots/cr3/end-effector/connect")
            client.until(
                lambda: client.state("cr3")["end_effector"]["comms"] == "ok", 10.0, "gripper"
            )
        client.enable("cr3")
        if scene == "jog":
            client.start_motion("cr3", {"kind": "joint_jog", "joint": 6, "direction": -1})
            time.sleep(1.0)
        elif drag:
            token = client.confirm("cr3", "drag_start")
            client.post("/robots/cr3/drag/start", confirm_token=token)
            client.wait_state("cr3", ("drag",), 10.0)
        elif gripper:
            token = client.confirm("cr3", "gripper_home")
            client.post("/robots/cr3/end-effector/home", confirm_token=token)
            client.until(lambda: bool(client.state("cr3")["end_effector"]["homed"]), 20.0, "homed")
            sim.call("cr3", "set_gripper_object", width_permille=400)
            client.post("/robots/cr3/end-effector/move", opening_permille=0)
            client.until(
                lambda: client.state("cr3")["end_effector"]["grasp"] in ("holding", "at_target"),
                10.0,
                "grasp",
            )
        children = server.children()
    except (StepFailed, Exception) as exc:  # noqa: BLE001 - recorded; the cycle goes on
        problems.append(f"scene did not start: {exc!r}")
    before = len(server.stderr_text())
    sim.close()
    began = time.perf_counter()
    assert server.proc is not None
    server.proc.send_signal(signal.SIGINT if end == "sigint" else signal.SIGTERM)
    try:
        server.proc.wait(EXIT_LIMIT_S + 6.0)
    except Exception:  # noqa: BLE001
        server.proc.kill()
        server.proc.wait(5.0)
        problems.append("the process had to be killed")
    record["exit_s"] = round(time.perf_counter() - began, 3)
    client.close()
    if record["exit_s"] > EXIT_LIMIT_S:
        problems.append(f"exit took {record['exit_s']} s (limit {EXIT_LIMIT_S})")
    server.stop()
    sent = _commands_after(server.stderr_text()[before:])
    record["sent_after_request"] = sent
    if enabled and "DisableRobot" not in sent and not any("Disable" in c for c in sent):
        problems.append("no DisableRobot after the request")
    if drag and "StopDrag" not in sent:
        problems.append("drag mode was not ended (no StopDrag)")
    if gripper:
        closes = sent.count("ModbusClose")
        if closes != 1:
            problems.append(f"{closes} ModbusClose after the request (want exactly 1)")
        if "SetHoldRegs" in sent:
            problems.append("a register write after the request")
    if (server.data_dir / "state" / "server.json").exists():
        problems.append("server.json remains")
    if not lock_free(server.data_dir):
        problems.append("the instance lock is still held")
    left = [pid for pid in children if Path(f"/proc/{pid}").exists()] if os.name != "nt" else []
    time.sleep(0.3)
    left += sorted(p for p in stray_pids() - known - set(left) if Path(f"/proc/{p}").exists())
    if left:
        problems.append(f"child processes remain: {left}")
    return record


def run_s3(cycles: int, out_dir: Path, work: Path, inject: str = "") -> Result:
    result = Result(
        "S3", {"cycles": cycles, "scenes": SCENES, "ends": ENDS, "inject": inject}, out_dir
    )
    ui = ui_dir_for(page=False, scratch=work)  # S3 never drives the page: a stub build
    records: list[dict[str, Any]] = []
    for index in range(cycles):
        scene, end = SCENES[index % len(SCENES)], ENDS[(index // len(SCENES)) % len(ENDS)]
        try:
            records.append(one_cycle(index, work, scene, end, ui, inject))
        except Exception as exc:  # noqa: BLE001
            records.append(
                {"cycle": index, "scene": scene, "end": end, "problems": [f"harness: {exc!r}"]}
            )
            result.harness_error = repr(exc)
    result.extra["cycles"] = records
    bad = [r for r in records if r["problems"]]
    exits = [r["exit_s"] for r in records if "exit_s" in r]
    listens = [r["listen_s"] for r in records if "listen_s" in r]
    result.criteria = [
        Criterion(
            1,
            "every cycle: gone within 4.5 s; no server.json, lock or child left; "
            "disable, drag end, one ModbusClose and no register write as the scene needs",
            "0 cycles with a problem",
            f"{len(bad)} of {len(records)} cycles with a problem"
            + ("" if not bad else f"; first: cycle {bad[0]['cycle']} {bad[0]['problems']}"),
            "PASS" if not bad else "FAIL",
        ),
        Criterion(
            2,
            "longest exit; longest start until listening",
            "<= 4.5 s; <= 10 s",
            f"{max(exits, default=0):.3f} s; {max(listens, default=0):.3f} s",
            "PASS"
            if exits and max(exits) <= EXIT_LIMIT_S and max(listens) <= LISTEN_LIMIT_S
            else "FAIL",
        ),
        Criterion(
            3,
            "the run reached its cycles; the harness raised nothing",
            f"{cycles} cycles",
            f"{len(records)} cycles; {result.harness_error or 'no exception'}",
            "PASS" if len(records) == cycles and result.harness_error is None else "FAIL",
        ),
    ]
    return result


@pytest.mark.soak
@pytest.mark.timeout(60 * 60 * 24)
def test_start_exit_soak(tmp_path: Path) -> None:
    cycles = int(os.environ.get("SOAK_CYCLES", "200"))
    out = Path(os.environ.get("SOAK_OUT", "data/soak"))
    result = run_s3(cycles, out, tmp_path)
    path = result.write()
    print(f"\nS3 {result.verdict}: {path}")
    for c in result.criteria:
        print(f"{c.number} {c.status} {c.figure}: {c.measured}")
    assert result.harness_error is None


@pytest.mark.slow
@pytest.mark.timeout(300)
def test_start_exit_gate(tmp_path: Path) -> None:
    """The harness for S3 in the gate: 4 cycles (every scene once), 2 minutes at most."""
    result = run_s3(4, tmp_path / "out", tmp_path)
    path = result.write()
    assert path.with_suffix(".txt").is_file()
    assert result.harness_error is None
    assert [c.number for c in result.criteria] == [1, 2, 3]
    assert PYTHON
