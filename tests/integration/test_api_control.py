"""T4.8 acceptance (x2): the Phase 2 routes, confirmations, the lock and the order of checks."""

from __future__ import annotations

import time
from collections.abc import Iterator
from contextlib import contextmanager
from typing import Any

import pytest
import yaml

from backend.sim import FakeRobotConfig
from tests.serverutil import ServerRig, request
from tests.support import wait_until
from tests.wsutil import WsClient, control, control_states

ENABLE_PAYLOAD_TEXT = "Payload 1.3 kg at (0, 0, 60) mm"


@contextmanager
def tab(rig: ServerRig, client_id: str = "tab-a") -> Iterator[tuple[WsClient, dict[str, Any]]]:
    client, _welcome, states = control(rig, client_id)
    try:
        yield client, control_states(states)
    finally:
        client.close()


def state_of(rig: ServerRig, robot_id: str = "r0") -> dict[str, Any]:
    body: dict[str, Any] = request(rig, "GET", f"/robots/{robot_id}/state").json()
    return body


def wait_state(rig: ServerRig, name: str, robot_id: str = "r0", timeout_s: float = 6.0) -> None:
    wait_until(lambda: state_of(rig, robot_id)["state"] == name, timeout_s, f"state {name}")


def post(rig: ServerRig, path: str, client_id: str, **kwargs: Any) -> Any:
    return request(rig, "POST", path, client_id=client_id, **kwargs)


def confirm(rig: ServerRig, client_id: str, action: str = "enable", robot_id: str = "r0") -> str:
    response = post(rig, f"/robots/{robot_id}/confirmations", client_id, json={"action": action})
    assert response.status_code == 201, response.text
    token: str = response.json()["token"]
    return token


def enable(rig: ServerRig, client_id: str, robot_id: str = "r0") -> Any:
    token = confirm(rig, client_id, robot_id=robot_id)
    return post(rig, f"/robots/{robot_id}/enable", client_id, json={"confirm_token": token})


def at_rest(rig: ServerRig, robot_id: str = "r0") -> bool:
    return bool(state_of(rig, robot_id)["control"]["at_rest"])


# -- the first tab holds, confirmations, enable and disable -----------------------------------


def test_the_first_tab_holds_control_and_the_second_does_not(server: ServerRig) -> None:
    with tab(server, "tab-a") as (_a, a_states), tab(server, "tab-b") as (_b, b_states):
        for robot_id in server.robot_ids:
            assert a_states[robot_id]["you_hold"] is True
            assert a_states[robot_id]["lock"]["holder_client_id"] == "tab-a"
            assert b_states[robot_id]["you_hold"] is False
            # ruling 5: the second tab sees the label and you_hold, never the holder's id
            assert b_states[robot_id]["lock"]["holder_client_id"] is None
            assert b_states[robot_id]["lock"]["holder_label"]


def test_confirmation_text_enable_disable_and_the_second_tab_is_refused(server: ServerRig) -> None:
    with tab(server, "tab-a"), tab(server, "tab-b"):
        response = post(server, "/robots/r0/confirmations", "tab-a", json={"action": "enable"})
        assert response.status_code == 201
        body = response.json()
        assert set(body) == {"token", "action", "message", "expires_in_s"}
        assert body["action"] == "enable"
        assert ENABLE_PAYLOAD_TEXT in body["message"]
        assert 0 < body["expires_in_s"] <= 30.0
        # the second tab is refused on every lock route
        refused = post(server, "/robots/r0/confirmations", "tab-b", json={"action": "enable"})
        assert (refused.status_code, refused.json()["error"]["code"]) == (403, "not_lock_holder")
        assert refused.json()["error"]["details"]["holder_client_id"] is None  # ruling 5
        # the holder enables: 202 with an operation id
        server.fakes[0].clear_received()
        wait_until(lambda: at_rest(server), 5.0, "at rest")
        accepted = post(server, "/robots/r0/enable", "tab-a", json={"confirm_token": body["token"]})
        assert accepted.status_code == 202, accepted.text
        assert set(accepted.json()) == {"operation_id", "kind"}
        assert accepted.json()["kind"] == "enable"
        wait_state(server, "enabled_idle")
        assert server.fakes[0].snapshot().payload == (1.3, 0.0, 0.0, 60.0)
        disabled = post(server, "/robots/r0/disable", "tab-a")
        assert disabled.status_code == 202
        assert disabled.json()["kind"] == "disable"
        wait_state(server, "disabled")
    if len(server.fakes) == 2:
        assert state_of(server, "r1")["state"] == "disabled"  # the other robot was never touched


