"""M6 section 9.3 (T6.15), criteria 1 to 4: the gripper routes through a real server.

`POST /robots/{id}/end-effector/connect`, `.../home`, `.../move`, `PUT .../force` through
`httpx.ASGITransport`, the control and telemetry sockets real, on fake robots that have a gripper.
Written from the specification (M6 sections 1, 2, 8.3, 9.3; `api.md` 1, 2, 4, 5, 7; `gripper.md`
3 to 9; `session.md` 7) and rulings 5, 97, 117(a), 120, 123 to 125, not from the product.

The rules these tests hold the product to:

- **Nothing is sent to the gripper before Connect gripper** (ruling 117(a); criterion 4): not at
  start, not after Enable, Disable or seconds of polling; every other route answers
  `end_effector_down` and the fake robot has received no Modbus command. After a reconnect of
  the dashboard link it is the same until Connect is pressed again.
- A gripper write never follows Stop; a move waiting when Stop is pressed is never written.
- Every refusal of section 2 has its code and wording; every bad body is `422 invalid_request`;
  no client id (ruling 5) is in anything another tab receives.
- `test_a_command_during_a_home_answers_busy_never_not_homed` is written to ruling 125(c), which
  was being built when this file was written.

Every test ends with the fake robot's `gripper_forbidden_writes` at 0 (the `maker` fixture).

Cost (measured on the development machine): see the report of T6.18 D1; a server of about two
seconds per test, about 60 s of one worker for the file.
"""

from __future__ import annotations

import json
import time
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Any

import pytest

from backend.session.phase_lock import PhaseRecord, write_phase_lock
from backend.sim import FakeRobotConfig
from tests.eeapiutil import (
    build_mixed_server,
    connect,
    connect_ok,
    ee_events,
    ee_extra,
    ee_state,
    ee_whats,
    error_of,
    fake_of,
    force,
    home,
    home_confirmation,
    home_ok,
    home_request,
    modbus_commands,
    move,
    raw,
    robot_state_name,
    settle_s,
    wait_ee,
    writes_to,
)
from tests.pointutil import B, place
from tests.serverutil import ServerRig, build_server, request, stop_server
from tests.support import wait_until
from tests.wsmotion import Tab, enable_robot, post, server_extra, server_fake
from tests.wsutil import WsClient, telemetry

OWNER = "owner-7f3a9c1e"  # distinctive: a client id is a secret (ruling 5)
OTHER = "viewer-52b8d0aa"
HOME_TEXT = "Home the gripper? The jaws will open fully. Anything it is holding will be released."


class Maker:
    """Builds servers; at the end every fake robot's forbidden-write count is checked."""

    def __init__(self, factory: Callable[..., ServerRig]) -> None:
        self.factory = factory
        self.rigs: list[ServerRig] = []
        self.owned: list[ServerRig] = []

    def __call__(
        self,
        *,
        robots: int = 1,
        extra: dict[str, Any] | None = None,
        fake: FakeRobotConfig | None = None,
        **kwargs: Any,
    ) -> ServerRig:
        rig = self.factory(
            robots=robots,
            fake_config=fake if fake is not None else server_fake(),
            robot_extra=extra if extra is not None else ee_extra(),
            **kwargs,
        )
        self.rigs.append(rig)
        return rig

    def adopt(self, rig: ServerRig) -> ServerRig:
        """A rig built by the test itself: checked here and stopped here."""
        self.rigs.append(rig)
        self.owned.append(rig)
        return rig


@pytest.fixture
def maker(server_factory: Callable[..., ServerRig]) -> Iterator[Maker]:
    made = Maker(server_factory)
    yield made
    try:
        for rig in made.rigs:
            for fake in rig.fakes:
                assert fake.snapshot().gripper_forbidden_writes == 0, (
                    "a register other than 256 (1), 257 or 259 was written"
                )
    finally:
        for rig in made.owned:
            stop_server(rig)


@pytest.fixture
def tabs() -> Iterator[list[Tab]]:
    opened: list[Tab] = []
    yield opened
    for tab in opened:
        tab.close()


@pytest.fixture
def clients() -> Iterator[list[WsClient]]:
    opened: list[WsClient] = []
    yield opened
    for client in opened:
        client.close()


def holder(rig: ServerRig, tabs: list[Tab], client_id: str = OWNER) -> Tab:
    tab = Tab(rig, client_id)
    tabs.append(tab)
    for robot_id in rig.robot_ids:
        wait_until(lambda rid=robot_id: tab.holds(rid), 4.0, f"the lock of {robot_id}")
    return tab


def gripper_up(rig: ServerRig, *, homed: bool = True) -> None:
    connect_ok(rig, OWNER)
    if homed:
        home_ok(rig, OWNER)


def snap(rig: ServerRig, robot_id: str = "r0") -> Any:
    return fake_of(rig, robot_id).snapshot()


def stop(rig: ServerRig) -> None:
    response = request(rig, "POST", "/stop", json={"reason": "test"})
    assert response.status_code in (200, 202), response.text


def clear_stop(rig: ServerRig) -> None:
    """Clear Stop as the holder, once the sequence is at rest."""
    box: list[Any] = []

    def cleared() -> bool:
        box[:] = [post(rig, "/robots/r0/clear-stop", OWNER)]
        return box[0].status_code in (200, 202)

    wait_until(cleared, 8.0, "Clear Stop accepted")
    wait_until(lambda: not latched(rig), 6.0, "the latch cleared")
    try:
        wait_until(
            lambda: robot_state_name(rig) in ("disabled", "enabled_unclaimed", "enabled_idle"),
            6.0,
            "the state after Clear Stop",
        )
    except AssertionError as exc:
        raise AssertionError(f"{exc}: it is {robot_state_name(rig)}") from None
    wait_no_operation(rig)


def wait_no_operation(rig: ServerRig) -> None:
    """No operation (enable, disable, clear stop...) is pending any more."""
    wait_until(
        lambda: request(rig, "GET", "/robots/r0/state").json()["control"]["operation"] is None,
        6.0,
        "no operation pending",
    )


def latched(rig: ServerRig) -> bool:
    return bool(request(rig, "GET", "/robots/r0/state").json()["control"]["stop"]["latched"])


def wait_latched(rig: ServerRig) -> None:
    wait_until(lambda: latched(rig), 4.0, "the Stop latch")


def assert_refused(response: Any, status: int, code: str) -> dict[str, Any]:
    assert (response.status_code, error_of(response)["code"]) == (status, code), response.text
    return error_of(response)


# -- before Connect: nothing is sent (criterion 4; ruling 117(a)) ----------------------------------


