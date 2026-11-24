"""A real `backend.api` server in a thread of the test process, on in-process fake robots."""

from __future__ import annotations

import asyncio
import socket
import threading
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import httpx
import uvicorn

from backend.api.app import create_app
from backend.api.middleware import WS_MAX_FRAME_BYTES
from backend.api.runtime import RuntimeOptions, ServerRuntime
from backend.sim import FakeRobot, FakeRobotConfig
from tests.coreutil import config_document, make_config, robot_entry
from tests.support import wait_until

BASE = "/api/v1"


@dataclass
class ServerRig:
    """Everything a test wants to look at of one running server."""

    runtime: ServerRuntime
    app: Any
    port: int
    fakes: list[FakeRobot]
    data_dir: Path
    uvicorn_server: uvicorn.Server | None = None
    thread: threading.Thread | None = None
    robot_ids: list[str] = field(default_factory=list)

    @property
    def token(self) -> str:
        return self.runtime.token

    @property
    def host_header(self) -> str:
        return f"127.0.0.1:{self.port}"

    @property
    def http_base(self) -> str:
        return f"http://127.0.0.1:{self.port}"

    @property
    def ws_base(self) -> str:
        return f"ws://127.0.0.1:{self.port}"

    def headers(self, client_id: str | None = None, **extra: str) -> dict[str, str]:
        headers = {"X-CR3-Token": self.token, "Host": self.host_header}
        if client_id is not None:
            headers["X-CR3-Client"] = client_id
        headers.update(extra)
        return headers

    def asgi_client(self) -> httpx.AsyncClient:
        """An `httpx.AsyncClient` that talks to the app in-process (no network, no lifespan)."""
        return httpx.AsyncClient(
            transport=httpx.ASGITransport(app=self.app),
            base_url=f"http://127.0.0.1:{self.port}",
            headers=self.headers(),
        )

    def http_client(self) -> httpx.Client:
        """A synchronous client over the real socket."""
        return httpx.Client(base_url=self.http_base, headers=self.headers(), timeout=10.0)


def free_port() -> int:
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        return int(probe.getsockname()[1])


def build_server(
    tmp_path: Path,
    *,
    robots: int = 1,
    fake_config: FakeRobotConfig | None = None,
    serve: bool = True,
    simulated: bool = True,
    robot_extra: dict[str, Any] | None = None,
    wait_links: bool = True,
    document_extra: dict[str, Any] | None = None,
    ui_dir: Path | None = None,
    web_shutdown: bool = False,
) -> ServerRig:
    """Start fake robots, a runtime on them and (with `serve`) a real uvicorn server.

    With `web_shutdown` the server runs its lifespan and the runtime's step 1 closes the
    WebSockets with `bye` and 1001 before it asks uvicorn to stop, as `backend/api/__main__.py`
    wires it (`session.md` 10.1, ruling 187(f)); without it a shutdown of the runtime leaves the
    web server running, as the older tests expect."""
    fakes = [FakeRobot(fake_config) for _ in range(robots)]
    for fake in fakes:
        fake.start()
    ids = [f"r{i}" for i in range(robots)]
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
            **(robot_extra or {}),
        )
        for robot_id, fake in zip(ids, fakes, strict=True)
    ]
    config_dir = tmp_path / "cfg"
    config = make_config(config_dir, config_document(robots=entries, **(document_extra or {})))
    data_dir = tmp_path / "data"
    data_dir.mkdir(exist_ok=True)
    # The listening socket is bound first and kept, so no other process can take the port
    # between choosing it and serving on it (tests run in parallel on one machine).
    listener = socket.socket()
    listener.bind(("127.0.0.1", 0))
    listener.listen(64)
    port = int(listener.getsockname()[1])
    options = RuntimeOptions(
        config=config,
        config_path=config_dir / "config.yaml",
        data_dir=data_dir,
        port=port,
        simulated=frozenset(ids) if simulated else frozenset(),
        sim_processes={},
        ui_dir=ui_dir,
    )
    runtime = ServerRuntime(options)
    runtime.start()
    app = create_app(runtime)
    rig = ServerRig(runtime, app, port, fakes, data_dir, robot_ids=ids)
    if serve:
        sock = listener
        server = uvicorn.Server(
            uvicorn.Config(
                app,
                log_level="warning",
                lifespan="on" if web_shutdown else "off",
                ws_ping_interval=None,
                ws_max_size=WS_MAX_FRAME_BYTES,
            )
        )
        if web_shutdown:
            runtime.add_stop_listener(
                lambda: app.state.web.close_sockets_then(
                    lambda: setattr(server, "should_exit", True)
                )
            )
        thread = threading.Thread(
            target=server.run, kwargs={"sockets": [sock]}, name="test-uvicorn", daemon=True
        )
        thread.start()
        wait_until(lambda: server.started, 10.0, "uvicorn started")
        rig.uvicorn_server = server
        rig.thread = thread
    else:
        listener.close()
    for robot_id in ids if wait_links else []:
        wait_until(
            lambda rid=robot_id: runtime.registry.snapshot(rid).dashboard.state.value == "up",
            10.0,
            f"{robot_id} dashboard up",
        )
    return rig


def request(
    rig: ServerRig,
    method: str,
    path: str,
    *,
    client_id: str | None = None,
    headers: dict[str, str] | None = None,
    api: bool = True,
    token: bool = True,
    **kwargs: Any,
) -> httpx.Response:
    """One request through `httpx.AsyncClient` and `httpx.ASGITransport` (no network).

    `headers` replace the defaults completely when given, so a test can leave one out.
    """
    if headers is None:
        headers = {"Host": rig.host_header}
        if token:
            headers["X-CR3-Token"] = rig.token
        if client_id is not None:
            headers["X-CR3-Client"] = client_id

    async def go() -> httpx.Response:
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=rig.app), base_url=rig.http_base
        ) as client:
            return await client.request(
                method, f"{BASE if api else ''}{path}", headers=headers, **kwargs
            )

    return asyncio.run(go())


def stop_server(rig: ServerRig) -> None:
    """Stop uvicorn, the runtime and every fake robot; always safe to call twice."""
    if rig.uvicorn_server is not None:
        rig.uvicorn_server.should_exit = True
    if rig.thread is not None:
        rig.thread.join(10.0)
    try:
        rig.runtime.request_shutdown("test")
        rig.runtime.wait_shutdown(8.0)
    finally:
        for fake in rig.fakes:
            fake.stop()
    deadline = time.perf_counter() + 3.0
    while rig.thread is not None and rig.thread.is_alive() and time.perf_counter() < deadline:
        time.sleep(0.01)
