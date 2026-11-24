"""T4.9 and session.md 9.1/10: keep-awake, console events, exit from PAUSED, restart, shutdown.

The reviewer found these acceptance criteria untested. Seams used, all public or specified:
`KeepAwake` and `console_handler`/`CONSOLE_EVENTS` (platform_support, T4.9), `ServerRuntime`'s
`request_shutdown`/`wait_shutdown` and its `keep_awake` attribute (the one the supervisor calls;
the specification names no injection point, so a recording subclass is put in its place).
"""

from __future__ import annotations

import hashlib
import logging
import os
import re
import threading
import time
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import httpx
import pytest

from backend.core.platform_support import (
    CONSOLE_EVENTS,
    KeepAwake,
    console_handler,
)
from backend.sim import FakeRobot, FakeRobotConfig
from tests.conftest import ServerFactory
from tests.integration.test_server_process import (
    REPO_ROOT,
    RealRobotRig,
    ServerProcess,
    processes,  # noqa: F401 - the fixture
)
from tests.serverutil import BASE, ServerRig, request
from tests.support import wait_until
from tests.unit.tools.test_ui_build import write_build
from tests.wsutil import control

WINDOWS = os.name == "nt"
# wincon.h: the five events of SetConsoleCtrlHandler, written out so the table is checked
EVENT_CODES = {0: "ctrl_c", 1: "ctrl_break", 2: "console_close", 5: "logoff", 6: "shutdown"}


def state_of(rig: ServerRig) -> dict[str, Any]:
    body: dict[str, Any] = request(rig, "GET", "/robots/r0/state").json()
    return body


def enable_through_the_api(rig: ServerRig, client_id: str = "tab-a") -> Any:
    """Enable r0 as `client_id`; returns the open control connection (the caller closes it)."""
    client, _welcome, _states = control(rig, client_id)
    wait_until(lambda: state_of(rig)["control"]["at_rest"], 5.0, "at rest")
    token = request(
        rig, "POST", "/robots/r0/confirmations", client_id=client_id, json={"action": "enable"}
    ).json()["token"]
    response = request(
        rig, "POST", "/robots/r0/enable", client_id=client_id, json={"confirm_token": token}
    )
    assert response.status_code == 202, response.text
    wait_until(lambda: state_of(rig)["state"] == "enabled_idle", 8.0, "enabled_idle")
    return client


# -- keep-awake (T4.9 criterion 5, session.md 10.3) -----------------------------------------------


class RecordingKeepAwake(KeepAwake):
    """The real `KeepAwake`, plus a record of every `set(wanted)` the server makes."""

    def __init__(self) -> None:
        super().__init__()
        self.calls: list[bool] = []

    def set(self, wanted: bool) -> None:
        self.calls.append(wanted)
        super().set(wanted)


def test_keep_awake_is_requested_while_a_robot_is_enabled_and_released_after(
    server_factory: ServerFactory,
) -> None:
    rig = server_factory(robots=1)
    recorder = RecordingKeepAwake()
    rig.runtime.keep_awake = recorder  # the supervisor reads the attribute on each cycle
    wait_until(lambda: len(recorder.calls) >= 2, 5.0, "the supervisor's calls")
    assert True not in recorder.calls  # nothing enabled, no recording, no self-test
    client = enable_through_the_api(rig)
    try:
        wait_until(lambda: recorder.calls[-1] is True, 5.0, "keep-awake requested")
        response = request(rig, "POST", "/robots/r0/disable", client_id="tab-a")
        assert response.status_code == 202, response.text
        wait_until(lambda: state_of(rig)["state"] == "disabled", 8.0, "disabled")
        wait_until(lambda: recorder.calls[-1] is False, 5.0, "keep-awake released")
    finally:
        client.close()


@pytest.mark.skipif(WINDOWS, reason="the documented no-op is for systems other than Windows")
def test_keep_awake_is_a_documented_no_op_off_windows(caplog: pytest.LogCaptureFixture) -> None:
    keep = KeepAwake()
    with caplog.at_level(logging.INFO):
        keep.set(True)
        keep.set(True)
        keep.set(False)
        keep.close()
    notes = [r for r in caplog.records if "keep-awake" in r.getMessage().lower()]
    assert len(notes) == 1  # one INFO line, however often it is called
    assert notes[0].levelno == logging.INFO
    assert not [t for t in threading.enumerate() if t.name == "cr3-keepawake"]


