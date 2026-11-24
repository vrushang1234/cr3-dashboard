"""Ruling 187 (b) and (f) (T7.19c): what the shutdown does to a request that was in flight when it
began, and to the WebSockets.

(b) and the sockets of (f) are judged on the server as a real process (`python -m backend.api
--sim`, as `scripts/start` runs it, ended with the termination signal): the web server there is
wired as `backend/api/__main__.py` wires it. A request is "in flight" when the server has taken its
headers and is waiting for its body: `Expect: 100-continue` makes it say so (`tests/heldbody.py`).
The signal is sent, the test waits for the goodbyes on a WebSocket (step 1 has then run, and
`refuse_starts` with it), and only then the bodies arrive.

(f), second part, "the halt and disable of the robots do not wait for the goodbyes": in the test
process, on a real server whose lifespan runs and whose step 1 is wired as the process wires it
(`build_server(web_shutdown=True)`). The web server's event loop is made to stand still for 1.0 s
(a call that sleeps on it, as a stalled web layer would), so that no goodbye can be sent for that
long; the arm, enabled, is disabled by the sequence meanwhile.

Real time throughout: serial.
"""

from __future__ import annotations

import asyncio
import json
import time
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import httpx
import pytest

from tests.apiwalkutil import ProcessAsRig, read_until_closed, stub_ui_build
from tests.conftest import ServerFactory
from tests.heldbody import HeldRequest
from tests.integration.test_api_drag import Clients
from tests.motionutil import WIDE_LIMITS
from tests.shutdownutil import after
from tests.soakutil import ServerProcess
from tests.support import wait_until
from tests.wsmotion import enable_robot, server_extra, server_fake
from tests.wsutil import control, open_ws, telemetry

ROBOT = "cr3"
RECORDINGS = f"/robots/{ROBOT}/recordings"


@pytest.fixture
def served(tmp_path: Path) -> Iterator[tuple[ServerProcess, Any]]:
    server = ServerProcess(tmp_path / "run", ui_dir=stub_ui_build(tmp_path / "ui"), robots=(ROBOT,))
    server.start()
    try:
        yield server, ProcessAsRig(server.port, server.token)
    finally:
        server.stop()


def recording_metas(server: ServerProcess) -> list[dict[str, Any]]:
    found = []
    for path in sorted((server.data_dir / "recordings").rglob("*.meta.json")):
        meta = json.loads(path.read_text(encoding="utf-8"))
        meta["_file"] = path.name
        found.append(meta)
    return found


@pytest.mark.serial  # d: signals a process
def test_a_request_in_flight_when_the_shutdown_begins_is_refused_shutting_down(
    served: tuple[ServerProcess, Any],
) -> None:
    """Ruling 187(b), 189: the three units that start something that lasts. Headers sent and
    waiting for the body; the termination signal; the goodbyes seen (step 1 is done); then the
    bodies: `503 shutting_down` each. No recording is left marked `recording`, none is started
    (the recorder refuses starts), no diagnostics file is written, no self-test ran.

    Proven by breaking the product: the recorder's refusal of starts (B224), the self-test's
    (B225) and the export's look at `stopping` (B226), each removed, fail this test.
    """
    server, rig = served
    # control: the same kind of request, with no shutdown, is carried out (recording complete)
    with HeldRequest(rig, "POST", RECORDINGS, "tab-ctl", {"label": "before"}) as held:
        assert held.wait_continue()
        held.send_body()
        assert held.response().status == 201
    stopped = httpx.post(
        f"{server.base}/api/v1/robots/{ROBOT}/recordings/stop",
        headers=rig.headers("tab-ctl"),
        timeout=10.0,
    )
    assert stopped.status_code == 200, stopped.text
    watcher, _welcome = telemetry(rig, client_id="tab-watch")
    helds = {
        "recording": HeldRequest(rig, "POST", RECORDINGS, "tab-late", {"label": "late"}),
        "self-test": HeldRequest(rig, "POST", "/selftest", "tab-late", {"duration_s": 30.0}),
        "diagnostics": HeldRequest(rig, "POST", "/diagnostics", "tab-late", {"note": "late"}),
    }
    try:
        for name, held in helds.items():
            assert held.wait_continue(), f"{name}: the route did not ask for its body"
        assert server.proc is not None
        server.proc.terminate()
        messages, code = read_until_closed(watcher)
        assert [m["type"] for m in messages if m["type"] == "bye"] == ["bye"]
        assert code == 1001
        for name, held in helds.items():
            held.send_body()
            answer = held.response()
            assert answer.status == 503, (name, answer.status, answer.text)
            assert answer.error["code"] == "shutting_down", (name, answer.text)
    finally:
        for held in helds.values():
            held.close()
        watcher.close()
    assert server.proc.wait(timeout=15.0) == 0
    metas = recording_metas(server)
    assert [m["status"] for m in metas] == ["complete"], metas
    assert [m for m in metas if m.get("label") == "late"] == []
    assert not list((server.data_dir / "diagnostics").glob("*.zip"))


