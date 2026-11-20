"""T6.12 criterion 1 (M6 section 9.2): the drag routes and every refusal they give.

Black box: a real server on fake robots, tabs on `/ws/control`, the routes through
`httpx.ASGITransport`, and what the fake robot received. The confirmation's void reasons, as for
Enable, are in `test_api_control.py`; Take Over in drag mode and the rule that ends drag mode when
nobody holds control are in `test_take_over_drag.py`. This module also holds the helpers both
files use.

Cost: about 30 s on `-n 2` (ten servers), plus the serial expiry test (31 s).
"""

from __future__ import annotations

import json
import threading
import time
import uuid
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Any

import pytest

from backend.session.phase_lock import PhaseRecord, write_phase_lock
from tests.heldbody import HeldRequest
from tests.motionutil import START, WIDE_LIMITS
from tests.serverutil import ServerRig, request
from tests.support import wait_until
from tests.wsmotion import Tab, enable_robot, server_extra, server_fake
from tests.wsutil import WsClient, telemetry

# What the server asks the fake robot by itself while nobody commands anything: queries only.
READ_ONLY = frozenset({"robotmode", "geterrorid"})
DRAG_COMMANDS = frozenset({"startdrag", "stopdrag"})
# session.md 7, gripper.md 11.1, 11.3 and 11.4, BOARD.md ruling 117(b): words the server gives.
DRAG_CONFIRM_TEXT = (
    "Turn on drag mode? The arm will move freely under your hand. "
    "Keep a hand on the arm before you confirm."
)
AT_LIMIT_TEXT = "Joint {n} is outside its limit margin. Jog it inward before turning on drag mode."
UNATTENDED_TEXT = "Drag mode was turned off because no browser tab holds control."
TAKE_OVER_TEXT = "drag mode is on: end it in the tab that has control, or press Stop"


# -- tabs that stay open, and a telemetry watcher -------------------------------------------------


class LiveTab(Tab):
    """A `Tab` that pings once a second (a silent control socket is closed after 5 s) and keeps
    the arrival time of every message it reads."""

    def __init__(self, rig: ServerRig, client_id: str) -> None:
        self.arrivals: list[tuple[int, dict[str, Any]]] = []
        super().__init__(rig, client_id)
        self._pinger = threading.Thread(target=self._ping, name=f"ping-{client_id}", daemon=True)
        self._pinger.start()

    @property
    def label(self) -> str:
        return str(self.welcome["client_label"])

    def _read(self) -> None:
        while not self.closed.is_set():
            try:
                message = self.ws.recv(0.25)
            except TimeoutError:
                continue
            except Exception:  # noqa: BLE001 - closed by either side
                self.closed_code = self.ws.closed_code
                self.closed.set()
                return
            with self._mu:
                self.messages.append(message)
                self.arrivals.append((time.perf_counter_ns(), message))

    def _ping(self) -> None:
        n = 1000
        next_at = time.perf_counter() + 1.0
        while not self.closed.is_set():
            if time.perf_counter() >= next_at:
                try:
                    self.send({"type": "ping", "n": n})
                except Exception:  # noqa: BLE001 - the socket is gone
                    return
                n += 1
                next_at += 1.0
            time.sleep(0.02)

    def mark(self) -> int:
        """The number of messages read so far: `after` for the waits below."""
        with self._mu:
            return len(self.messages)

    def states_after(self, after: int, robot_id: str = "r0") -> list[dict[str, Any]]:
        return [
            m
            for m in self.snapshot()[after:]
            if m["type"] == "control_state" and m["robot_id"] == robot_id
        ]

    def wait_state_after(
        self,
        after: int,
        predicate: Callable[[dict[str, Any]], bool],
        timeout_s: float = 3.0,
        robot_id: str = "r0",
        what: str = "a control_state",
    ) -> dict[str, Any]:
        found: list[dict[str, Any]] = []

        def seen() -> bool:
            for message in self.states_after(after, robot_id):
                if predicate(message):
                    found.append(message)
                    return True
            return False

        wait_until(seen, timeout_s, what)
        return found[0]

    def take_over(self, robot_id: str = "r0") -> int:
        """Send `take_over`; returns the mark from before it."""
        after = self.mark()
        self.lock_message("take_over", robot_id)
        return after

    def close(self) -> None:
        super().close()
        self.reader.join(2.0)
        self._pinger.join(2.0)


