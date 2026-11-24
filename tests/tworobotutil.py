"""The shared rig for two robots (T7.7, `docs/tasks/M7-hardening.md` 9.1).

A real server on two fake robots with the values of 9.1, which differ on purpose so that a
command carrying the other robot's value shows in a fake robot's own record:

| | `cr3` | `cr3b` |
|---|---|---|
| `reserve_stop_connection` | true | false |
| payload | 1.3 kg, centre (0, 0, 60) mm | 0.5 kg, centre (0, 0, 30) mm |
| gripper | one (`dh_ag145`) | one (`dh_ag145`) |
| joint limits | wide (`tests/motionutil.WIDE_LIMITS`) | wide |

Every phase is unlocked (the robots are simulated, `session.md` 8.3). What a test judges by is
each fake robot's own record (`record`, `names`, `servoj_times_ns`) and its snapshot.

Two points the specification could not be built as written, found while building this rig and
reported with the tests:

- the joint speed cap is one number for the whole server (`limits.joint_speed_cap_deg_s`,
  `core.md` 2.1), not one per robot; the two arms get different caps through the operator's speed
  setting (`PUT /robots/{id}/speed`, a fraction of the cap): `cr3` at 1.0 (18 deg/s) and `cr3b` at
  0.5 (9 deg/s);
- the first control connection to say `hello` is given every free lock (`session.md` 5), so "client
  1 holds `cr3`, client 2 holds `cr3b`" is made by `hold_split`: client 1 releases `cr3b` and
  client 2 connects after that.
"""

from __future__ import annotations

import itertools
import socket
import threading
import time
from collections.abc import Sequence
from pathlib import Path
from typing import Any

import uvicorn

from backend.api.app import create_app
from backend.api.middleware import WS_MAX_FRAME_BYTES
from backend.api.runtime import RuntimeOptions, ServerRuntime
from backend.sim import FakeRobot, FakeRobotConfig
from backend.sim.records import ReceivedCommand
from tests.coreutil import config_document, make_config, robot_entry
from tests.motionutil import WIDE_LIMITS
from tests.serverutil import ServerRig, request
from tests.support import wait_until
from tests.wsmotion import Tab, post, server_fake

CR3 = "cr3"
CR3B = "cr3b"
ROBOTS = (CR3, CR3B)
CLIENT_1 = "client-one"
CLIENT_2 = "client-two"
CLIENT_3 = "client-three"

# 9.1: the values that differ on purpose.
PAYLOADS: dict[str, tuple[float, float, float, float]] = {
    CR3: (1.3, 0.0, 0.0, 60.0),
    CR3B: (0.5, 0.0, 0.0, 30.0),
}
SPEED_FRACTIONS = {CR3: 1.0, CR3B: 0.5}  # of the one 18 deg/s cap: 18 and 9 deg/s
JOINT_CAPS_DEG_S = {CR3: 18.0, CR3B: 9.0}

SERVOJ = "servoj"
QUERIES = frozenset({"robotmode", "geterrorid"})


def enable_text(robot_id: str) -> str:
    """The `EnableRobot(...)` text that carries `robot_id`'s payload (core.md 7)."""
    mass, x, y, z = PAYLOADS[robot_id]
    return f"EnableRobot({mass:.6f},{x:.6f},{y:.6f},{z:.6f})"


def robot_extra(robot_id: str) -> dict[str, Any]:
    """The `robots[]` values of 9.1, with limits and a gripper."""
    return {
        "reserve_stop_connection": robot_id == CR3,
        "payload": {
            "mass_kg": PAYLOADS[robot_id][0],
            "center_mm": list(PAYLOADS[robot_id][1:]),
        },
        "end_effector": {"driver": "dh_ag145"},
        "joint_limits_deg": [list(pair) for pair in WIDE_LIMITS],
    }