@pytest.mark.serial  # d: signals a process
def test_every_open_socket_gets_bye_then_1001_at_shutdown(
    served: tuple[ServerProcess, Any],
) -> None:
    """Ruling 187(f): two telemetry and two control sockets, each says `bye` (code `shutdown`)
    and is then closed 1001 by the server, not by the web server (which would close 1012). A
    socket still in its hello window may get 1012 (ruling 189(e))."""
    server, rig = served
    sockets = [
        telemetry(rig, client_id="tab-t1")[0],
        telemetry(rig, client_id="tab-t2")[0],
        control(rig, "tab-c1")[0],
        control(rig, "tab-c2")[0],
    ]
    early = open_ws(rig, "/ws/control")
    try:
        assert server.proc is not None
        server.proc.terminate()
        for client in sockets:
            messages, code = read_until_closed(client)
            byes = [m for m in messages if m["type"] == "bye"]
            assert len(byes) == 1, messages[-3:]
            assert byes[0]["code"] == "shutdown"
            assert messages[-1]["type"] == "bye", "nothing follows the goodbye"
            assert code == 1001, client.client_id
        _messages, early_code = read_until_closed(early)
        assert early_code in (1001, 1012), early_code
    finally:
        for client in [*sockets, early]:
            client.close()
    assert server.proc.wait(timeout=15.0) == 0


@pytest.mark.serial  # a: the halt and disable come within 0.6 s of the request
def test_the_halt_and_disable_do_not_wait_for_the_goodbyes(server_factory: ServerFactory) -> None:
    """Ruling 187(f), `session.md` 10.1 step 1: the goodbyes take at most 1.0 s and the sequence
    does not wait for them. The web server's event loop stands still for 1.0 s from the request
    (so that no goodbye can be sent), the arm is enabled: its `DisableRobot()` reaches the fake
    robot within 0.6 s while the web server has not yet been asked to stop, and the goodbye then
    comes, 1001, after the stall.

    Proven by breaking the product: `WebContext.close_sockets_then` made to wait for the goodbyes
    (B227) fails this test.
    """
    rig = server_factory(
        robots=1,
        robot_extra=server_extra(WIDE_LIMITS),
        fake_config=server_fake(WIDE_LIMITS),
        web_shutdown=True,
    )
    clients = Clients()
    try:
        tab = clients.tab(rig)
        wait_until(tab.holds, 4.0, "A holds the lock")
        enable_robot(rig, tab.client_id)
        context = rig.app.state.web
        assert context.loop is not None
        stalled_ns = time.perf_counter_ns()

        async def stand_still() -> None:
            time.sleep(1.0)  # noqa: ASYNC251 - the point: the event loop does not run

        asyncio.run_coroutine_threadsafe(stand_still(), context.loop)
        t_request_ns = time.perf_counter_ns()
        rig.runtime.request_shutdown("test")
        wait_until(
            lambda: any(r.name == "disablerobot" for r in after(rig.fakes[0], t_request_ns)),
            4.0,
            "DisableRobot() at the fake robot",
        )
        disabled_s = (time.perf_counter_ns() - t_request_ns) / 1e9
        assert disabled_s < 0.6, f"the arm was disabled {disabled_s:.2f} s after the request"
        assert rig.uvicorn_server is not None
        assert not rig.uvicorn_server.should_exit, "the web server was asked to stop too early"
        # the goodbye comes once the loop runs again: late, and 1001
        wait_until(tab.closed.is_set, 6.0, "the tab's socket closed")
        assert tab.closed_code == 1001, tab.closed_code
        assert (time.perf_counter_ns() - stalled_ns) / 1e9 >= 0.9
        assert any(m["type"] == "bye" for m in tab.snapshot())
    finally:
        clients.close()
