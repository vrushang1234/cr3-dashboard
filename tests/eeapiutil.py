"""Helpers for the tests of the end-effector (gripper) routes of M6 (T6.15, T6.18 D1).

A real server on fake robots; the robot has a DH gripper behind the fake controller's Modbus
masters. Everything goes through the REST routes and the sockets, and what the fake robot received
is looked at through its own record (`received()`, `snapshot()`); nothing reads the product's
internals. A tab holds the control lock (`tests/wsmotion.py`).
"""

from __future__ import annotations

import re
import socket
import threading
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any

import uvicorn

from backend.api.app import create_app
from backend.api.middleware import WS_MAX_FRAME_BYTES
from backend.api.runtime import RuntimeOptions, ServerRuntime
from backend.sim import FakeRobot, FakeRobotConfig
from tests.coreutil import config_document, make_config, robot_entry
from tests.serverutil import ServerRig, request
from tests.support import wait_until
from tests.wsmotion import post, server_extra

MODBUS_NAMES = frozenset({"modbuscreate", "modbusclose", "getholdregs", "setholdregs"})
_SET = re.compile(r"^SetHoldRegs\((\d+),(\d+),(\d+),\{([^}]*)\},U16\)$")

EE = {"driver": "dh_ag145"}


def ee_extra(**more: Any) -> dict[str, Any]:
    """`robot_extra` with an end effector configured (and the joint limits of the motion tests)."""
    return server_extra(end_effector=dict(EE), **more)


def modbus_commands(rig: ServerRig, robot_id: str = "r0") -> list[str]:
    """Every Modbus command the fake robot has received since its record was last cleared."""
    fake = rig.fakes[rig.robot_ids.index(robot_id)]
    return [r.text for r in fake.received() if r.name in MODBUS_NAMES]


def writes_to(rig: ServerRig, address: int | None = None, robot_id: str = "r0") -> list[int]:
    """The values of every `SetHoldRegs` received (of one register address, if given)."""
    values: list[int] = []
    for text in modbus_commands(rig, robot_id):
        match = _SET.match(text)
        if match is not None and (address is None or int(match.group(2)) == address):
            values.append(int(match.group(4)))
    return values


def fake_of(rig: ServerRig, robot_id: str = "r0") -> Any:
    return rig.fakes[rig.robot_ids.index(robot_id)]


def ee_url(robot_id: str, tail: str) -> str:
    return f"/robots/{robot_id}/end-effector/{tail}"


def connect(rig: ServerRig, client_id: str, robot_id: str = "r0", **kwargs: Any) -> Any:
    return post(rig, ee_url(robot_id, "connect"), client_id, **kwargs)


def move(rig: ServerRig, client_id: str, body: Any, robot_id: str = "r0") -> Any:
    return post(rig, ee_url(robot_id, "move"), client_id, json=body)


def force(rig: ServerRig, client_id: str, body: Any, robot_id: str = "r0") -> Any:
    return request(rig, "PUT", ee_url(robot_id, "force"), client_id=client_id, json=body)


def home_confirmation(rig: ServerRig, client_id: str, robot_id: str = "r0") -> dict[str, Any]:
    response = post(
        rig, f"/robots/{robot_id}/confirmations", client_id, json={"action": "gripper_home"}
    )
    assert response.status_code == 201, response.text
    body: dict[str, Any] = response.json()
    return body


def home(rig: ServerRig, client_id: str, token: str, robot_id: str = "r0") -> Any:
    return post(rig, ee_url(robot_id, "home"), client_id, json={"confirm_token": token})


def home_request(rig: ServerRig, client_id: str, robot_id: str = "r0") -> Any:
    """A fresh confirmation and the Home that redeems it."""
    return home(rig, client_id, home_confirmation(rig, client_id, robot_id)["token"], robot_id)


def ee_state(rig: ServerRig, robot_id: str = "r0") -> dict[str, Any]:
    response = request(rig, "GET", f"/robots/{robot_id}/state")
    assert response.status_code == 200, response.text
    state = response.json()["end_effector"]
    assert isinstance(state, dict), state
    return state


def robot_state_name(rig: ServerRig, robot_id: str = "r0") -> str:
    return str(request(rig, "GET", f"/robots/{robot_id}/state").json()["state"])


def wait_ee(
    rig: ServerRig,
    predicate: Callable[[dict[str, Any]], bool],
    what: str,
    timeout_s: float = 6.0,
    robot_id: str = "r0",
) -> None:
    wait_until(lambda: predicate(ee_state(rig, robot_id)), timeout_s, what)


def connect_ok(rig: ServerRig, client_id: str, robot_id: str = "r0") -> None:
    """Press Connect gripper and wait until the gripper answers."""
    response = connect(rig, client_id, robot_id)
    assert response.status_code == 202, response.text
    wait_ee(rig, lambda s: s["comms"] == "ok" and not s["connecting"], "comms ok", 8.0, robot_id)


def home_ok(rig: ServerRig, client_id: str, robot_id: str = "r0") -> None:
    response = home_request(rig, client_id, robot_id)
    assert response.status_code == 202, response.text
    wait_ee(rig, lambda s: s["homed"] is True and not s["homing"], "homed", 10.0, robot_id)


def ee_events(rig: ServerRig, robot_id: str = "r0") -> list[Any]:
    events, _ = rig.runtime.registry.events.since(0, limit=100000)
    return [e for e in events if e.kind == "end_effector" and e.robot_id == robot_id]


def ee_whats(rig: ServerRig, robot_id: str = "r0") -> list[tuple[str, Any]]:
    return [(e.data["what"], e.data.get("reason")) for e in ee_events(rig, robot_id)]


def error_of(response: Any) -> dict[str, Any]:
    body: dict[str, Any] = response.json()["error"]
    return body


def raw(rig: ServerRig, method: str, path: str, client_id: str, content: bytes | str) -> Any:
    """A request whose body is sent exactly as given (for bodies `json=` cannot make)."""
    headers = rig.headers(client_id, **{"Content-Type": "application/json"})
    return request(rig, method, path, headers=headers, content=content)


def build_mixed_server(
    tmp_path: Path, extras: list[dict[str, Any]], fake_config: FakeRobotConfig
) -> ServerRig:
    """A real server with one robot per entry of `extras`, each with its own `robot_extra`
    (`build_server` gives every robot the same); stopped with `stop_server`."""
    fakes = [FakeRobot(fake_config) for _ in extras]
    for fake in fakes:
        fake.start()
    ids = [f"r{i}" for i in range(len(extras))]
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
            **extra,
        )
        for robot_id, fake, extra in zip(ids, fakes, extras, strict=True)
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
            simulated=frozenset(ids),
            sim_processes={},
            ui_dir=None,
        )
    )
    runtime.start()
    app = create_app(runtime)
    rig = ServerRig(runtime, app, port, fakes, data_dir, robot_ids=ids)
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
    for robot_id in ids:
        wait_until(
            lambda rid=robot_id: runtime.registry.snapshot(rid).dashboard.state.value == "up",
            10.0,
            f"{robot_id} dashboard up",
        )
    return rig


def settle_s(seconds: float) -> None:
    """Let the product run for `seconds` of real time (an absolute deadline, not a wait on state);
    used only to show that something did NOT happen."""
    deadline = time.perf_counter() + seconds
    while time.perf_counter() < deadline:
        time.sleep(0.02)