def test_before_connect_every_route_is_end_effector_down_and_no_modbus_command_is_sent(
    maker: Maker, tabs: list[Tab]
) -> None:
    """Criterion 4 (ruling 117(a)): a server start, Enable, Disable and seconds of polling send
    the fake robot no Modbus command; home, move and force answer `end_effector_down`.

    Proven by breaking the product: a manager that polls or creates its master at start, or at
    Enable, fails this test."""
    rig = maker(robots=1)
    holder(rig, tabs)
    fake = fake_of(rig)
    enable_robot(rig, OWNER)
    disabled = post(rig, "/robots/r0/disable", OWNER)
    assert disabled.status_code in (200, 202), disabled.text
    wait_until(lambda: robot_state_name(rig) == "disabled", 8.0, "disabled")
    wait_no_operation(rig)
    refused = [
        move(rig, OWNER, {"opening_permille": 1000}),
        move(rig, OWNER, {"opening_permille": 0, "force_percent": 40}),
        force(rig, OWNER, {"force_percent": 60}),
    ]
    for response in refused:
        error = assert_refused(response, 409, "end_effector_down")
        assert error["robot_id"] == "r0"
        assert error["details"]["state"] == "disabled"
    # Home: the confirmation, if it is issued, is refused by the route the same way
    issued = post(rig, "/robots/r0/confirmations", OWNER, json={"action": "gripper_home"})
    if issued.status_code == 201:
        assert_refused(home(rig, OWNER, issued.json()["token"]), 409, "end_effector_down")
    else:
        assert_refused(issued, 409, "end_effector_down")
    deadline = time.perf_counter() + 4.0  # a few seconds of polling of the state, nothing else
    while time.perf_counter() < deadline:
        assert ee_state(rig)["comms"] == "not_connected"
        time.sleep(0.1)
    state = ee_state(rig)
    assert state == {
        "comms": "not_connected",
        "homed": None,
        "grasp": None,
        "opening_permille": None,
        "target_permille": None,
        "force_percent": None,
        "age_ms": None,
        "reason": None,
        "homing": False,
        "connecting": False,
    }
    assert [r.name for r in fake.received() if r.name in {"modbuscreate", "modbusclose"}] == []
    assert modbus_commands(rig) == []
    assert ee_events(rig) == []
    assert snap(rig).modbus_masters == (False,) * 5


# -- Connect --------------------------------------------------------------------------------------


def test_connect_is_accepted_and_the_state_goes_through_its_stages(
    maker: Maker, tabs: list[Tab]
) -> None:
    """Criteria 1 and 3: `202 {accepted: true}`; `connecting` is true while it runs; at the end
    `comms` is `ok`, not homed, `reason` null; the events say `connecting` then
    `comms_restored`; the first command the fake receives is `ModbusCreate`; `age_ms` is a number
    that rises between polls."""
    rig = maker(robots=1, fake=server_fake(time_scale=1.0))
    holder(rig, tabs)
    fake_of(rig).faults.gripper_silent = "error"  # a reply after 0.2 s: the Connect lasts
    response = connect(rig, OWNER)
    assert (response.status_code, response.json()) == (202, {"accepted": True})
    assert ee_state(rig)["connecting"] is True
    assert ee_state(rig)["comms"] == "not_connected"
    wait_ee(rig, lambda s: s["comms"] == "failed" and not s["connecting"], "the failure")
    # gripper.md 3, step 4: the failed open procedure closes the master it made. That close is
    # the failure's own and is sent by the manager's next cycle, possibly after the `failed`
    # state was published: wait for it, so that the record below holds the second Connect only
    # (ruling 134(g): read too early, the failure's close looked like a second close).
    wait_until(
        lambda: "ModbusClose(0)" in modbus_commands(rig), 3.0, "the failed attempt's own close"
    )
    fake_of(rig).faults.gripper_silent = "off"
    fake_of(rig).clear_received()
    response = connect(rig, OWNER, json={})  # `{}` is as good as no body
    assert (response.status_code, response.json()) == (202, {"accepted": True})
    wait_ee(rig, lambda s: s["comms"] == "ok" and not s["connecting"], "connected")
    state = ee_state(rig)
    assert (state["homed"], state["reason"], state["homing"]) == (False, None, False)
    assert isinstance(state["age_ms"], float)
    # step 1 of the open procedure: the index the failed attempt left is closed first
    after = modbus_commands(rig)
    assert after[0] == "ModbusClose(0)", after
    assert after[1].startswith("ModbusCreate("), after
    assert ee_whats(rig) == [
        ("connecting", None),
        ("comms_failed", "no_answer"),
        ("connecting", None),
        ("comms_restored", None),
    ]
    # `age_ms` rises between polls: two reads between two polls of the gripper
    pair: list[tuple[float, float]] = []

    def rising() -> bool:
        a = ee_state(rig)["age_ms"]
        time.sleep(0.05)
        b = ee_state(rig)["age_ms"]
        if b > a:
            pair.append((a, b))
        return bool(pair)

    wait_until(rising, 4.0, "age_ms rising between two polls")


def test_connect_twice_in_a_row_sends_one_open_procedure_and_a_third_sends_nothing(
    maker: Maker, tabs: list[Tab]
) -> None:
    """The second Connect, while the first runs, is `busy` or accepted and not repeated; after the
    gripper answers, a Connect is accepted and sends nothing (`gripper.md` 3: already connected)."""
    rig = maker(robots=1)
    holder(rig, tabs)
    first = connect(rig, OWNER)
    second = connect(rig, OWNER)
    assert first.status_code == 202
    assert second.status_code in (202, 409), second.text
    if second.status_code == 409:
        assert error_of(second)["code"] == "busy"
    wait_ee(rig, lambda s: s["comms"] == "ok" and not s["connecting"], "connected")
    settle_s(0.3)
    count = len(modbus_commands(rig))
    third = connect(rig, OWNER)
    assert (third.status_code, third.json()) == (202, {"accepted": True})
    settle_s(0.3)
    names = [c.split("(")[0] for c in modbus_commands(rig)]
    assert names.count("ModbusCreate") == 1
    assert "ModbusClose" not in names
    after = modbus_commands(rig)[count:]
    assert all(c.startswith("GetHoldRegs(") for c in after), after  # polls only
    assert sum(snap(rig).modbus_masters) == 1


