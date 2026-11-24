"""Ruling 129(e) (R4B-M4): a points file written by a newer version does not stop the server.

`core.md` 9 and ruling 129(e): a points file whose `format_version` is higher than this
version's is refused ("{file} was written by a newer version of this software.") and never
renamed, rewritten or read further. The server starts; on the robots that use that file (a
simulated robot uses `data/sim/points.json`, a real one `data/points.json`), `points` and `goto`
are unavailable with reason `points_file_unavailable` and a message that says so, in the
descriptor and in the bootstrap; every points route and the go-to plan route answer
`storage_error` (the list too: an empty list would be a false statement, ruling 133(b)); one
`error` notice names the file; monitoring, Enable, a jog, a Cartesian step, drag mode, the
gripper and Stop all work; the robots of the other file are untouched.

What the store does with a file that is not JSON is the other rule of `core.md` 9 (a corrupt
file, not a newer one): it is set aside as `points.json.corrupt-<time>` with its bytes kept, the
newest valid backup is loaded (here there is none: no points), a `warning` notice says so, and
points and go-to stay available. That is tested here too, as what the store does; ruling 129(e)
does not change it.

Black box: real servers on fake robots, REST through `httpx.ASGITransport`, a control tab, the
files on disk and the events.

Cost (measured): about 5 s on `-n 2` (four servers).
"""

from __future__ import annotations

import json
import socket
import threading
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
import uvicorn

from backend.api.app import create_app
from backend.api.middleware import WS_MAX_FRAME_BYTES
from backend.api.runtime import RuntimeOptions, ServerRuntime
from backend.core.points import POINTS_FORMAT_VERSION
from backend.session.phase_lock import PhaseRecord, write_phase_lock
from backend.sim import FakeRobot
from tests.coreutil import config_document, make_config, robot_entry
from tests.integration.test_api_drag import (
    Clients,
    at_rest,
    drag_start,
    drag_stop,
    drag_token,
    no_operation,
    wait_state,
)
from tests.motionutil import WIDE_LIMITS
from tests.serverutil import ServerRig, request, stop_server
from tests.support import wait_until
from tests.wsmotion import enable_robot, plan_through_the_route, server_extra, server_fake

NEWER = {"format_version": POINTS_FORMAT_VERSION + 1, "points": [], "future": {"kept": True}}
NEWER_BYTES = (json.dumps(NEWER, indent=2) + "\n").encode("utf-8")
NOT_JSON = b"{ this is not json\n"
NEWER_SENTENCE = "points.json was written by a newer version of this software."
GRIPPER = {"driver": "dh_ag145"}


@pytest.fixture
def clients() -> Iterator[Clients]:
    opened = Clients()
    yield opened
    opened.close()


@pytest.fixture
def servers() -> Iterator[list[ServerRig]]:
    made: list[ServerRig] = []
    yield made
    for rig in made:
        stop_server(rig)


