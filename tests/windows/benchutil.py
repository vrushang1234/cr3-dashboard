"""A real server process on a fake robot that runs in the test process, and the five scenes of the
console probes (`docs/tasks/M7-hardening.md` 11.3, WP1 to WP3).

The fake robot is in this process so that it outlives the server and its record can be read after
the server has ended (as `tests/integration/test_kill_server.py` does). The server is started
without `--sim`, with a phase lock of `passed: 4` for the robot and the robot lock in a temporary
file. How the server's console is made, and how it is told to end, are the only platform lines:
`start_server` (the creation flags) and `ask_to_close` (the close message).
"""

from __future__ import annotations

import contextlib
import hashlib
import json
import os
import re
import signal
import subprocess
import sys
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import httpx

from backend.session.phase_lock import PhaseRecord, write_phase_lock
from backend.sim import FakeRobot, FakeRobotConfig
from tests.coreutil import config_document, robot_entry, write_config
from tests.integration.test_kill_server import Jog
from tests.motionrig import LIMITS_DEG
from tests.portutil import free_port
from tests.serverutil import BASE
from tests.support import wait_until
from tests.uibuildutil import write_build
from tests.wsutil import WsClient, control

REPO_ROOT = Path(__file__).resolve().parents[2]
WINDOWS = sys.platform == "win32"
SCENES = ("idle", "jog", "drag", "gripper", "stopdrag_unanswered")


def fake_config() -> FakeRobotConfig:
    """Slow operations 20 times faster; joint limits for drag mode; the gripper uninitialised."""
    return FakeRobotConfig(
        time_scale=20.0, joint_limits_deg=tuple((float(a), float(b)) for a, b in LIMITS_DEG)
    )


@dataclass
class Ended:
    """What the end of the server looked like from outside."""

    seconds_s: float  # from the end request to the end of the process
    exit_code: int | None  # None: it did not end (it was killed)
    last_log_line: str  # the message of the last line of data/logs/server.jsonl