@pytest.mark.parametrize("body", ['{"a": 1}', "[]", "5", '"x"', '{"force_percent": 50}', "true"])
def test_connect_takes_no_body_other_than_none_or_empty(
    maker: Maker, tabs: list[Tab], body: str
) -> None:
    """Criterion 4: a body other than none or `{}` is `422 invalid_request`, nothing is sent and
    nothing is started."""
    rig = maker(robots=1)
    holder(rig, tabs)
    response = raw(rig, "POST", "/robots/r0/end-effector/connect", OWNER, body)
    error = assert_refused(response, 422, "invalid_request")
    assert error["robot_id"] == "r0"
    settle_s(0.3)
    assert modbus_commands(rig) == []
    assert ee_state(rig)["connecting"] is False
    assert ee_events(rig) == []


def test_connect_without_the_lock_is_403_and_names_no_client_id(
    maker: Maker, tabs: list[Tab]
) -> None:
    """Criterion 4 and ruling 5: `403 not_lock_holder`; the holder's client id is not in it;
    nothing is sent."""
    rig = maker(robots=1)
    holder(rig, tabs)
    viewer = Tab(rig, OTHER)
    tabs.append(viewer)
    wait_until(lambda: viewer.snapshot() != [], 3.0, "the viewer's first message")
    for response in (
        connect(rig, OTHER),
        connect(rig, OTHER, json={}),
        connect(rig, OTHER, json={}),
    ):
        assert_refused(response, 403, "not_lock_holder")
        assert OWNER not in response.text
    settle_s(0.2)
    assert modbus_commands(rig) == []


def test_connect_on_a_robot_without_an_end_effector_is_no_end_effector(
    maker: Maker, tabs: list[Tab]
) -> None:
    rig = maker(robots=1, extra=server_extra())
    holder(rig, tabs)
    error = assert_refused(connect(rig, OWNER), 409, "no_end_effector")
    assert error["robot_id"] == "r0"
    assert request(rig, "GET", "/robots/r0/state").json()["end_effector"] is None
    assert modbus_commands(rig) == []


def test_connect_is_busy_during_a_connect_and_other_routes_wait_for_it(
    maker: Maker, tabs: list[Tab]
) -> None:
    """A Connect while a Connect runs is `409 busy`; while it runs the gripper is not `ok`, so
    move and force answer `end_effector_down` (`gripper.md` 7)."""
    rig = maker(robots=1, fake=server_fake(time_scale=1.0))
    holder(rig, tabs)
    fake_of(rig).faults.gripper_silent = "error"
    assert connect(rig, OWNER).status_code == 202
    assert_refused(connect(rig, OWNER), 409, "busy")
    assert_refused(move(rig, OWNER, {"opening_permille": 500}), 409, "end_effector_down")
    assert_refused(force(rig, OWNER, {"force_percent": 50}), 409, "end_effector_down")
    wait_ee(rig, lambda s: s["comms"] == "failed" and not s["connecting"], "the failure")
    names = [c.split("(")[0] for c in modbus_commands(rig)]
    assert names.count("ModbusCreate") == 1


def test_connect_is_state_refused_where_the_specification_says(
    maker: Maker, tabs: list[Tab]
) -> None:
    """Only `disabled` and `enabled_unclaimed`; `enabled_idle` and a latched Stop are
    `state_refused`, with nothing sent."""
    rig = maker(robots=1)
    holder(rig, tabs)
    enable_robot(rig, OWNER)
    error = assert_refused(connect(rig, OWNER), 409, "state_refused")
    assert (error["details"]["state"], error["details"]["command"]) == (
        "enabled_idle",
        "gripper_connect",
    )
    stop(rig)
    wait_latched(rig)
    error = assert_refused(connect(rig, OWNER), 409, "state_refused")
    assert error["details"]["state"] in ("disabled", "stop_latched")
    clear_stop(rig)
    assert post(rig, "/robots/r0/disable", OWNER).status_code in (200, 202)
    wait_until(lambda: robot_state_name(rig) == "disabled", 8.0, "disabled")
    wait_no_operation(rig)
    # disabled and not latched: accepted again
    assert connect(rig, OWNER).status_code == 202
    wait_ee(rig, lambda s: s["comms"] == "ok", "connected")
    # the two refusals sent nothing: the first command of all is the open procedure's create
    assert modbus_commands(rig)[0].startswith("ModbusCreate(")


def test_connect_with_stop_latched_in_the_disabled_state_is_state_refused(
    maker: Maker, tabs: list[Tab]
) -> None:
    """Ruling (M2) and section 2: Stop is set, the arm disabled: `state_refused` all the same."""
    rig = maker(robots=1)
    holder(rig, tabs)
    stop(rig)
    wait_latched(rig)
    assert_refused(connect(rig, OWNER), 409, "state_refused")
    settle_s(0.3)
    assert modbus_commands(rig) == []
    assert ee_state(rig)["connecting"] is False


FAILURES = [
    ("modbus_create_fails", True, "no_master"),
    ("gripper_silent", "error", "no_answer"),
    ("gripper_first_transaction_fails", True, "no_answer"),
    ("gripper_silent", "timeout", "timeout"),
]


@pytest.mark.parametrize(("fault", "value", "reason"), FAILURES)
def test_a_failed_connect_ends_failed_with_its_reason_in_the_state_and_the_events(
    maker: Maker, tabs: list[Tab], fault: str, value: Any, reason: str
) -> None:
    """Section 2 (`comms_failed`): `failed` with the reason of the step, `connecting` false, the
    other routes `end_effector_down`; the created master is closed (or the cleanup ran); a
    Connect after the fault is gone brings the gripper up (nothing is retried by itself)."""
    rig = maker(robots=1)
    holder(rig, tabs)
    fake = fake_of(rig)
    setattr(fake.faults, fault, value)
    assert connect(rig, OWNER).status_code == 202
    wait_ee(rig, lambda s: s["comms"] == "failed" and not s["connecting"], "a failed connect", 10.0)
    state = ee_state(rig)
    assert state["reason"] == reason
    assert (state["homed"], state["homing"]) == (None, False)
    assert ee_whats(rig) == [("connecting", None), ("comms_failed", reason)]
    event = ee_events(rig)[-1]
    assert event.level in ("warning", "error")
    assert event.data["state"]["reason"] == reason
    # (after a timeout the dashboard link reconnects: while it is down the state refuses first)
    wait_until(lambda: robot_state_name(rig) == "disabled", 6.0, "the arm disabled")
    assert_refused(move(rig, OWNER, {"opening_permille": 500}), 409, "end_effector_down")
    assert_refused(force(rig, OWNER, {"force_percent": 50}), 409, "end_effector_down")
    if reason != "timeout":
        assert sum(snap(rig).modbus_masters) == 0, "the master it created is not closed"
    # nothing is tried again by the server
    count = len(modbus_commands(rig))
    settle_s(1.2)
    assert len(modbus_commands(rig)) == count
    setattr(fake.faults, fault, False if value is True else "off")
    connect_ok(rig, OWNER)
    assert ee_whats(rig)[-1] == ("comms_restored", None)