class Watcher:
    """A `/ws/telemetry` connection read by a thread: everything another tab is sent."""

    def __init__(self, rig: ServerRig, client_id: str) -> None:
        self.client, self.welcome = telemetry(rig, client_id=client_id)
        self.raw: list[str] = [json.dumps(self.welcome)]
        self.events: list[dict[str, Any]] = []
        self._mu = threading.Lock()
        self._done = threading.Event()
        self._thread = threading.Thread(target=self._read, name=f"tel-{client_id}", daemon=True)
        self._thread.start()

    def _read(self) -> None:
        while not self._done.is_set():
            try:
                message = self.client.recv(0.25)
            except TimeoutError:
                continue
            except Exception:  # noqa: BLE001 - closed
                return
            with self._mu:
                self.raw.append(json.dumps(message))
                if message.get("type") == "events":
                    self.events.extend(message["events"])

    def of_kind(self, kind: str) -> list[dict[str, Any]]:
        with self._mu:
            return [e for e in self.events if e["kind"] == kind]

    def wait_event(
        self, kind: str, predicate: Callable[[dict[str, Any]], bool], timeout_s: float = 5.0
    ) -> dict[str, Any]:
        found: list[dict[str, Any]] = []

        def seen() -> bool:
            for event in self.of_kind(kind):
                if predicate(event):
                    found.append(event)
                    return True
            return False

        wait_until(seen, timeout_s, f"a {kind} event")
        return found[0]

    def everything(self) -> str:
        with self._mu:
            return "\n".join(self.raw)

    def close(self) -> None:
        self._done.set()
        self.client.close()
        self._thread.join(2.0)


class Clients:
    """Every tab and watcher a test opens; all closed at the end."""

    def __init__(self) -> None:
        self.opened: list[LiveTab | Watcher | WsClient] = []

    def tab(self, rig: ServerRig, client_id: str | None = None) -> LiveTab:
        tab = LiveTab(rig, client_id or str(uuid.uuid4()))
        self.opened.append(tab)
        return tab

    def watcher(self, rig: ServerRig, client_id: str | None = None) -> Watcher:
        watcher = Watcher(rig, client_id or str(uuid.uuid4()))
        self.opened.append(watcher)
        return watcher

    def close(self) -> None:
        for item in reversed(self.opened):
            item.close()


@pytest.fixture
def clients() -> Iterator[Clients]:
    opened = Clients()
    yield opened
    opened.close()


# -- servers -------------------------------------------------------------------------------------


def drag_server(server_factory: Any, robots: int = 1, limits: Any = WIDE_LIMITS) -> ServerRig:
    """Simulated robots with the joint limits configured (drag needs them)."""
    rig: ServerRig = server_factory(
        robots=robots, robot_extra=server_extra(limits), fake_config=server_fake(WIDE_LIMITS)
    )
    return rig


def phase_locked_server(server_factory: Any, tmp_path: Path, passed: int) -> ServerRig:
    """One robot that is not simulated (the fake on localhost) with `passed` in the phase-lock
    file, as `backend/tools/phase.py` would have written it; the joint limits configured."""
    # `server_factory` builds its first server's data directory at this path (conftest.py).
    data_dir = tmp_path / "server0" / "data"
    data_dir.mkdir(parents=True)
    write_phase_lock(data_dir, [PhaseRecord("r0", "127.0.0.1", passed, ())])
    rig: ServerRig = server_factory(
        robots=1,
        simulated=False,
        robot_extra=server_extra(WIDE_LIMITS),
        fake_config=server_fake(WIDE_LIMITS),
    )
    assert rig.data_dir == data_dir
    return rig


# -- the routes ----------------------------------------------------------------------------------


def state_of(rig: ServerRig, robot_id: str = "r0") -> dict[str, Any]:
    body: dict[str, Any] = request(rig, "GET", f"/robots/{robot_id}/state").json()
    return body


def wait_state(rig: ServerRig, name: str, robot_id: str = "r0", timeout_s: float = 6.0) -> None:
    wait_until(lambda: state_of(rig, robot_id)["state"] == name, timeout_s, f"state {name}")


def post(rig: ServerRig, path: str, client_id: str | None, **kwargs: Any) -> Any:
    return request(rig, "POST", path, client_id=client_id, **kwargs)


def confirm(
    rig: ServerRig, client_id: str, action: str = "drag_start", robot_id: str = "r0"
) -> Any:
    return post(rig, f"/robots/{robot_id}/confirmations", client_id, json={"action": action})


def drag_token(rig: ServerRig, client_id: str, robot_id: str = "r0") -> str:
    response = confirm(rig, client_id, robot_id=robot_id)
    assert response.status_code == 201, response.text
    token: str = response.json()["token"]
    return token