class ServerBench:
    """The fake robot, the configuration and the data directory, and one server process."""

    def __init__(self, tmp_path: Path, fake: FakeRobot, *, gripper: bool = False) -> None:
        self.tmp_path = tmp_path
        self.fake = fake
        extra: dict[str, Any] = {"joint_limits_deg": [list(pair) for pair in LIMITS_DEG]}
        if gripper:
            extra["end_effector"] = {"driver": "dh_ag145"}
        entry = robot_entry(
            "r0",
            "127.0.0.1",
            address={
                "dashboard_port": fake.dashboard_port,
                "motion_port": fake.motion_port,
                "feedback_port": fake.feedback_port,
            },
            reserve_stop_connection=True,
            **extra,
        )
        self.config = write_config(
            tmp_path / "cfg" / "config.yaml",
            config_document(robots=[entry], server={"data_dir": str(tmp_path / "data")}),
        )
        self.data_dir = tmp_path / "data"
        write_phase_lock(self.data_dir, [PhaseRecord("r0", "127.0.0.1", 4, ())])
        self.ui = tmp_path / "ui"
        sha = hashlib.sha256(
            (REPO_ROOT / "backend" / "api" / "openapi.json").read_bytes()
        ).hexdigest()
        write_build(self.ui, sha=sha)
        self.port = free_port()
        self.log_path = tmp_path / "server.out"
        self.proc: subprocess.Popen[bytes] | None = None
        self.token = ""
        self._out: Any = None
        self.tab: WsClient | None = None
        self.jog: Jog | None = None

    @property
    def base(self) -> str:
        return f"http://127.0.0.1:{self.port}"

    def start_server(
        self, *, console: str = "plain", extra_args: tuple[str, ...] = (), launcher: bool = False
    ) -> None:
        """Start `python -m backend.api`. `console` is "plain" (a new session, off Windows), "own"
        (a console window of its own, Windows) or "group" (a process group of its own, Windows).
        With `launcher` the process started is the `start` tool (what `scripts\\start.bat` runs,
        which restarts a server that crashed); on Windows it is `scripts\\start.bat` itself."""
        program = [sys.executable, "-m", "backend.api"]
        if launcher:
            program = [sys.executable, "-m", "backend.tools.start", "--no-browser"]
            if WINDOWS:  # Windows only
                program = ["cmd", "/c", str(REPO_ROOT / "scripts" / "start.bat")]
        command = [
            *program,
            "--port",
            str(self.port),
            "--data-dir",
            str(self.data_dir),
            "--config",
            str(self.config),
            "--ui-dir",
            str(self.ui),
            *extra_args,
        ]
        options: dict[str, Any] = {}
        if WINDOWS:  # Windows only
            flags = {
                "own": subprocess.CREATE_NEW_CONSOLE,
                "group": subprocess.CREATE_NEW_PROCESS_GROUP,
            }
            options["creationflags"] = flags.get(console, 0)
        else:
            options["start_new_session"] = True
        self._out = self.log_path.open("wb")
        self.proc = subprocess.Popen(
            command,
            cwd=REPO_ROOT,
            env={
                **os.environ,
                "CR3_ROBOT_LOCK_PATH": str(self.tmp_path / "robot.lock"),
                "CR3_NO_PAUSE": "1",
            },
            stdout=self._out,
            stderr=subprocess.STDOUT,
            stdin=subprocess.DEVNULL,
            **options,
        )
        self._wait_healthy()
        page = httpx.get(f"{self.base}/", timeout=5.0).text
        found = re.search(r'content="([0-9A-Za-z_\-]{16,})"', page)
        assert found, page[:300]
        self.token = found.group(1)
        wait_until(lambda: self.fake.snapshot().connections_open["dashboard"] >= 1, 10.0, "linked")

    def _wait_healthy(self, timeout_s: float = 30.0) -> None:
        assert self.proc is not None
        deadline = time.perf_counter() + timeout_s
        while time.perf_counter() < deadline:
            assert self.proc.poll() is None, f"the server ended early: {self.output()[-600:]}"
            try:
                if httpx.get(f"{self.base}{BASE}/health", timeout=3.0).status_code == 200:
                    return
            except httpx.HTTPError:
                pass
            time.sleep(0.1)
        raise AssertionError("the server did not come up")

    def output(self) -> str:
        if self._out is not None:
            self._out.flush()
        return self.log_path.read_text(encoding="utf-8", errors="replace")

    def log_tail(self, lines: int = 12) -> str:
        """The last lines of what the server wrote to its console, for a failing test's report."""
        return "\n".join(self.output().splitlines()[-lines:])

    def server_log_last_message(self) -> str:
        path = self.data_dir / "logs" / "server.jsonl"
        if not path.exists():
            return ""
        last = path.read_text(encoding="utf-8", errors="replace").strip().splitlines()[-1:]
        try:
            return str(json.loads(last[0])["msg"]) if last else ""
        except ValueError, KeyError:
            return last[0][:120] if last else ""

    # -- the routes ----------------------------------------------------------------------------

    def rest(self, method: str, path: str, **kw: Any) -> httpx.Response:
        headers = {"X-CR3-Token": self.token, "X-CR3-Client": "tab-a"}
        return httpx.request(
            method, f"{self.base}{BASE}{path}", headers=headers, timeout=10.0, **kw
        )

    def state(self) -> dict[str, Any]:
        body: dict[str, Any] = self.rest("GET", "/robots/r0/state").json()
        return body

    def wait_state(self, name: str, timeout_s: float = 10.0) -> None:
        wait_until(lambda: self.state()["state"] == name, timeout_s, f"state {name}")

    def confirmed(self, action: str, path: str) -> None:
        token = self.rest("POST", "/robots/r0/confirmations", json={"action": action}).json()[
            "token"
        ]
        response = self.rest("POST", path, json={"confirm_token": token})
        assert response.status_code == 202, response.text

    def hold_control(self) -> None:
        shim = type("Shim", (), {"ws_base": f"ws://127.0.0.1:{self.port}", "token": self.token})
        self.tab, _welcome, _states = control(shim, "tab-a")  # type: ignore[arg-type]

    # -- the scenes ----------------------------------------------------------------------------

    def enable(self) -> None:
        wait_until(lambda: self.state()["control"]["at_rest"], 10.0, "at rest")
        self.confirmed("enable", "/robots/r0/enable")
        self.wait_state("enabled_idle")
        wait_until(lambda: self.state()["motion_link"]["state"] == "up", 10.0, "motion up")

    def set_scene(self, scene: str) -> None:
        """Bring the arm into one of `SCENES` (the server already runs and is linked)."""
        self.hold_control()
        if scene == "gripper":  # Connect gripper is allowed only while disabled or unclaimed
            wait_until(lambda: self.state()["control"]["at_rest"], 10.0, "at rest")
            connected = self.rest("POST", "/robots/r0/end-effector/connect")
            assert connected.status_code == 202, connected.text
            wait_until(lambda: self.state()["end_effector"]["comms"] == "ok", 8.0, "gripper comms")
        self.enable()
        if scene == "jog":
            assert self.tab is not None
            self.jog = Jog(self.tab).hold()
            assert self.jog.answer["status"] == "started", self.jog.answer
            wait_until(lambda: self.fake.snapshot().servoj_total > 3, 3.0, "ServoJ arriving")
        elif scene in ("drag", "stopdrag_unanswered"):
            wait_until(lambda: self.state()["control"]["at_rest"], 6.0, "at rest")
            self.confirmed("drag_start", "/robots/r0/drag/start")
            self.wait_state("drag")
            if scene == "stopdrag_unanswered":
                self.fake.faults.silent_commands = frozenset({"stopdrag"})
        elif scene == "gripper":
            self.confirmed("gripper_home", "/robots/r0/end-effector/home")
            wait_until(lambda: self.state()["end_effector"]["homed"] is True, 10.0, "gripper homed")
            self.fake.set_gripper_object(500)
            moved = self.rest(
                "POST",
                "/robots/r0/end-effector/move",
                json={"opening_permille": 0, "force_percent": 40},
            )
            assert moved.status_code == 202, moved.text
            wait_until(lambda: self.fake.snapshot().gripper_state == 2, 6.0, "the gripper holding")
        else:
            assert scene == "idle", scene

    # -- the end -------------------------------------------------------------------------------

    def ask_to_close(self, how: str) -> None:
        """Tell the server's console to end it. `how`: "close" (the window closed), "ctrl_c",
        "ctrl_break". Off Windows: SIGTERM for the first, SIGINT for the others."""
        assert self.proc is not None
        if WINDOWS:  # Windows only
            console_event(self.proc.pid, how)
        else:
            self.proc.send_signal(signal.SIGTERM if how == "close" else signal.SIGINT)

    def end(self, how: str, wait_s: float = 12.0) -> Ended:
        assert self.proc is not None
        begin = time.perf_counter()
        self.ask_to_close(how)
        try:
            code: int | None = self.proc.wait(timeout=wait_s)
        except subprocess.TimeoutExpired:
            code = None
        seconds = time.perf_counter() - begin
        if code is None:
            self.proc.kill()
            self.proc.wait(timeout=10)
        return Ended(seconds, code, self.server_log_last_message())

    def cleanup(self) -> None:
        if self.jog is not None:
            self.jog.stop_beating()
        if self.tab is not None:
            with contextlib.suppress(Exception):  # the server may be gone already
                self.tab.close()
        if self.proc is not None and self.proc.poll() is None:
            self.proc.kill()
            self.proc.wait(timeout=10)
        if self._out is not None:
            self._out.close()