# -- Phase lock -----------------------------------------------------------------------------------


@pytest.mark.parametrize("passed", [2])
def test_the_gripper_routes_are_phase_locked_until_phase_3_has_passed(
    maker: Maker, tmp_path: Path, passed: int
) -> None:
    """Section 2 and 9.3: a robot that is not simulated and has passed Phase 2 only: every route
    is `403 phase_locked` naming `gripper` and what must be passed, and nothing is sent."""
    write_phase_lock(tmp_path / "data", [PhaseRecord("r0", "127.0.0.1", passed)])
    rig = maker.adopt(
        build_server(
            tmp_path,
            robots=1,
            fake_config=server_fake(),
            robot_extra=ee_extra(),
            simulated=False,
        )
    )
    tab = Tab(rig, OWNER)
    try:
        wait_until(tab.holds, 4.0, "the lock")
        refusals = [
            connect(rig, OWNER),
            connect(rig, OWNER, json={}),
            move(rig, OWNER, {"opening_permille": 500}),
            move(rig, OWNER, {"opening_permille": "bad"}),  # the lock comes before the body
            force(rig, OWNER, {"force_percent": 50}),
            home(rig, OWNER, "any-token"),
        ]
        for response in refusals:
            error = assert_refused(response, 403, "phase_locked")
            assert error["details"] == {
                "capability": "gripper",
                "passed": passed,
                "needs_passed": 3,
            }
            assert error["robot_id"] == "r0"
        settle_s(0.3)
        assert modbus_commands(rig) == []
    finally:
        tab.close()


# -- Home -----------------------------------------------------------------------------------------


def test_home_through_its_confirmation_and_every_way_a_confirmation_is_void(
    maker: Maker, tabs: list[Tab]
) -> None:
    """Section 2, `session.md` 7: the text shown, the token usable once, void from another tab (the
    lock is asked first, the token stays valid), void for another action, unknown, and void when
    the arm has moved; nothing is written to the gripper for any void one; a good one homes."""
    rig = maker(robots=1)
    holder(rig, tabs)
    viewer = Tab(rig, OTHER)
    tabs.append(viewer)
    connect_ok(rig, OWNER)
    issued = home_confirmation(rig, OWNER)
    assert set(issued) == {"token", "action", "message", "expires_in_s"}
    assert (issued["action"], issued["message"]) == ("gripper_home", HOME_TEXT)
    assert issued["expires_in_s"] == pytest.approx(30.0, abs=1.0)
    token = issued["token"]
    # another tab (it does not hold the lock): refused, and the token is still good afterwards
    other = home(rig, OTHER, token)
    assert_refused(other, 403, "not_lock_holder")
    assert OWNER not in other.text
    elsewhere = post(rig, "/robots/r0/confirmations", OTHER, json={"action": "gripper_home"})
    assert_refused(elsewhere, 403, "not_lock_holder")
    # a token for another action
    enable_token = post(rig, "/robots/r0/confirmations", OWNER, json={"action": "enable"})
    assert enable_token.status_code == 201
    wrong = home(rig, OWNER, enable_token.json()["token"])
    error = assert_refused(wrong, 409, "confirmation_void")
    assert error["details"] == {"reason": "other_action"}
    # unknown
    unknown = home(rig, OWNER, "never-issued")
    assert assert_refused(unknown, 409, "confirmation_void")["details"] == {"reason": "unknown"}
    # the arm moved after the confirmation was issued
    place(rig, B)
    moved = home(rig, OWNER, token)
    assert assert_refused(moved, 409, "confirmation_void")["details"] == {"reason": "arm_moved"}
    assert writes_to(rig, 256) == []
    # a good one
    fresh = home_confirmation(rig, OWNER)["token"]
    accepted = home(rig, OWNER, fresh)
    assert (accepted.status_code, accepted.json()) == (202, {"accepted": True})
    wait_ee(rig, lambda s: s["homed"] is True and not s["homing"], "homed", 10.0)
    assert [w for w, _r in ee_whats(rig)][-2:] == ["homing", "homed"]
    assert writes_to(rig, 256) == [1]
    assert snap(rig).gripper_opening_permille == 1000
    # used
    used = home(rig, OWNER, fresh)
    assert assert_refused(used, 409, "confirmation_void")["details"] == {"reason": "used"}
    assert writes_to(rig, 256) == [1]


def test_home_from_a_viewer_with_a_good_token_leaves_the_token_for_the_holder(
    maker: Maker, tabs: list[Tab]
) -> None:
    rig = maker(robots=1)
    holder(rig, tabs)
    viewer = Tab(rig, OTHER)
    tabs.append(viewer)
    connect_ok(rig, OWNER)
    token = home_confirmation(rig, OWNER)["token"]
    assert_refused(home(rig, OTHER, token), 403, "not_lock_holder")
    assert home(rig, OWNER, token).status_code == 202
    wait_ee(rig, lambda s: s["homed"] is True, "homed", 10.0)


def test_home_refusals_not_connected_stop_latched_and_a_bad_body(
    maker: Maker, tabs: list[Tab]
) -> None:
    """`end_effector_down` before Connect; `state_refused` with Stop latched; every malformed body
    `422 invalid_request` and nothing written."""
    rig = maker(robots=1)
    holder(rig, tabs)
    for body in ({}, {"confirm_token": 5}, {"confirm_token": None}, {"confirm_token": "x", "a": 1}):
        assert_refused(
            post(rig, "/robots/r0/end-effector/home", OWNER, json=body), 422, "invalid_request"
        )
    for content in ("", "[]", "5", "null"):
        assert_refused(
            raw(rig, "POST", "/robots/r0/end-effector/home", OWNER, content),
            422,
            "invalid_request",
        )
    connect_ok(rig, OWNER)
    token = home_confirmation(rig, OWNER)["token"]
    stop(rig)
    wait_latched(rig)
    error = assert_refused(home(rig, OWNER, token), 409, "state_refused")
    assert error["details"]["state"] in ("disabled", "stop_latched")
    assert writes_to(rig) == []