@pytest.mark.skipif(not WINDOWS, reason="holds SetThreadExecutionState on Windows only")
def test_keep_awake_on_windows_starts_one_thread_and_close_ends_it() -> None:
    keep = KeepAwake()
    keep.set(True)
    keep.set(True)
    assert len([t for t in threading.enumerate() if t.name == "cr3-keepawake"]) == 1
    keep.set(False)
    keep.close()
    assert not [t for t in threading.enumerate() if t.name == "cr3-keepawake"]


# -- the console handler (T4.9 criterion 4: on every platform, each event code) -------------------


def test_the_console_events_are_the_five_of_wincon_h() -> None:
    assert set(CONSOLE_EVENTS) == set(EVENT_CODES)


@pytest.mark.parametrize("event", sorted(EVENT_CODES))
def test_the_console_handler_asks_for_the_shutdown_waits_and_answers_true(event: int) -> None:
    order: list[tuple[str, object]] = []

    def request_shutdown(reason: str) -> None:
        order.append(("request", reason))

    def wait_done(timeout_s: float) -> bool:
        order.append(("wait", timeout_s))
        return True

    assert console_handler(request_shutdown, wait_done)(event) is True
    assert [kind for kind, _ in order] == ["request", "wait"]  # asked first, then blocked
    assert isinstance(order[0][1], str)
    assert order[0][1]
    assert order[1][1] == 4.5  # session.md 10.2: blocks up to 4.5 s


@pytest.mark.parametrize("event", sorted(EVENT_CODES))
def test_the_console_handler_still_answers_true_when_the_sequence_overruns(event: int) -> None:
    handle = console_handler(lambda _reason: None, lambda _timeout_s: False)
    assert handle(event) is True


@pytest.mark.parametrize("event", [3, 4, 7, 99, -1])
def test_the_console_handler_passes_on_any_other_event(event: int) -> None:
    called: list[str] = []
    handle = console_handler(called.append, lambda _t: called.append("wait") or True)
    assert handle(event) is False
    assert called == []


def test_the_console_handler_waits_for_the_shutdown_to_finish() -> None:
    finished = threading.Event()
    started = time.perf_counter()

    def request_shutdown(_reason: str) -> None:
        threading.Timer(0.4, finished.set).start()

    def wait_done(_timeout_s: float) -> bool:
        return finished.wait(5.0)  # a test double, not product code pacing anything

    assert console_handler(request_shutdown, wait_done)(0) is True
    assert finished.is_set()
    # threading.Timer waits with a timed wait, which Windows rounds to its timer tick (about
    # 15 ms) and may end slightly early: 0.3993 s was measured there for 0.4 s. The point is
    # that the handler waited for the shutdown, which `finished.is_set()` above proves.
    assert time.perf_counter() - started >= 0.4 - 0.02


# -- no disable on exit from PAUSED as well as ERROR ----------------------------------------------


def test_the_shutdown_sequence_sends_no_disable_from_paused(server_factory: ServerFactory) -> None:
    rig = server_factory(robots=1)
    client = enable_through_the_api(rig)
    try:
        rig.fakes[0].set_queue(running=False, paused=True)
        wait_until(lambda: state_of(rig)["state"] == "paused", 5.0, "paused")
        rig.fakes[0].clear_received()
        rig.runtime.request_shutdown("test")
        assert rig.runtime.wait_shutdown(6.0)
        assert "disablerobot" not in [r.name for r in rig.fakes[0].received()]
    finally:
        client.close()


# -- during shutdown: 503 shutting_down, and Stop is exempt ---------------------------------------


def test_a_request_during_shutdown_gets_503_shutting_down_and_stop_is_exempt(
    server_factory: ServerFactory,
) -> None:
    rig = server_factory(robots=1)
    client = enable_through_the_api(rig)
    try:
        # a robot that never answers the exit disable keeps the sequence open for about 1.5 s
        rig.fakes[0].faults.silent_commands = frozenset({"disablerobot"})
        rig.runtime.request_shutdown("test")
        refused = request(rig, "POST", "/robots/r0/disable", client_id="tab-a")
        assert refused.status_code == 503, refused.text
        assert refused.json()["error"]["code"] == "shutting_down"
        refused = request(
            rig, "POST", "/robots/r0/confirmations", client_id="tab-a", json={"action": "enable"}
        )
        assert (refused.status_code, refused.json()["error"]["code"]) == (503, "shutting_down")
        stopped = request(rig, "POST", "/stop", client_id="tab-a", json={})
        assert stopped.status_code == 200, stopped.text
        assert stopped.json()["robots"][0]["latched"] is True
        assert rig.runtime.wait_shutdown(8.0)
    finally:
        client.close()