def build(
    tmp_path: Path,
    servers: list[ServerRig],
    monkeypatch: pytest.MonkeyPatch,
    *,
    sim_file: bytes | None = None,
    real_file: bytes | None = None,
) -> ServerRig:
    """r0 simulated, r1 real (the fake robot on localhost, Phase 3 passed so that `points` and
    `goto` are granted), both with joint limits and a gripper; the points files written first."""
    monkeypatch.setenv("CR3_ROBOT_LOCK_PATH", str(tmp_path / "robot.lock"))
    data_dir = tmp_path / "data"
    (data_dir / "sim").mkdir(parents=True)
    write_phase_lock(data_dir, [PhaseRecord("r1", "127.0.0.1", 3, ())])
    if sim_file is not None:
        (data_dir / "sim" / "points.json").write_bytes(sim_file)
    if real_file is not None:
        (data_dir / "points.json").write_bytes(real_file)
    fakes = [FakeRobot(server_fake(WIDE_LIMITS)) for _ in range(2)]
    for fake in fakes:
        fake.start()
    ids = ["r0", "r1"]
    extra = server_extra(WIDE_LIMITS, end_effector=dict(GRIPPER))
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
        for robot_id, fake in zip(ids, fakes, strict=True)
    ]
    config_dir = tmp_path / "cfg"
    config = make_config(config_dir, config_document(robots=entries))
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
            simulated=frozenset({"r0"}),
            sim_processes={},
            ui_dir=None,
        )
    )
    runtime.start()
    rig = ServerRig(runtime, create_app(runtime), port, fakes, data_dir, robot_ids=ids)
    servers.append(rig)
    server = uvicorn.Server(
        uvicorn.Config(
            rig.app,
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


def files_in(folder: Path) -> dict[str, bytes]:
    """Every file under `folder` (the data directory's points files and backups) with its
    bytes; logs and the server's own state files are left out."""
    found: dict[str, bytes] = {}
    for path in sorted(folder.rglob("*")):
        relative = path.relative_to(folder).as_posix()
        if path.is_file() and not relative.startswith(("logs/", "state/")):
            found[relative] = path.read_bytes()
    return found


def capability(descriptor: dict[str, Any], name: str) -> dict[str, Any]:
    found: dict[str, Any] = next(c for c in descriptor["capabilities"] if c["name"] == name)
    return found


def check_unavailable(rig: ServerRig, robot_id: str, file_name: str) -> None:
    """`points` and `goto` unavailable with the reason and the sentence, in the robot's
    descriptor and in the bootstrap."""
    bootstrap = request(rig, "GET", "/bootstrap").json()
    from_bootstrap = next(r for r in bootstrap["robots"] if r["id"] == robot_id)
    descriptor = request(rig, "GET", f"/robots/{robot_id}").json()
    for source in (descriptor, from_bootstrap):
        for name in ("points", "goto"):
            item = capability(source, name)
            assert (item["available"], item["reason"]) == (False, "points_file_unavailable"), item
            assert NEWER_SENTENCE in item["message"], item
            assert file_name in item["message"], item
            assert item["message"].isascii()


def check_available(rig: ServerRig, robot_id: str) -> None:
    descriptor = request(rig, "GET", f"/robots/{robot_id}").json()
    for name in ("points", "goto"):
        item = capability(descriptor, name)
        assert (item["available"], item["reason"]) == (True, None), item


def check_storage_errors(rig: ServerRig, robot_id: str, client_id: str, file_name: str) -> None:
    """Every points route and the go-to plan route answer `500 storage_error` naming the file."""
    base = f"/robots/{robot_id}"
    some_id = "6f1c0f0e-0000-4000-8000-000000000000"
    answers = {
        "list": request(rig, "GET", f"{base}/points", client_id=client_id),
        "create": request(rig, "POST", f"{base}/points", client_id=client_id, json={"name": "a"}),
        "update": request(
            rig, "PATCH", f"{base}/points/{some_id}", client_id=client_id, json={"name": "b"}
        ),
        "delete": request(rig, "DELETE", f"{base}/points/{some_id}", client_id=client_id),
        "goto": request(
            rig,
            "POST",
            f"{base}/plans",
            client_id=client_id,
            json={"kind": "goto_point", "point_id": some_id, "path": "joint"},
        ),
    }
    for name, answer in answers.items():
        assert answer.status_code == 500, (name, answer.text)
        error = answer.json()["error"]
        assert error["code"] == "storage_error", (name, error)
        assert error["details"]["path"].endswith(file_name), (name, error)


def error_notices(rig: ServerRig) -> list[Any]:
    events, _ = rig.runtime.registry.events.since(0, limit=100000)
    return [e for e in events if e.kind == "notice" and e.data.get("code", "").startswith("points")]


# -- a file from a newer version -------------------------------------------------------------------


@pytest.mark.parametrize("which", ["simulated-file", "real-file"])
def test_a_newer_points_file_leaves_the_server_running_with_points_and_go_to_unavailable(
    tmp_path: Path,
    servers: list[ServerRig],
    clients: Clients,
    monkeypatch: pytest.MonkeyPatch,
    which: str,
) -> None:
    """On the robot that uses the newer file: unavailable, every route `storage_error`; on the
    other robot, points work and are stored in its own file. One `error` notice names the file.
    The newer file's bytes never change and nothing appears beside it, also after a shutdown."""
    sim = which == "simulated-file"
    rig = build(
        tmp_path,
        servers,
        monkeypatch,
        sim_file=NEWER_BYTES if sim else None,
        real_file=None if sim else NEWER_BYTES,
    )
    affected, other = ("r0", "r1") if sim else ("r1", "r0")
    path = rig.data_dir / ("sim/points.json" if sim else "points.json")
    before = files_in(rig.data_dir)
    holder = clients.tab(rig)
    check_unavailable(rig, affected, str(path))
    check_available(rig, other)
    check_storage_errors(rig, affected, holder.client_id, str(path.relative_to(rig.data_dir)))
    notices = error_notices(rig)
    assert [(e.level, e.data["code"]) for e in notices] == [("error", "points_file_unavailable")]
    assert str(path) in notices[0].message
    assert NEWER_SENTENCE in notices[0].message
    # the other robot's points work, in its own file
    made = request(
        rig, "POST", f"/robots/{other}/points", client_id=holder.client_id, json={"name": "ok"}
    )
    assert made.status_code == 201, made.text
    listed = request(rig, "GET", f"/robots/{other}/points").json()
    assert [p["name"] for p in listed] == ["ok"]
    assert path.read_bytes() == NEWER_BYTES
    other_file = "points.json" if sim else "sim/points.json"
    after = files_in(rig.data_dir)
    assert set(after) - set(before) == {other_file}, sorted(after)
    assert {k: after[k] for k in before} == before
    stop_server(rig)
    assert path.read_bytes() == NEWER_BYTES
    assert sorted(p.name for p in path.parent.iterdir() if p.name.startswith("points")) == (
        ["points.json"]
    )


def test_with_a_newer_points_file_everything_else_on_that_robot_works(
    tmp_path: Path, servers: list[ServerRig], clients: Clients, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The simulated robot whose file is newer: monitoring (state and telemetry), Enable, a jog,
    a Cartesian step, drag mode on and off, Connect gripper, Stop; the file untouched."""
    rig = build(tmp_path, servers, monkeypatch, sim_file=NEWER_BYTES)
    path = rig.data_dir / "sim" / "points.json"
    holder = clients.tab(rig)
    watcher = clients.watcher(rig)
    state = request(rig, "GET", "/robots/r0/state")
    assert state.status_code == 200, state.text
    assert state.json()["state"] == "disabled", state.text
    connected = request(rig, "POST", "/robots/r0/end-effector/connect", client_id=holder.client_id)
    assert connected.status_code == 202, connected.text
    wait_until(
        lambda: request(rig, "GET", "/robots/r0/state").json()["end_effector"]["comms"] == "ok",
        8.0,
        "the gripper connected",
    )
    enable_robot(rig, holder.client_id)
    at_rest(rig)
    motion_id = holder.start_jog(1, 1)
    beats = holder.heartbeats(motion_id)
    holder.wait_motion(motion_id, "started")
    holder.stop_motion(motion_id)
    beats.set()
    holder.wait_motion(motion_id, "ended")
    at_rest(rig)
    plan = plan_through_the_route(rig, holder.client_id)
    assert plan["status"] == "ready", plan
    wait_until(
        lambda: any(
            e.kind == "plan" and e.data["plan"]["plan_id"] == plan["plan_id"]
            and e.data["plan"]["status"] == "ready"
            for e in rig.runtime.registry.events.since(0, limit=100000)[0]
        ),
        4.0,
        "the plan event",
    )  # fmt: skip
    step = holder.start_plan(plan["plan_id"])
    holder.wait_motion(step, "started", 4.0)
    holder.wait_motion(step, "ended", 10.0)
    at_rest(rig)
    started = drag_start(rig, holder.client_id, drag_token(rig, holder.client_id))
    assert started.status_code == 202, started.text
    wait_state(rig, "drag")
    no_operation(rig)
    assert drag_stop(rig, holder.client_id).status_code == 202
    wait_state(rig, "enabled_idle")
    stopped = request(rig, "POST", "/stop", client_id=holder.client_id, json={"reason": "test"})
    assert stopped.status_code == 200, stopped.text
    wait_until(
        lambda: request(rig, "GET", "/robots/r0/state").json()["control"]["stop"]["latched"],
        3.0,
        "Stop latched",
    )
    watcher.wait_event("stop", lambda e: e["data"]["what"] == "latched", 3.0)
    assert path.read_bytes() == NEWER_BYTES


# -- a file that is not JSON (core.md 9: corrupt, not newer) ---------------------------------------


def test_a_points_file_that_is_not_json_is_set_aside_and_points_stay_available(
    tmp_path: Path, servers: list[ServerRig], clients: Clients, monkeypatch: pytest.MonkeyPatch
) -> None:
    """What the store does (`core.md` 9): the file is renamed to `points.json.corrupt-<time>`
    with its bytes kept, no backup exists so there are no points, one `warning` notice says so,
    `points` and `goto` stay available and a point can be saved (into a new `points.json`). Not
    `points_file_unavailable`: that reason is for a file this version must not touch."""
    rig = build(tmp_path, servers, monkeypatch, sim_file=NOT_JSON)
    folder = rig.data_dir / "sim"
    set_aside = [p for p in folder.iterdir() if p.name.startswith("points.json.corrupt-")]
    assert len(set_aside) == 1, list(folder.iterdir())
    assert set_aside[0].read_bytes() == NOT_JSON
    notices = error_notices(rig)
    assert [(e.level, e.data["code"]) for e in notices] == [("warning", "points_file_corrupt")]
    check_available(rig, "r0")
    check_available(rig, "r1")
    holder = clients.tab(rig)
    assert request(rig, "GET", "/robots/r0/points").json() == []
    made = request(
        rig, "POST", "/robots/r0/points", client_id=holder.client_id, json={"name": "new"}
    )
    assert made.status_code == 201, made.text
    assert json.loads((folder / "points.json").read_text(encoding="utf-8"))["points"]
    assert set_aside[0].read_bytes() == NOT_JSON