HOME_FAILURES: list[tuple[str, dict[str, Any], dict[str, Any], str]] = [
    # name, fake configuration, faults set after Connect, the reason of `home_failed`
    ("inverted_register", {"gripper_open_at_1000": False}, {}, "direction_mismatch"),
    ("closes_to_home", {"gripper_init_direction": 1}, {}, "direction_not_open"),
    ("stops_midway", {}, {"gripper_home_stops_at": 500}, "no_end"),
    ("instant", {}, {"gripper_home_instant": True}, "not_started"),
    ("write_ignored", {}, {"gripper_write_ignored": True}, "not_started"),
    ("silent_error", {}, {"gripper_silent": "error"}, "rejected"),
    ("silent_timeout", {}, {"gripper_silent": "timeout"}, "comms"),
]


@pytest.mark.parametrize(
    ("fake_kw", "faults", "reason"),
    [pytest.param(*row[1:], id=row[0]) for row in HOME_FAILURES],
)
def test_a_home_that_fails_ends_with_home_failed_and_its_reason(
    maker: Maker,
    tabs: list[Tab],
    fake_kw: dict[str, Any],
    faults: dict[str, Any],
    reason: str,
) -> None:
    """Section 2 (`home_failed`): the event and no `homed`; `homed` stays false; the gripper that
    homes by closing receives no write; an inverted register leaves Open and Close refused."""
    rig = maker(robots=1, fake=server_fake(**fake_kw))
    holder(rig, tabs)
    connect_ok(rig, OWNER)
    for name, value in faults.items():
        setattr(fake_of(rig).faults, name, value)
    assert home_request(rig, OWNER).status_code == 202
    wait_until(lambda: "home_failed" in [w for w, _r in ee_whats(rig)], 10.0, "home_failed")
    state = ee_state(rig)
    assert state["homed"] in (False, None)
    assert state["homing"] is False
    failed = [e for e in ee_events(rig) if e.data["what"] == "home_failed"]
    assert [e.data["reason"] for e in failed] == [reason]
    assert "homed" not in [w for w, _r in ee_whats(rig)]
    if reason == "direction_not_open":
        assert writes_to(rig) == [], "a gripper that homes by closing was written to"
    if reason == "comms":
        assert ("comms_failed", "timeout") in ee_whats(rig)
    if reason == "direction_mismatch":
        error = assert_refused(move(rig, OWNER, {"opening_permille": 1000}), 409, "not_homed")
        assert error["details"]["command"] == "gripper_move"
        assert_refused(move(rig, OWNER, {"opening_permille": 0}), 409, "not_homed")


@pytest.mark.slow
def test_a_home_that_never_finishes_times_out(maker: Maker, tabs: list[Tab]) -> None:
    """`home_failed` with reason `timeout` after `HOME_TIMEOUT_S` (15 s, provisional)."""
    rig = maker(robots=1)
    holder(rig, tabs)
    connect_ok(rig, OWNER)
    fake_of(rig).faults.gripper_home_never_finishes = True
    assert home_request(rig, OWNER).status_code == 202
    wait_ee(rig, lambda s: s["homing"] is True, "homing")
    wait_until(lambda: "home_failed" in [w for w, _r in ee_whats(rig)], 25.0, "home_failed")
    assert [e.data["reason"] for e in ee_events(rig) if e.data["what"] == "home_failed"] == [
        "timeout"
    ]
    assert ee_state(rig)["homed"] is False
    assert ee_state(rig)["homing"] is False


def test_a_command_during_a_home_answers_busy_never_not_homed(
    maker: Maker, tabs: list[Tab]
) -> None:
    """Ruling 125(c) and `gripper.md` 7: while a home is in progress a move answers `busy`, never
    `not_homed`. (Being built when this was written: it fails on a `main` that does not have it
    yet; the move answers `not_homed` there.)"""
    rig = maker(robots=1)
    holder(rig, tabs)
    connect_ok(rig, OWNER)
    fake_of(rig).faults.gripper_home_never_finishes = True
    assert home_request(rig, OWNER).status_code == 202
    wait_ee(rig, lambda s: s["homing"] is True, "homing")
    wait_until(lambda: writes_to(rig, 256) == [1], 3.0, "the home's write")
    for response in (
        move(rig, OWNER, {"opening_permille": 500}),
        move(rig, OWNER, {"opening_permille": 0, "force_percent": 30}),
    ):
        assert_refused(response, 409, "busy")
    assert writes_to(rig, 259) == []
    assert writes_to(rig, 257) == []


def test_connect_force_and_a_second_home_are_busy_during_a_home(
    maker: Maker, tabs: list[Tab]
) -> None:
    """Section 2 (`busy`: a home is in progress): Connect, a second Home (with a good
    confirmation) and force are refused, and nothing is written but the first Home's register."""
    rig = maker(robots=1)
    holder(rig, tabs)
    connect_ok(rig, OWNER)
    second = home_confirmation(rig, OWNER)["token"]
    fake_of(rig).faults.gripper_home_never_finishes = True
    assert home_request(rig, OWNER).status_code == 202
    wait_ee(rig, lambda s: s["homing"] is True, "homing")
    wait_until(lambda: writes_to(rig, 256) == [1], 3.0, "the home's write")
    for response in (
        connect(rig, OWNER),
        home(rig, OWNER, second),
        force(rig, OWNER, {"force_percent": 50}),
    ):
        assert_refused(response, 409, "busy")
    assert writes_to(rig) == [1]


# -- Move and force -------------------------------------------------------------------------------


def test_open_close_a_position_force_and_holding_an_object(maker: Maker, tabs: list[Tab]) -> None:
    """Criteria 1 and 3: Open, Close and a position move the simulated jaws; force is written
    and read back; closing on an object gives `holding` with `object_caught`, removing it gives
    `dropped` with `object_dropped`."""
    rig = maker(robots=1)
    holder(rig, tabs)
    connect_ok(rig, OWNER)
    # force is allowed before Home (guard G10 only) and is the first write
    forced = force(rig, OWNER, {"force_percent": 60})
    assert (forced.status_code, forced.json()) == (202, {"accepted": True})
    wait_ee(rig, lambda s: s["force_percent"] == 60, "force 60")
    assert snap(rig).gripper_force == 60
    assert writes_to(rig) == [60]
    # a move before Home
    assert_refused(move(rig, OWNER, {"opening_permille": 500}), 409, "not_homed")
    home_ok(rig, OWNER)
    answers = [move(rig, OWNER, {"opening_permille": 1000})]
    assert answers[0].status_code == 202
    wait_ee(rig, lambda s: s["opening_permille"] == 1000, "open")
    assert snap(rig).gripper_opening_permille == 1000
    for target in (0, 400):
        assert move(rig, OWNER, {"opening_permille": target}).status_code == 202
        wait_ee(
            rig,
            lambda s, t=target: s["opening_permille"] == t and s["target_permille"] == t,
            f"jaws at {target}",
        )
        assert snap(rig).gripper_opening_permille == target
    # a move with its force: the force is written first
    assert move(rig, OWNER, {"opening_permille": 800, "force_percent": 35}).status_code == 202
    wait_ee(rig, lambda s: s["opening_permille"] == 800 and s["force_percent"] == 35, "800, 35")
    assert snap(rig).gripper_force == 35
    # an object 300 wide: closing stops on it
    fake_of(rig).set_gripper_object(300)
    assert move(rig, OWNER, {"opening_permille": 0}).status_code == 202
    wait_ee(rig, lambda s: s["grasp"] == "holding", "holding", 8.0)
    assert 250 <= ee_state(rig)["opening_permille"] <= 350
    wait_until(lambda: "object_caught" in [w for w, _r in ee_whats(rig)], 3.0, "object_caught")
    fake_of(rig).set_gripper_object(None)
    wait_ee(rig, lambda s: s["grasp"] == "dropped", "dropped", 8.0)
    wait_until(lambda: "object_dropped" in [w for w, _r in ee_whats(rig)], 3.0, "object_dropped")
    assert "moved" in [w for w, _r in ee_whats(rig)]
    assert set(writes_to(rig, 256)) <= {1}