def test_a_confirmation_is_void_after_use_from_another_tab_and_for_other_actions(
    server: ServerRig,
) -> None:
    with tab(server, "tab-a"):
        wait_until(lambda: at_rest(server), 5.0, "at rest")
        token = confirm(server, "tab-a")
        first = post(server, "/robots/r0/enable", "tab-a", json={"confirm_token": token})
        assert first.status_code == 202
        wait_state(server, "enabled_idle")
        used = post(server, "/robots/r0/enable", "tab-a", json={"confirm_token": token})
        assert (used.status_code, used.json()["error"]["code"]) == (409, "confirmation_void")
        assert used.json()["error"]["details"]["reason"] == "used"
        unknown = post(server, "/robots/r0/enable", "tab-a", json={"confirm_token": "nope"})
        assert unknown.json()["error"]["details"]["reason"] == "unknown"
        # drag and gripper confirmations are Phase 4
        for action in ("drag_start", "gripper_home"):
            response = post(server, "/robots/r0/confirmations", "tab-a", json={"action": action})
            assert (response.status_code, response.json()["error"]["details"]) == (
                501,
                {"phase": 4},
            )
        bad = post(server, "/robots/r0/confirmations", "tab-a", json={"action": "jog"})
        assert bad.status_code == 422


def test_a_confirmation_is_void_after_a_session_reset_and_after_the_arm_moved(
    server: ServerRig,
) -> None:
    with tab(server, "tab-a"):
        wait_until(lambda: at_rest(server), 5.0, "at rest")
        token = confirm(server, "tab-a")
        server.fakes[0].set_alarms(controller=[17])  # an alarm resets the session (epoch + 1)
        wait_state(server, "error")
        server.fakes[0].set_alarms()
        wait_state(server, "disabled")
        wait_until(lambda: at_rest(server), 5.0, "at rest")
        response = post(server, "/robots/r0/enable", "tab-a", json={"confirm_token": token})
        assert response.status_code == 409
        assert response.json()["error"]["details"]["reason"] == "session_reset"
        token = confirm(server, "tab-a")
        joints = list(server.fakes[0].snapshot().joints_deg)
        joints[5] += 2.0  # more than the 0.5 deg tolerance
        server.fakes[0].set_joints(joints)
        time.sleep(0.2)
        wait_until(lambda: at_rest(server), 5.0, "at rest")
        response = post(server, "/robots/r0/enable", "tab-a", json={"confirm_token": token})
        assert response.json()["error"]["details"]["reason"] == "arm_moved"


def test_enable_without_the_confirmation_body_is_a_validation_error(server: ServerRig) -> None:
    with tab(server, "tab-a"):
        response = post(server, "/robots/r0/enable", "tab-a", json={})
        assert (response.status_code, response.json()["error"]["code"]) == (422, "invalid_request")


def test_power_on_clear_errors_speed_and_acknowledge(server: ServerRig) -> None:
    with tab(server, "tab-a"):
        wait_state(server, "disabled")
        # power-on from disabled is refused by the table
        refused = post(server, "/robots/r0/power-on", "tab-a")
        assert (refused.status_code, refused.json()["error"]["code"]) == (409, "state_refused")
        # clear-errors from an error state
        server.fakes[0].set_alarms(controller=[17])
        wait_state(server, "error")
        cleared = post(server, "/robots/r0/clear-errors", "tab-a")
        assert cleared.status_code == 202
        assert cleared.json()["kind"] == "clear_error"
        wait_state(server, "disabled")
        # speed
        speed = request(
            server, "PUT", "/robots/r0/speed", client_id="tab-a", json={"fraction": 0.5}
        )
        assert speed.status_code == 200
        body = speed.json()
        assert body["fraction"] == 0.5
        assert body["joint_speed_deg_s"] > 0
        assert body["tool_speed_mm_s"] > 0
        too_fast = request(
            server, "PUT", "/robots/r0/speed", client_id="tab-a", json={"fraction": 1.5}
        )
        assert (too_fast.status_code, too_fast.json()["error"]["code"]) == (422, "invalid_request")
        too_slow = request(
            server, "PUT", "/robots/r0/speed", client_id="tab-a", json={"fraction": 0.01}
        )
        assert too_slow.status_code == 422
        assert state_of(server)["control"]["speed_fraction"] == 0.5
        # acknowledge with nothing latched
        ack = post(server, "/robots/r0/external-control/acknowledge", "tab-a")
        assert (ack.status_code, ack.json()["error"]["code"]) == (409, "not_external")


def test_power_on_from_powered_off(server_factory: Any) -> None:
    rig = server_factory(
        robots=1, fake_config=FakeRobotConfig(time_scale=20.0, initial_powered=False)
    )
    with tab(rig, "tab-a"):
        wait_state(rig, "powered_off")
        response = post(rig, "/robots/r0/power-on", "tab-a")
        assert response.status_code == 202
        assert response.json()["kind"] == "power_on"
        wait_state(rig, "disabled", timeout_s=8.0)