def console_event(server_pid: int, how: str) -> None:  # Windows only
    """Send `how` to the console of `server_pid`, as the operator does with the window or keys.

    A helper process attaches to that console. "close" posts `WM_CLOSE` to the console's window
    (as the window's close button does); "ctrl_c" and "ctrl_break" generate the console event.
    Where no visible window exists (a console hosted by Windows Terminal) "close" raises
    `Unsupported`, and the caller skips the probe with that reason.
    """
    script = (
        "import ctypes, sys\n"
        "k = ctypes.WinDLL('kernel32'); u = ctypes.WinDLL('user32')\n"
        "k.FreeConsole()\n"
        "if not k.AttachConsole(int(sys.argv[1])): sys.exit(3)\n"
        "if sys.argv[2] == 'close':\n"
        "    h = k.GetConsoleWindow()\n"
        "    if not h or not u.IsWindowVisible(h): sys.exit(4)\n"
        "    u.PostMessageW(h, 0x0010, 0, 0)\n"  # WM_CLOSE
        "else:\n"
        "    k.SetConsoleCtrlHandler(None, True)\n"
        "    k.GenerateConsoleCtrlEvent(0 if sys.argv[2] == 'ctrl_c' else 1, 0)\n"
    )
    done = subprocess.run([sys.executable, "-c", script, str(server_pid), how], check=False)
    if done.returncode != 0:
        raise Unsupported(f"the console cannot be reached (helper exit {done.returncode})")


class Unsupported(Exception):
    """The probe cannot be made on this PC; the test skips with the reason."""