def test_move_is_accepted_with_the_arm_enabled(maker: Maker, tabs: list[Tab]) -> None:
    """Section 8.3 criterion 2 through the routes: a move is accepted in `enabled_idle`; a
    Connect there is `state_refused` (tested elsewhere)."""
    rig = maker(robots=1)
    holder(rig, tabs)
    gripper_up(rig)
    enable_robot(rig, OWNER)
    assert move(rig, OWNER, {"opening_permille": 300}).status_code == 202
    wait_ee(rig, lambda s: s["opening_permille"] == 300, "jaws at 300")
    assert force(rig, OWNER, {"force_percent": 70}).status_code == 202
    wait_ee(rig, lambda s: s["force_percent"] == 70, "force 70")


MOVE_BODIES: list[Any] = [
    {},
    {"opening_permille": -1},
    {"opening_permille": 1001},
    {"opening_permille": 500.5},
    {"opening_permille": 500.0},
    {"opening_permille": True},
    {"opening_permille": "500"},
    {"opening_permille": None},
    {"opening_permille": [500]},
    {"opening_permille": 500, "extra": 1},
    {"opening_permille": 500, "force_percent": 19},
    {"opening_permille": 500, "force_percent": 101},
    {"opening_permille": 500, "force_percent": 50.5},
    {"opening_permille": 500, "force_percent": True},
    {"opening_permille": 500, "force_percent": "50"},
    [],
    [500],
    5,
    "500",
]
FORCE_BODIES: list[Any] = [
    {},
    {"force_percent": 19},
    {"force_percent": 101},
    {"force_percent": 50.5},
    {"force_percent": 50.0},
    {"force_percent": True},
    {"force_percent": "50"},
    {"force_percent": None},
    {"force_percent": 50, "extra": 1},
    {"opening_permille": 500},
    [],
    5,
]
RAW_BODIES = ["", " ", "{", '{"opening_permille": NaN}', '{"opening_permille": Infinity}',
              '{"opening_permille": 1e400}', '{"force_percent": NaN}', "null"]  # fmt: skip


def test_every_bad_move_and_force_body_is_422_and_writes_nothing(
    maker: Maker, tabs: list[Tab]
) -> None:
    """Rulings 97, 103(d), 108(a): out of range, fractional, boolean, text, null, extra fields,
    the wrong shape, an empty body, `NaN`, `Infinity`: `422 invalid_request` with the field, and the
    gripper receives nothing."""
    rig = maker(robots=1)
    holder(rig, tabs)
    gripper_up(rig)
    before = (writes_to(rig), snap(rig).gripper_writes_total)
    failures: list[str] = []
    for body in MOVE_BODIES:
        response = move(rig, OWNER, body)
        if response.status_code != 422 or error_of(response)["code"] != "invalid_request":
            failures.append(f"move {body!r}: {response.status_code} {response.text[:120]}")
        elif isinstance(body, dict) and body:
            fields = error_of(response)["details"].get("fields")
            if not fields:
                failures.append(f"move {body!r}: no fields in {response.text[:160]}")
    for body in FORCE_BODIES:
        response = force(rig, OWNER, body)
        if response.status_code != 422 or error_of(response)["code"] != "invalid_request":
            failures.append(f"force {body!r}: {response.status_code} {response.text[:120]}")
    for content in RAW_BODIES:
        for method, path in (
            ("POST", "/robots/r0/end-effector/move"),
            ("PUT", "/robots/r0/end-effector/force"),
        ):
            response = raw(rig, method, path, OWNER, content)
            if response.status_code != 422 or error_of(response)["code"] != "invalid_request":
                failures.append(f"{method} raw {content!r}: {response.status_code}")
    assert failures == []
    settle_s(0.6)
    assert (writes_to(rig), snap(rig).gripper_writes_total) == before


@pytest.mark.serial  # a: a rate: at most five writes for 20 moves in 1 s
def test_a_burst_of_twenty_moves_in_a_second_writes_few_times_and_ends_at_the_last_value(
    maker: Maker, tabs: list[Tab]
) -> None:
    """Criterion 2 (the slider's path): 20 requests in one second produce at most five position
    writes (`MOVE_MIN_INTERVAL_S`, latest wins) and the jaws end at the last value. All 20 are
    answered `202`."""
    rig = maker(robots=1)
    holder(rig, tabs)
    gripper_up(rig)
    values = [100 + 40 * n for n in range(19)] + [777]
    before = len(writes_to(rig, 259))
    start = time.perf_counter()
    statuses: list[int] = []
    for n, value in enumerate(values):
        deadline = start + n * 0.04
        while time.perf_counter() < deadline:
            time.sleep(0.002)
        statuses.append(move(rig, OWNER, {"opening_permille": value}).status_code)
    elapsed = time.perf_counter() - start
    assert statuses == [202] * 20
    assert elapsed < 1.1, f"the burst took {elapsed:.2f} s: the bound below does not apply"
    wait_until(lambda: snap(rig).gripper_reference == 777, 4.0, "the last value written")
    settle_s(0.6)
    written = writes_to(rig, 259)[before:]
    assert 1 <= len(written) <= 5, written
    assert written[-1] == 777
    assert written == sorted(set(written), key=written.index)  # never the same value twice
    wait_ee(rig, lambda s: s["target_permille"] == 777, "the state at the last value")


# -- reconnect, Stop ------------------------------------------------------------------------------