def build_two_robots(
    tmp_path: Path, fake_config: FakeRobotConfig | None = None, *, simulated: bool = True
) -> ServerRig:
    """A running server (uvicorn in a thread) on two started fake robots, `cr3` and `cr3b`, with
    every link up. Stop it with `tests.serverutil.stop_server`, which also stops the fakes."""
    config_of_fake = fake_config if fake_config is not None else server_fake()
    fakes = [FakeRobot(config_of_fake) for _ in ROBOTS]
    for fake in fakes:
        fake.start()
    entries = [
        robot_entry(
            robot_id,
            "127.0.0.1",
            address={
                "dashboard_port": fake.dashboard_port,
                "motion_port": fake.motion_port,
                "feedback_port": fake.feedback_port,
            },
            alarm_refresh_s=0.5,
            **robot_extra(robot_id),
        )
        for robot_id, fake in zip(ROBOTS, fakes, strict=True)
    ]
    config_dir = tmp_path / "cfg"
    config = make_config(config_dir, config_document(robots=entries))
    data_dir = tmp_path / "data"
    data_dir.mkdir(exist_ok=True)
    listener = socket.socket()
    listener.bind(("127.0.0.1", 0))
    listener.listen(64)
    port = int(listener.getsockname()[1])
    runtime = ServerRuntime(
        RuntimeOptions(
            config=config,
            config_path=config_dir / "config.yaml",
            data_dir=data_dir,
            port=port,
            simulated=frozenset(ROBOTS) if simulated else frozenset(),
            sim_processes={},
            ui_dir=None,
        )
    )
    runtime.start()
    app = create_app(runtime)
    rig = ServerRig(runtime, app, port, fakes, data_dir, robot_ids=list(ROBOTS))
    server = uvicorn.Server(
        uvicorn.Config(
            app,
            log_level="warning",
            lifespan="off",
            ws_ping_interval=None,
            ws_max_size=WS_MAX_FRAME_BYTES,
        )
    )
    thread = threading.Thread(
        target=server.run, kwargs={"sockets": [listener]}, name="test-uvicorn", daemon=True
    )
    thread.start()
    wait_until(lambda: server.started, 10.0, "uvicorn started")
    rig.uvicorn_server = server
    rig.thread = thread
    for robot_id in ROBOTS:
        wait_until(
            lambda rid=robot_id: runtime.registry.snapshot(rid).dashboard.state.value == "up",
            10.0,
            f"{robot_id} dashboard up",
        )
    return rig


# -- the locks -------------------------------------------------------------------------------------


class HeldTab(Tab):
    """A control connection that pings once a second (a silent one is closed after 5 s, which
    would end a test that waits), so it stays open until the test closes it."""

    def __init__(self, rig: ServerRig, client_id: str) -> None:
        super().__init__(rig, client_id)
        self._pinger = threading.Thread(target=self._ping, name=f"ping-{client_id}", daemon=True)
        self._pinger.start()

    def _ping(self) -> None:
        count = itertools.count(1000)
        next_at = time.perf_counter() + 1.0
        while not self.closed.is_set():
            if time.perf_counter() >= next_at:
                try:
                    self.send({"type": "ping", "n": next(count)})
                except Exception:  # noqa: BLE001 - the socket is gone
                    return
                next_at += 1.0
            time.sleep(0.02)

    def close(self) -> None:
        super().close()
        self.reader.join(2.0)
        self._pinger.join(2.0)


def hold_both(rig: ServerRig, client_id: str = CLIENT_1) -> HeldTab:
    """One client that holds both locks (the first `hello` gets every free lock)."""
    tab = HeldTab(rig, client_id)
    wait_until(lambda: tab.holds(CR3) and tab.holds(CR3B), 4.0, "both locks held")
    return tab


def hold_split(rig: ServerRig) -> tuple[HeldTab, HeldTab]:
    """Client 1 holds `cr3`, client 2 holds `cr3b` (9.1)."""
    one = hold_both(rig, CLIENT_1)
    one.lock_message("lock_release", CR3B)
    wait_until(lambda: not one.holds(CR3B), 4.0, "client 1 to let go of cr3b")
    two = HeldTab(rig, CLIENT_2)
    wait_until(lambda: two.holds(CR3B), 4.0, "client 2 to hold cr3b")
    assert one.holds(CR3)
    assert not two.holds(CR3)
    return one, two