# -- a restarted server finds the arm unclaimed (T4.9 criterion 6), real processes ----------------


@pytest.mark.serial  # d: kills the server process
def test_a_restarted_server_finds_the_arm_enabled_unclaimed_and_needs_enable_again(
    tmp_path: Path,
    fake_robot_factory: Any,
    processes: list[ServerProcess],  # noqa: F811
) -> None:
    fake: FakeRobot = fake_robot_factory(FakeRobotConfig(time_scale=20.0))
    rig = RealRobotRig(tmp_path, fake)
    ui = tmp_path / "ui"
    sha = hashlib.sha256((REPO_ROOT / "backend" / "api" / "openapi.json").read_bytes()).hexdigest()
    write_build(ui, sha=sha)

    def start() -> tuple[ServerProcess, SimpleNamespace]:
        process = ServerProcess(tmp_path, "--ui-dir", str(ui), config=rig.config)
        processes.append(process)
        process.wait_healthy()
        page = httpx.get(f"{process.base}/", timeout=5.0).text
        found = re.search(r'content="([0-9A-Za-z_\-]{16,})"', page)
        assert found, page
        shim = SimpleNamespace(
            ws_base=f"ws://127.0.0.1:{process.port}", token=found.group(1), process=process
        )
        return process, shim

    def rest(shim: SimpleNamespace, method: str, path: str, client_id: str, **kw: Any) -> Any:
        headers = {"X-CR3-Token": shim.token, "X-CR3-Client": client_id}
        return httpx.request(
            method, f"{shim.process.base}{BASE}{path}", headers=headers, timeout=10.0, **kw
        )

    def enable(shim: SimpleNamespace, client_id: str) -> None:
        wait_until(
            lambda: rest(shim, "GET", "/robots/r0/state", client_id).json()["control"]["at_rest"],
            10.0,
            "at rest",
        )
        token = rest(
            shim, "POST", "/robots/r0/confirmations", client_id, json={"action": "enable"}
        ).json()["token"]
        response = rest(shim, "POST", "/robots/r0/enable", client_id, json={"confirm_token": token})
        assert response.status_code == 202, response.text

    first, shim1 = start()
    tab, _welcome, _states = control(shim1, "tab-a")  # type: ignore[arg-type]
    try:
        wait_until(lambda: fake.snapshot().connections_open["dashboard"] >= 1, 10.0, "linked")
        enable(shim1, "tab-a")
        wait_until(
            lambda: (
                rest(shim1, "GET", "/robots/r0/state", "tab-a").json()["state"] == "enabled_idle"
            ),
            10.0,
            "enabled_idle",
        )
        assert rest(shim1, "GET", "/robots/r0/state", "tab-a").json()["control"]["session_enabled"]
    finally:
        tab.close()
    first.kill()  # no exit sequence: the arm stays enabled
    wait_until(lambda: fake.snapshot().connections_open["dashboard"] == 0, 10.0, "gone")
    assert fake.snapshot().enabled is True

    _second, shim2 = start()
    wait_until(lambda: fake.snapshot().connections_open["dashboard"] >= 1, 10.0, "relinked")
    wait_until(
        lambda: (
            rest(shim2, "GET", "/robots/r0/state", "tab-b").json()["state"] == "enabled_unclaimed"
        ),
        10.0,
        "enabled_unclaimed",
    )
    body = rest(shim2, "GET", "/robots/r0/state", "tab-b").json()
    assert body["control"]["session_enabled"] is False
    fake.clear_received()
    tab, _welcome, _states = control(shim2, "tab-b")  # type: ignore[arg-type]
    try:
        enable(shim2, "tab-b")  # Enable is needed again, and works
        wait_until(
            lambda: (
                rest(shim2, "GET", "/robots/r0/state", "tab-b").json()["state"] == "enabled_idle"
            ),
            10.0,
            "enabled_idle again",
        )
        assert "enablerobot" in [r.name for r in fake.received()]
    finally:
        tab.close()