def drag_start(rig: ServerRig, client_id: str, token: str, robot_id: str = "r0") -> Any:
    return post(rig, f"/robots/{robot_id}/drag/start", client_id, json={"confirm_token": token})


def drag_stop(rig: ServerRig, client_id: str | None, robot_id: str = "r0") -> Any:
    return post(rig, f"/robots/{robot_id}/drag/stop", client_id)


def error_of(response: Any) -> dict[str, Any]:
    body = response.json()
    assert set(body) == {"error"}, body
    error: dict[str, Any] = body["error"]
    assert set(error) == {"code", "message", "robot_id", "details"}, error
    assert error["message"]
    assert error["message"].isascii()
    return error


def refused(response: Any, status: int, code: str) -> dict[str, Any]:
    """The error body, after checking the status and the code."""
    assert response.status_code == status, response.text
    error = error_of(response)
    assert error["code"] == code, error
    return error


def at_rest(rig: ServerRig, robot_id: str = "r0") -> None:
    wait_until(lambda: state_of(rig, robot_id)["control"]["at_rest"], 6.0, "the arm at rest")


def in_drag_mode(rig: ServerRig, holder: LiveTab, robot_id: str = "r0") -> None:
    """Enable through the routes, then turn drag mode on: state `drag`, the fake dragging."""
    enable_robot(rig, holder.client_id, robot_id)
    index = rig.robot_ids.index(robot_id)
    at_rest(rig, robot_id)
    accepted = drag_start(
        rig, holder.client_id, drag_token(rig, holder.client_id, robot_id), robot_id
    )
    assert accepted.status_code == 202, accepted.text
    wait_state(rig, "drag", robot_id)
    assert rig.fakes[index].snapshot().dragging is True
    no_operation(rig, robot_id)


def no_operation(rig: ServerRig, robot_id: str = "r0") -> None:
    """The pending operation (a drag_start succeeds one feedback cycle after the state) ended."""
    wait_until(lambda: state_of(rig, robot_id)["control"]["operation"] is None, 6.0, "no operation")


def commands(rig: ServerRig, index: int = 0) -> list[str]:
    """What the fake robot received besides the server's own queries, in order."""
    return [r.name for r in rig.fakes[index].received() if r.name not in READ_ONLY]


def stop_drags(rig: ServerRig, index: int = 0) -> list[int]:
    """The arrival times (perf_counter_ns) of every `StopDrag()` the fake robot received."""
    return [r.time_ns for r in rig.fakes[index].received() if r.name == "stopdrag"]


# -- on and off ------------------------------------------------------------------------------------


@pytest.mark.parametrize("robots", [1, 2], ids=["one-robot", "two-robots"])
def test_drag_mode_on_through_its_confirmation_and_off_answer_202_with_the_operation(
    server_factory: Any, clients: Clients, robots: int
) -> None:
    rig = drag_server(server_factory, robots)
    holder = clients.tab(rig)
    enable_robot(rig, holder.client_id)
    at_rest(rig)
    issued = confirm(rig, holder.client_id)
    assert issued.status_code == 201, issued.text
    body = issued.json()
    assert set(body) == {"token", "action", "message", "expires_in_s"}
    assert (body["action"], body["message"], body["expires_in_s"]) == (
        "drag_start",
        DRAG_CONFIRM_TEXT,
        30.0,
    )
    rig.fakes[0].clear_received()
    started = drag_start(rig, holder.client_id, body["token"])
    assert started.status_code == 202, started.text
    assert set(started.json()) == {"operation_id", "kind"}
    assert started.json()["kind"] == "drag_start"
    assert started.json()["operation_id"]
    wait_state(rig, "drag")
    assert rig.fakes[0].snapshot().dragging is True
    assert commands(rig) == ["startdrag"]
    no_operation(rig)
    stopped = drag_stop(rig, holder.client_id)
    assert stopped.status_code == 202, stopped.text
    assert set(stopped.json()) == {"operation_id", "kind"}
    assert stopped.json()["kind"] == "drag_stop"
    assert stopped.json()["operation_id"] != started.json()["operation_id"]
    wait_state(rig, "enabled_idle")
    assert rig.fakes[0].snapshot().dragging is False
    assert commands(rig) == ["startdrag", "stopdrag"]
    assert state_of(rig)["control"]["stop"]["latched"] is False
    if robots == 2:  # the other robot was never touched
        assert not set(commands(rig, 1)) & DRAG_COMMANDS
        assert state_of(rig, "r1")["state"] == "disabled"