def test_after_a_reconnect_of_the_dashboard_link_nothing_is_sent_until_connect_again(
    maker: Maker, tabs: list[Tab]
) -> None:
    """Ruling 117(a): the link drops (the fake closes the connection): the gripper is
    `not_connected` (`link_lost`), the event `disconnected` says so, no Modbus command follows the
    reconnect, the other routes are `end_effector_down`, and the next Connect closes the old
    master first: after several rounds exactly one master is allocated.

    Proven by breaking the product: a manager that reconnects by itself
    (`self._connect_requested_ns = self._clock_ns()` at the end of `_lose`, the loss of the link)
    fails this test."""
    rig = maker(robots=1)
    holder(rig, tabs)
    gripper_up(rig)
    for round_no in range(3):
        count = len(modbus_commands(rig))
        wait_until(lambda: robot_state_name(rig) == "disabled", 6.0, "disabled")
        fake_of(rig).drop_connections("dashboard")
        wait_ee(
            rig,
            lambda s: s["comms"] == "not_connected" and s["reason"] == "link_lost",
            f"link_lost, round {round_no}",
        )
        wait_until(
            lambda: rig.runtime.registry.snapshot("r0").dashboard.state.value == "up",
            8.0,
            "the dashboard link back",
        )
        settle_s(1.2)
        assert len(modbus_commands(rig)) == count, modbus_commands(rig)[count:]
        assert ee_state(rig)["comms"] == "not_connected"
        assert_refused(move(rig, OWNER, {"opening_permille": 500}), 409, "end_effector_down")
        assert_refused(force(rig, OWNER, {"force_percent": 50}), 409, "end_effector_down")
        assert modbus_commands(rig)[count:] == []
        connect_ok(rig, OWNER)
        after = modbus_commands(rig)[count:]
        assert after[0].startswith("ModbusClose("), after  # the stale index is closed first
        assert [c for c in after if c.startswith("ModbusCreate(")] != []
        assert sum(snap(rig).modbus_masters) == 1, snap(rig).modbus_masters
    assert [e.data["reason"] for e in ee_events(rig) if e.data["what"] == "disconnected"] == [
        "link_lost"
    ] * 3


def test_stop_sends_no_gripper_write_and_a_waiting_move_is_never_written(
    maker: Maker, tabs: list[Tab]
) -> None:
    """Section 9.3 and `gripper.md` 9: with the gripper holding an object, Stop is pressed: the
    fake's `gripper_writes_total` does not change, the object is still held, a move sent while Stop
    is latched is `state_refused`, a move waiting in the slot when Stop was pressed is never
    written (also after Clear Stop), and after Clear Stop a move works.

    This test does not catch a manager that keeps its waiting move across the latch (measured,
    ruling 159(a)): the core's own refusal of a write under a latched Stop is a third rule, and
    the test reads only the value 321. That break is caught by
    `tests/integration/test_gripper.py::test_a_move_waiting_when_stop_is_pressed_is_never_written`
    and, in the manager itself, by
    `tests/unit/core/test_end_effector.py::test_a_latch_seen_in_one_cycle_only_still_discards_the_waiting_request`."""
    rig = maker(robots=1)
    holder(rig, tabs)
    gripper_up(rig)
    fake_of(rig).set_gripper_object(300)
    assert move(rig, OWNER, {"opening_permille": 0}).status_code == 202
    wait_ee(rig, lambda s: s["grasp"] == "holding", "holding", 8.0)
    settle_s(0.3)
    writes_before = snap(rig).gripper_writes_total
    values_before = writes_to(rig, 259)
    # a move in the slot (its predecessor was written less than 250 ms ago), then Stop
    assert move(rig, OWNER, {"opening_permille": 600}).status_code == 202
    assert move(rig, OWNER, {"opening_permille": 321}).status_code == 202
    stop(rig)
    wait_latched(rig)
    after_stop = snap(rig).gripper_writes_total
    settle_s(1.0)
    assert snap(rig).gripper_writes_total == after_stop
    assert after_stop - writes_before <= 1  # at most the move that had already gone out
    assert 321 not in writes_to(rig, 259)[len(values_before) :]
    error = assert_refused(move(rig, OWNER, {"opening_permille": 100}), 409, "state_refused")
    assert error["details"]["state"] in ("disabled", "stop_latched")
    assert_refused(force(rig, OWNER, {"force_percent": 80}), 409, "state_refused")
    assert_refused(connect(rig, OWNER), 409, "state_refused")
    assert snap(rig).gripper_writes_total == after_stop
    state = snap(rig)
    assert state.gripper_object_permille == 300
    clear_stop(rig)
    settle_s(0.6)
    assert 321 not in writes_to(rig, 259)[len(values_before) :], "the waiting move was written"
    assert ee_state(rig)["comms"] == "ok"
    written = snap(rig).gripper_writes_total
    assert move(rig, OWNER, {"opening_permille": 700}).status_code == 202
    wait_until(lambda: snap(rig).gripper_reference == 700, 4.0, "the move written")
    assert snap(rig).gripper_writes_total == written + 1


# -- the second tab, ruling 5 ----------------------------------------------------------------------