# -- reading each fake robot's own record ----------------------------------------------------------


def fake_of(rig: ServerRig, robot_id: str) -> FakeRobot:
    return rig.fakes[rig.robot_ids.index(robot_id)]


def record(rig: ServerRig, robot_id: str, after_ns: int = 0) -> list[ReceivedCommand]:
    """Every command `robot_id`'s fake received at or after `after_ns`, without the periodic
    queries of the server."""
    return [
        r
        for r in fake_of(rig, robot_id).received()
        if r.time_ns >= after_ns and r.name not in QUERIES
    ]


def names(rig: ServerRig, robot_id: str, after_ns: int = 0) -> list[str]:
    return [r.name for r in record(rig, robot_id, after_ns)]


def texts(rig: ServerRig, robot_id: str, name: str, after_ns: int = 0) -> list[str]:
    return [r.text for r in record(rig, robot_id, after_ns) if r.name == name]


def servoj_times_ns(rig: ServerRig, robot_id: str, after_ns: int = 0) -> list[int]:
    return [r.time_ns for r in record(rig, robot_id, after_ns) if r.name == SERVOJ]


def servoj_targets(rig: ServerRig, robot_id: str, after_ns: int = 0) -> list[tuple[float, ...]]:
    out: list[tuple[float, ...]] = []
    for text in texts(rig, robot_id, SERVOJ, after_ns):
        parts = text[len("ServoJ(") : -1].split(",")
        out.append(tuple(float(p) for p in parts[:6]))
    return out


def gaps_ms(times_ns: Sequence[int]) -> list[float]:
    return [(b - a) / 1e6 for a, b in itertools.pairwise(times_ns)]


def peak_speed_deg_s(
    times_ns: Sequence[int], targets: Sequence[Sequence[float]], window_s: float = 1.0
) -> float:
    """The fastest any joint's commanded angle changed over a window of `window_s` seconds."""
    peak = 0.0
    start = 0
    for end in range(len(times_ns)):
        while (times_ns[end] - times_ns[start]) / 1e9 > window_s:
            start += 1
        span_s = (times_ns[end] - times_ns[start]) / 1e9
        if span_s >= window_s * 0.9:
            moved = max(abs(a - b) for a, b in zip(targets[end], targets[start], strict=True))
            peak = max(peak, moved / span_s)
    return peak


def state_of(rig: ServerRig, robot_id: str) -> dict[str, Any]:
    body: dict[str, Any] = request(rig, "GET", f"/robots/{robot_id}/state").json()
    return body


def events_of(rig: ServerRig, kind: str, robot_id: str | None = None) -> list[Any]:
    events, _ = rig.runtime.registry.events.since(0, limit=100000)
    return [e for e in events if e.kind == kind and (robot_id is None or e.robot_id == robot_id)]


def motion_end_reason(rig: ServerRig, robot_id: str, motion_id: str) -> str | None:
    for event in events_of(rig, "motion", robot_id):
        if event.data["motion_id"] == motion_id and event.data["what"] == "ended":
            reason: str | None = event.data["end_reason"]
            return reason
    return None


def set_speed(rig: ServerRig, client_id: str, robot_id: str, fraction: float) -> None:
    response = request(
        rig,
        "PUT",
        f"/robots/{robot_id}/speed",
        client_id=client_id,
        json={"fraction": fraction},
    )
    assert response.status_code == 200, response.text


def operator_stop(rig: ServerRig, client_id: str | None = None) -> Any:
    """The operator's Stop: `POST /stop`, which latches every robot (api.md 1)."""
    return post(rig, "/stop", client_id, json={}) if client_id else post(rig, "/stop", None)