def test_the_drag_routes_on_an_unknown_robot_are_unknown_robot(
    server_factory: Any, clients: Clients
) -> None:
    rig = drag_server(server_factory)
    holder = clients.tab(rig)
    for response in (
        confirm(rig, holder.client_id, robot_id="zz"),
        drag_start(rig, holder.client_id, "x", robot_id="zz"),
        drag_stop(rig, holder.client_id, robot_id="zz"),
    ):
        refused(response, 404, "unknown_robot")
    malformed = post(rig, "/robots/r0/drag/start", holder.client_id, json={})
    refused(malformed, 422, "invalid_request")
    assert not set(commands(rig)) & DRAG_COMMANDS


# -- every refusal --------------------------------------------------------------------------------


def test_a_tab_without_the_lock_is_refused_on_both_routes_and_its_confirmation(
    server_factory: Any, clients: Clients
) -> None:
    rig = drag_server(server_factory)
    holder = clients.tab(rig)
    other = clients.tab(rig)
    enable_robot(rig, holder.client_id)
    at_rest(rig)
    token = drag_token(rig, holder.client_id)
    rig.fakes[0].clear_received()
    expected = {"holder_client_id": None, "holder_label": holder.label}  # ruling 5
    for response in (confirm(rig, other.client_id), drag_start(rig, other.client_id, token)):
        assert refused(response, 403, "not_lock_holder")["details"] == expected
    assert commands(rig) == []
    # the holder's token was not spent by the other tab's attempt
    assert drag_start(rig, holder.client_id, token).status_code == 202
    wait_state(rig, "drag")
    no_operation(rig)
    # drag/stop by the tab without the lock: refused, drag mode stays on
    assert refused(drag_stop(rig, other.client_id), 403, "not_lock_holder")["details"] == expected
    time.sleep(0.3)
    assert rig.fakes[0].snapshot().dragging is True
    assert state_of(rig)["state"] == "drag"
    assert commands(rig) == ["startdrag"]
    assert holder.client_id not in json.dumps(other.snapshot())


def test_drag_start_outside_enabled_idle_and_drag_stop_outside_drag_are_state_refused(
    server_factory: Any, clients: Clients
) -> None:
    rig = drag_server(server_factory)
    holder = clients.tab(rig)
    wait_state(rig, "disabled")
    at_rest(rig)
    token = drag_token(rig, holder.client_id)  # issued in any state while drag is available
    rig.fakes[0].clear_received()
    error = refused(drag_start(rig, holder.client_id, token), 409, "state_refused")
    assert error["details"] == {"state": "disabled", "command": "drag_start"}
    error = refused(drag_stop(rig, holder.client_id), 409, "state_refused")
    assert error["details"] == {"state": "disabled", "command": "drag_stop"}
    enable_robot(rig, holder.client_id)
    error = refused(drag_stop(rig, holder.client_id), 409, "state_refused")
    assert error["details"] == {"state": "enabled_idle", "command": "drag_stop"}
    assert not set(commands(rig)) & DRAG_COMMANDS


def test_without_joint_limits_the_drag_confirmation_is_refused_limits_not_configured(
    server_factory: Any, clients: Clients
) -> None:
    """The capability's reason (M6 9.2); `drag/start` itself cannot be reached without a token,
    and a token is refused first (session.md 1: check 7 before check 8)."""
    rig: ServerRig = server_factory(robots=1, fake_config=server_fake(WIDE_LIMITS))
    holder = clients.tab(rig)
    at_rest(rig)
    token = confirm(rig, holder.client_id, "enable").json()["token"]
    enabled = post(rig, "/robots/r0/enable", holder.client_id, json={"confirm_token": token})
    assert enabled.status_code == 202, enabled.text
    wait_state(rig, "enabled_idle")
    rig.fakes[0].clear_received()
    error = refused(confirm(rig, holder.client_id), 409, "limits_not_configured")
    assert error["details"] == {"state": "enabled_idle", "command": "drag_start"}
    void = refused(drag_start(rig, holder.client_id, "x"), 409, "confirmation_void")
    assert void["details"] == {"reason": "unknown"}
    assert not set(commands(rig)) & DRAG_COMMANDS