def test_the_state_and_the_events_reach_a_second_tab_and_name_no_client(
    maker: Maker, tabs: list[Tab], clients: list[WsClient]
) -> None:
    """Criterion 3 and ruling 5: the viewer's telemetry carries the `end_effector` object of the
    `state` messages (with `connecting` true while a Connect runs) and every `end_effector` event of
    both Connects, a Home and a move; the owner's client id is in nothing the viewer receives
    (telemetry, its own control socket, the answers to its refused requests)."""
    rig = maker(robots=1, fake=server_fake(time_scale=1.0))
    holder(rig, tabs)
    viewer = Tab(rig, OTHER)
    tabs.append(viewer)
    viewer_tel, _welcome = telemetry(rig, client_id=OTHER)
    clients.append(viewer_tel)
    states: list[dict[str, Any]] = []
    events: list[dict[str, Any]] = []
    everything: list[Any] = []

    def gather() -> None:
        for message in viewer_tel.collect(0.05):
            everything.append(message)
            if message["type"] == "state":
                states.append(message["end_effector"])
            elif message["type"] == "events":
                events.extend(e for e in message["events"] if e["kind"] == "end_effector")

    fake_of(rig).faults.gripper_silent = "error"
    assert connect(rig, OWNER).status_code == 202
    wait_until(lambda: (gather(), any(s and s["connecting"] for s in states))[1], 4.0, "connecting")
    wait_until(
        lambda: (gather(), any(e["data"]["what"] == "comms_failed" for e in events))[1],
        4.0,
        "comms_failed",
    )
    fake_of(rig).faults.gripper_silent = "off"
    gripper_up(rig)
    assert move(rig, OWNER, {"opening_permille": 250}).status_code == 202
    wait_until(
        lambda: (gather(), any(e["data"]["what"] == "moved" for e in events))[1], 4.0, "moved"
    )
    gather()
    whats = [e["data"]["what"] for e in events]
    assert whats[:2] == ["connecting", "comms_failed"]
    assert whats[2:] == ["connecting", "comms_restored", "homing", "homed", "moved"]
    assert [e["data"]["reason"] for e in events][:2] == [None, "no_answer"]
    assert all(e["robot_id"] == "r0" for e in events)
    assert {s["comms"] for s in states if s} >= {"not_connected", "failed", "ok"}
    assert any(s and s["homed"] is True for s in states)
    assert all(
        set(s) >= {"comms", "homed", "age_ms", "reason", "homing", "connecting"}
        for s in states
        if s
    )
    # no client id anywhere the viewer can see
    everything.extend(viewer.snapshot())
    everything.append(request(rig, "GET", "/robots/r0/state", client_id=OTHER).json())
    refused = [
        connect(rig, OTHER),
        move(rig, OTHER, {"opening_permille": 1}),
        force(rig, OTHER, {"force_percent": 50}),
        home(rig, OTHER, "token"),
        post(rig, "/robots/r0/confirmations", OTHER, json={"action": "gripper_home"}),
    ]
    for response in refused:
        assert_refused(response, 403, "not_lock_holder")
        everything.append(response.json())
    assert OWNER not in json.dumps(everything, default=dict), "the owner's id reached a tab"
    assert OWNER not in json.dumps([e.data for e in ee_events(rig)], default=dict)


# -- two robots -----------------------------------------------------------------------------------


def test_the_robot_without_a_gripper_answers_no_end_effector_and_is_not_disturbed(
    maker: Maker, tabs: list[Tab], tmp_path: Path
) -> None:
    """Two robots, one with a gripper: every route on the other is `no_end_effector`, it receives
    no Modbus command, its state has no `end_effector`, and the first robot's gripper works."""
    rig = maker.adopt(build_mixed_server(tmp_path, [ee_extra(), server_extra()], server_fake()))
    holder(rig, tabs)
    gripper_up(rig)
    fake_of(rig, "r1").clear_received()
    for response in (
        connect(rig, OWNER, "r1"),
        move(rig, OWNER, {"opening_permille": 500}, "r1"),
        force(rig, OWNER, {"force_percent": 50}, "r1"),
    ):
        error = assert_refused(response, 409, "no_end_effector")
        assert error["robot_id"] == "r1"
    assert_refused(
        post(rig, "/robots/r1/confirmations", OWNER, json={"action": "gripper_home"}),
        409,
        "no_end_effector",
    )
    assert request(rig, "GET", "/robots/r1/state").json()["end_effector"] is None
    assert move(rig, OWNER, {"opening_permille": 450}).status_code == 202
    wait_ee(rig, lambda s: s["opening_permille"] == 450, "jaws at 450")
    settle_s(0.3)
    assert modbus_commands(rig, "r1") == []
    assert ee_events(rig, "r1") == []
    assert snap(rig, "r1").modbus_masters == (False,) * 5
    assert robot_state_name(rig, "r1") == "disabled"


# -- ruling 134(f): the gripper-connecting refusal, and a target register outside its range ------

CONNECTING_WORDS = "The gripper is connecting. Try again when it has finished."


def test_enable_and_power_on_during_a_connect_are_busy_with_its_words(
    maker: Maker, tabs: list[Tab]
) -> None:
    """Rulings 130(b) and 134(f) through the API: while Connect gripper runs (its
    `ModbusCreate` held 0.6 s by the fake), `POST .../enable` (with its token) and
    `POST .../power-on` answer `409 busy` with `details.operation` `gripper_connect` and "The
    gripper is connecting. Try again when it has finished."; nothing is sent for them; once the
    Connect has ended, Enable works."""
    rig = maker(robots=1)
    holder(rig, tabs)
    fake = fake_of(rig)
    fake.faults.reply_delay_by_command = {"modbuscreate": 0.6}
    wait_until(
        lambda: request(rig, "GET", "/robots/r0/state").json()["control"]["at_rest"], 6.0, "rest"
    )
    issued = post(rig, "/robots/r0/confirmations", OWNER, json={"action": "enable"})
    assert issued.status_code == 201, issued.text
    response = connect(rig, OWNER)
    assert response.status_code == 202, response.text
    wait_until(lambda: any(r.name == "modbuscreate" for r in fake.received()), 2.0, "create")
    refused = [
        post(rig, "/robots/r0/enable", OWNER, json={"confirm_token": issued.json()["token"]}),
        post(rig, "/robots/r0/power-on", OWNER),
    ]
    for answer in refused:
        error = assert_refused(answer, 409, "busy")
        assert error["details"]["operation"] == "gripper_connect", error
        assert error["message"] == CONNECTING_WORDS, error
    wait_ee(rig, lambda s: s["comms"] == "ok" and not s["connecting"], "connected")
    fake.faults.reply_delay_by_command = {}
    names = [r.name for r in fake.received()]
    assert "enablerobot" not in names
    assert "poweron" not in names
    enable_robot(rig, OWNER)


def test_a_target_register_outside_0_to_1000_reads_as_no_value(
    maker: Maker, tabs: list[Tab]
) -> None:
    """Ruling 130(e) (R4A-N8)/134(f) through the API: register 259 reads 4000 at Connect (the
    fake's reply to that one read replaced): `comms` `ok`, `target_permille` null."""
    rig = maker(robots=1)
    holder(rig, tabs)
    faults = fake_of(rig).faults
    faults.reply_delay_by_command = {"getholdregs": 0.2}
    response = connect(rig, OWNER)
    assert response.status_code == 202, response.text
    wait_until(lambda: "GetHoldRegs(0,259,1,U16)" in modbus_commands(rig), 3.0, "the 259 read")
    faults.raw_reply_by_command = {"getholdregs": b"0,{4000},GetHoldRegs(0,259,1,U16);"}
    wait_until(lambda: "GetHoldRegs(0,769,1,U16)" in modbus_commands(rig), 3.0, "the next read")
    faults.raw_reply_by_command = {}
    faults.reply_delay_by_command = {}
    wait_ee(rig, lambda s: not s["connecting"], "the Connect ended")
    state = ee_state(rig)
    assert (state["comms"], state["target_permille"]) == ("ok", None), state