def test_clear_stop_needs_the_lock_and_a_finished_stop(server: ServerRig) -> None:
    with tab(server, "tab-a"), tab(server, "tab-b"):
        stop = request(server, "POST", "/stop", json={"reason": "test"})
        assert stop.status_code == 200
        wait_until(
            lambda: state_of(server)["control"]["stop"]["phase"] == "at_rest", 5.0, "at_rest"
        )
        other = post(server, "/robots/r0/clear-stop", "tab-b")
        assert (other.status_code, other.json()["error"]["code"]) == (403, "not_lock_holder")
        cleared = post(server, "/robots/r0/clear-stop", "tab-a")
        assert cleared.status_code == 202, cleared.text
        wait_until(lambda: not state_of(server)["control"]["stop"]["latched"], 5.0, "cleared")
        again = post(server, "/robots/r0/clear-stop", "tab-a")
        assert again.status_code == 409


def test_the_second_tab_may_always_stop_and_stop_answers_for_every_robot(
    server: ServerRig,
) -> None:
    with tab(server, "tab-a"), tab(server, "tab-b"):
        response = request(server, "POST", "/stop", client_id="tab-b", json={})
        assert response.status_code == 200
        assert len(response.json()["robots"]) == len(server.robot_ids)


def test_stop_latches_every_robot_when_one_of_two_is_disconnected(
    server_factory: Any,
) -> None:
    rig = server_factory(robots=2)
    rig.fakes[1].set_listening("dashboard", False)
    rig.fakes[1].set_listening("feedback", False)
    rig.fakes[1].drop_connections("dashboard")
    rig.fakes[1].drop_connections("feedback")
    wait_state(rig, "disconnected", robot_id="r1")
    # `sent_to_robot` for r0 needs both of its links up (api.md 5.4); a starved machine may have
    # one down for a moment. Wait for that condition; the latch itself is asserted at once.
    wait_until(
        lambda: all(state_of(rig)[key]["state"] == "up" for key in ("dashboard", "feedback_link")),
        15.0,
        "r0 links up",
    )
    response = request(rig, "POST", "/stop", json={})
    assert response.status_code == 200
    by_id = {r["robot_id"]: r for r in response.json()["robots"]}
    assert set(by_id) == {"r0", "r1"}
    assert all(r["latched"] for r in by_id.values())
    assert by_id["r0"]["sent_to_robot"] is True
    assert by_id["r1"]["sent_to_robot"] is False  # not connected (api.md 5.4)
    assert state_of(rig, "r1")["control"]["stop"]["latched"] is True


def test_put_payload_saves_the_configuration_and_publishes_an_event(server: ServerRig) -> None:
    with tab(server, "tab-a"):
        body = {"mass_kg": 0.8, "center_mm": [1.0, 2.0, 70.0]}
        response = request(server, "PUT", "/robots/r0/config/payload", client_id="tab-a", json=body)
        assert response.status_code == 200, response.text
        change = response.json()
        assert change["saved"] is True
        assert change["restart_required"] is True
        saved = yaml.safe_load((server.runtime.options.config_path).read_text(encoding="utf-8"))
        assert saved["robots"][0]["payload"]["mass_kg"] == 0.8
        view = request(server, "GET", "/config").json()
        assert view["restart_pending"] is True
        invalid = request(
            server,
            "PUT",
            "/robots/r0/config/payload",
            client_id="tab-a",
            json={"mass_kg": 9.0, "center_mm": [0, 0, 0]},
        )
        assert (invalid.status_code, invalid.json()["error"]["code"]) == (422, "invalid_request")
        # the running payload is unchanged until a restart
        wait_until(lambda: at_rest(server), 5.0, "at rest")
        assert enable(server, "tab-a").status_code == 202
        wait_state(server, "enabled_idle")
        assert server.fakes[0].snapshot().payload == (1.3, 0.0, 0.0, 60.0)


def test_the_order_of_checks_for_a_lock_route(server: ServerRig) -> None:
    """Origin, token, build, robot, implemented, lock, confirmation, admission - first failure."""
    with tab(server, "tab-a"):
        # lock beats confirmation: another client with a bad token is refused for the lock
        other = post(server, "/robots/r0/enable", "tab-b", json={"confirm_token": "x"})
        assert other.json()["error"]["code"] == "not_lock_holder"
        # the holder with a bad token is refused for the confirmation, before admission
        server.fakes[0].set_alarms(controller=[17])
        wait_state(server, "error")
        bad = post(server, "/robots/r0/enable", "tab-a", json={"confirm_token": "x"})
        assert bad.json()["error"]["code"] == "confirmation_void"
        # a valid confirmation reaches admission, which refuses the state
        server.fakes[0].set_alarms()
        wait_state(server, "disabled")
        wait_until(lambda: at_rest(server), 5.0, "at rest")
        token = confirm(server, "tab-a")
        assert enable(server, "tab-a").status_code == 202
        wait_state(server, "enabled_idle")
        refused = post(server, "/robots/r0/enable", "tab-a", json={"confirm_token": token})
        assert refused.status_code == 409


@pytest.mark.parametrize("path", ["power-on", "disable", "clear-errors", "clear-stop"])
def test_phase_2_routes_on_an_unknown_robot_are_unknown_robot(server: ServerRig, path: str) -> None:
    response = post(server, f"/robots/zz/{path}", "tab-a")
    assert (response.status_code, response.json()["error"]["code"]) == (404, "unknown_robot")