def test_a_joint_outside_its_soft_range_is_at_limit_naming_the_joint(
    server_factory: Any, clients: Clients
) -> None:
    limits = [list(pair) for pair in WIDE_LIMITS]
    limits[3][1] = START[3] + 2.0  # soft upper = limit - 3 deg margin: joint 4 is 1 deg beyond it
    rig = drag_server(server_factory, limits=limits)
    holder = clients.tab(rig)
    enable_robot(rig, holder.client_id)
    at_rest(rig)
    token = drag_token(rig, holder.client_id)
    rig.fakes[0].clear_received()
    error = refused(drag_start(rig, holder.client_id, token), 409, "at_limit")
    assert error["message"] == AT_LIMIT_TEXT.format(n=4)
    assert error["details"]["joint"] == 4
    assert (error["details"]["state"], error["details"]["command"]) == (
        "enabled_idle",
        "drag_start",
    )
    time.sleep(0.2)
    assert not set(commands(rig)) & DRAG_COMMANDS
    assert state_of(rig)["state"] == "enabled_idle"


def test_drag_start_with_the_arm_creeping_is_not_at_rest(
    server_factory: Any, clients: Clients
) -> None:
    """The arm creeps at 0.4 deg/s (below the rest speed, but more than 0.05 deg in 200 ms) with
    the controller reporting mode 5, so that the external-control rows (mode 7 motion) do not
    take the state out of `enabled_idle` and the guard G3 is what refuses."""
    rig = drag_server(server_factory)
    holder = clients.tab(rig)
    enable_robot(rig, holder.client_id)
    at_rest(rig)
    rig.fakes[0].faults.feedback_field_overrides = {"robot_mode": 5}
    rig.fakes[0].set_joint_speeds([0.0, 0.0, 0.0, 0.0, 0.0, 0.4])

    def creeping() -> bool:
        state = state_of(rig)
        return bool(state["state"] == "enabled_idle" and not state["control"]["at_rest"])

    wait_until(creeping, 3.0, "enabled_idle with the arm not at rest")
    token = drag_token(rig, holder.client_id)  # bound to where the arm is now
    rig.fakes[0].clear_received()
    error = refused(drag_start(rig, holder.client_id, token), 409, "not_at_rest")
    assert (error["details"]["state"], error["details"]["command"]) == (
        "enabled_idle",
        "drag_start",
    )
    rig.fakes[0].set_joint_speeds([0.0] * 6)
    time.sleep(0.2)
    assert not set(commands(rig)) & DRAG_COMMANDS


def test_drag_start_while_an_operation_is_pending_is_busy(
    server_factory: Any, clients: Clients
) -> None:
    rig = drag_server(server_factory)
    holder = clients.tab(rig)
    enable_robot(rig, holder.client_id)
    at_rest(rig)
    first, second = drag_token(rig, holder.client_id), drag_token(rig, holder.client_id)
    rig.fakes[0].faults.start_drag_ignored = True  # the first drag_start stays pending (3 s)
    rig.fakes[0].clear_received()
    assert drag_start(rig, holder.client_id, first).status_code == 202
    wait_until(lambda: commands(rig) == ["startdrag"], 3.0, "StartDrag sent")
    error = refused(drag_start(rig, holder.client_id, second), 409, "busy")
    assert error["details"]["operation"] == "drag_start"
    assert commands(rig) == ["startdrag"]


def test_on_a_robot_that_has_not_passed_phase_3_drag_is_phase_locked_and_nothing_is_sent(
    server_factory: Any, clients: Clients, tmp_path: Path
) -> None:
    """Ruling 129(h): both drag routes answer `403 phase_locked` naming `drag` before the body is
    read (as the gripper routes, ruling 126(a)): with an unknown token, a valid-looking token (a
    live one, issued for `enable`), malformed bodies, a body that is not JSON, and a body that is
    never sent (the route answers without asking for it: no `100 Continue`).

    Breaking the product: `_require_capability` in `routes_control.py` returning at once (a
    confirmation for a locked capability) makes this fail (T6.18 C1); so does the phase-lock
    check of `drag_start` moved back after `parse_body` (T6.21 tests: `422 invalid_request`
    for the body `{}`)."""
    rig = phase_locked_server(server_factory, tmp_path, passed=2)
    holder = clients.tab(rig)
    enable_robot(rig, holder.client_id)  # power is unlocked at passed 1
    at_rest(rig)
    rig.fakes[0].clear_received()
    expected = {"capability": "drag", "passed": 2, "needs_passed": 3}
    assert refused(confirm(rig, holder.client_id), 403, "phase_locked")["details"] == expected
    live = confirm(rig, holder.client_id, "enable")  # a real token, of another action
    assert live.status_code == 201, live.text
    start = "/robots/r0/drag/start"
    for response in (
        drag_start(rig, holder.client_id, "x"),
        drag_start(rig, holder.client_id, live.json()["token"]),
        post(rig, start, holder.client_id, json={}),
        post(rig, start, holder.client_id, json={"confirm_token": 1, "extra": True}),
        raw(rig, start, holder.client_id, b"{not json"),
    ):
        assert refused(response, 403, "phase_locked")["details"] == expected
    for path, body in ((start, {"confirm_token": "x"}), ("/robots/r0/drag/stop", {})):
        with HeldRequest(rig, "POST", path, holder.client_id, body) as held:
            answer = held.answered_before_the_body()
        assert answer.status == 403, answer.text
        assert (answer.error["code"], answer.error["details"]) == ("phase_locked", expected)
    assert refused(drag_stop(rig, holder.client_id), 403, "phase_locked")["details"] == expected
    for body in (b"{}", b'{"reason": "x"}', b"[]", b"{not json"):
        response = raw(rig, "/robots/r0/drag/stop", holder.client_id, body)
        assert refused(response, 403, "phase_locked")["details"] == expected, body
    # in drag mode started on the controller: drag/stop is still phase_locked
    rig.fakes[0].set_dragging(True)
    wait_until(
        lambda: state_of(rig)["feedback"]["flags"]["drag"] is True, 3.0, "drag on the feedback"
    )
    assert refused(drag_stop(rig, holder.client_id), 403, "phase_locked")["details"] == expected
    time.sleep(0.3)
    assert not set(commands(rig)) & DRAG_COMMANDS
    assert rig.fakes[0].snapshot().dragging is True


def raw(rig: ServerRig, path: str, client_id: str, content: bytes) -> Any:
    """A POST whose body is sent exactly as given (for bodies `json=` cannot make)."""
    headers = rig.headers(client_id, **{"Content-Type": "application/json"})
    return request(rig, "POST", path, headers=headers, content=content)


def test_drag_stop_takes_no_body_or_an_empty_object_and_refuses_any_other_with_422(
    server_factory: Any, clients: Clients
) -> None:
    """Ruling 129(h): `drag/stop` takes no body or `{}` (parsed, then admitted by the core: here
    `state_refused` outside drag mode, `202` in it); any other body is `422 invalid_request`
    and nothing is sent."""
    rig = drag_server(server_factory)
    holder = clients.tab(rig)
    enable_robot(rig, holder.client_id)
    at_rest(rig)
    rig.fakes[0].clear_received()
    path = "/robots/r0/drag/stop"
    for body in (None, b"", b"  ", b"{}", b" { } "):
        response = (
            post(rig, path, holder.client_id)
            if body is None
            else raw(rig, path, holder.client_id, body)
        )
        error = refused(response, 409, "state_refused")  # parsed: the core refused the state
        assert error["details"] == {"state": "enabled_idle", "command": "drag_stop"}, body
    for body in (
        b'{"reason": "x"}',
        b'{"confirm_token": "x"}',
        b"[]",
        b"null",
        b'"x"',
        b"0",
        b"{not json",
    ):
        refused(raw(rig, path, holder.client_id, body), 422, "invalid_request")
    assert not set(commands(rig)) & DRAG_COMMANDS
    accepted = drag_start(rig, holder.client_id, drag_token(rig, holder.client_id))
    assert accepted.status_code == 202, accepted.text
    wait_state(rig, "drag")
    no_operation(rig)
    refused(raw(rig, path, holder.client_id, b'{"x": 1}'), 422, "invalid_request")
    assert raw(rig, path, holder.client_id, b"{}").status_code == 202
    wait_state(rig, "enabled_idle")
    assert commands(rig) == ["startdrag", "stopdrag"]


@pytest.mark.serial
@pytest.mark.slow
def test_a_drag_confirmation_expires_after_30_s(server_factory: Any, clients: Clients) -> None:
    rig = drag_server(server_factory)
    holder = clients.tab(rig)
    enable_robot(rig, holder.client_id)
    at_rest(rig)
    token = drag_token(rig, holder.client_id)
    issued = time.perf_counter()
    while time.perf_counter() < issued + 30.3:
        time.sleep(0.1)
    rig.fakes[0].clear_received()
    void = refused(drag_start(rig, holder.client_id, token), 409, "confirmation_void")
    assert void["details"] == {"reason": "expired"}
    assert not set(commands(rig)) & DRAG_COMMANDS
