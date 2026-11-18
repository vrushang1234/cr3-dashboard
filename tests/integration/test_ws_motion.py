"""T5.11 (M5 section 7.2): the motion messages of `/ws/control` against a real server.

The order of checks of a `motion_start` (BOARD.md ruling 35), every refusal code, ownership, the
connection closing or being replaced, the lock lost, a client that falls silent, and the shutdown
`halt`. In every test each `motion_start` is answered by exactly one `started` or `refused` and
each started motion by at most one `ended` (api.md 6.3): `Tab.check_one_answer_and_one_end`.
The plan routes and the joint-limits route are in `test_api_plans.py`; the timing criteria (3 and 5)
are in `test_ws_motion_timing.py`.
"""

from __future__ import annotations

import time
import uuid
from collections.abc import Iterator
from typing import Any

import pytest

from tests.conftest import ServerFactory
from tests.motionutil import START, limits_for
from tests.serverutil import ServerRig, request
from tests.support import wait_until
from tests.wsmotion import (
    Tab,
    enable_robot,
    plan_through_the_route,
    post,
    server_extra,
    server_fake,
)
from tests.wsutil import telemetry


@pytest.fixture
def tabs() -> Iterator[list[Tab]]:
    opened: list[Tab] = []
    yield opened
    for tab in opened:
        tab.close()


def open_tab(tabs: list[Tab], rig: ServerRig, client_id: str, **kw: Any) -> Tab:
    tab = Tab(rig, client_id, **kw)
    tabs.append(tab)
    return tab


@pytest.fixture(params=[1, 2], ids=["one-robot", "two-robots"])
def rig(request: pytest.FixtureRequest, server_factory: ServerFactory) -> ServerRig:
    return server_factory(
        robots=request.param, fake_config=server_fake(), robot_extra=server_extra()
    )


@pytest.fixture
def one(server_factory: ServerFactory) -> ServerRig:
    return server_factory(robots=1, fake_config=server_fake(), robot_extra=server_extra())


def core_events(rig: ServerRig, kind: str = "motion") -> list[Any]:
    events, _ = rig.runtime.registry.events.since(0, limit=5000)
    return [e for e in events if e.kind == kind]


def ended_reason(rig: ServerRig, motion_id: str) -> str | None:
    for e in core_events(rig):
        if e.data["motion_id"] == motion_id and e.data["what"] == "ended":
            reason: str | None = e.data["end_reason"]
            return reason
    return None


def wait_ended(rig: ServerRig, motion_id: str, timeout_s: float = 4.0) -> str | None:
    wait_until(lambda: ended_reason(rig, motion_id) is not None, timeout_s, "the motion to end")
    return ended_reason(rig, motion_id)


def motion_record(rig: ServerRig, motion_id: str, robot_id: str = "r0") -> dict[str, Any]:
    holder: list[dict[str, Any]] = []

    def found() -> bool:
        rows = rig.runtime.registry.unit(robot_id).diagnostics_view().motion_records
        holder[:] = [dict(r) for r in rows if r.get("motion_id") == motion_id]
        return bool(holder)

    wait_until(found, 4.0, "the motion record")
    return holder[0]


def fake_speed(rig: ServerRig, joint: int = 1, robot: int = 0) -> float:
    return abs(rig.fakes[robot].snapshot().joint_speeds_deg_s[joint - 1])


# -- the happy path, once per robot --------------------------------------------------------------


def test_a_jog_is_started_heartbeated_released_and_ended_on_each_robot(
    rig: ServerRig, tabs: list[Tab]
) -> None:
    a = open_tab(tabs, rig, "tab-a")
    for robot_id in rig.robot_ids:
        enable_robot(rig, "tab-a", robot_id)
    for index, robot_id in enumerate(rig.robot_ids):
        before = rig.fakes[index].snapshot().joints_deg
        motion_id = a.start_jog(2, 1, robot_id=robot_id)
        started = a.wait_motion(motion_id, "started")
        assert started["robot_id"] == robot_id
        assert started["code"] is None
        assert started["end_reason"] is None
        assert started["message"]
        beats = a.heartbeats(motion_id, robot_id)
        wait_until(lambda i=index: fake_speed(rig, 2, i) > 1.0, 3.0, "the arm moving")
        a.stop_motion(motion_id, robot_id)
        ended = a.wait_motion(motion_id, "ended")
        beats.set()
        assert ended["end_reason"] == "released"
        assert ended["code"] is None
        after = rig.fakes[index].snapshot().joints_deg
        assert after[1] > before[1] + 0.3
        # only J2 of this robot moved, and the other robots did not
        assert all(abs(after[j] - before[j]) < 0.01 for j in (0, 2, 3, 4, 5))
        others = [k for k in range(len(rig.fakes)) if k != index]
        for k in others:
            assert fake_speed(rig, 2, k) < 0.1
    a.check_one_answer_and_one_end()


def test_a_motion_that_arrives_says_arrived_and_a_step_needs_no_heartbeats(
    server_factory: ServerFactory, tabs: list[Tab]
) -> None:
    rig = server_factory(
        robots=1,
        fake_config=server_fake(limits_for(3, 1, 3.0)),
        robot_extra=server_extra(limits_for(3, 1, 3.0)),
    )
    a = open_tab(tabs, rig, "tab-a")
    enable_robot(rig, "tab-a")
    request(rig, "PUT", "/robots/r0/speed", client_id="tab-a", json={"fraction": 0.5})
    motion_id = a.start_jog(3, 1)
    a.wait_motion(motion_id, "started")
    beats = a.heartbeats(motion_id)
    ended = a.wait_motion(motion_id, "ended", 8.0)
    beats.set()
    assert ended["end_reason"] == "arrived"
    assert rig.fakes[0].snapshot().joints_deg[2] == pytest.approx(START[2] + 3.0, abs=0.05)
    a.check_one_answer_and_one_end()
    # a plan (click) runs without a single heartbeat
    plan = plan_through_the_route(rig, "tab-a", axis="y", direction=-1, step=1)
    assert plan["status"] == "ready", plan["refusal"]
    step_id = a.start_plan(plan["plan_id"])
    a.wait_motion(step_id, "started")
    ended = a.wait_motion(step_id, "ended", 8.0)
    assert ended["end_reason"] == "arrived"
    a.check_one_answer_and_one_end()


# -- the order of checks (ruling 35) -------------------------------------------------------------


def test_a_malformed_start_is_bad_message_even_when_a_later_check_would_also_fail(
    one: ServerRig, tabs: list[Tab]
) -> None:
    a = open_tab(tabs, one, "tab-a")
    b = open_tab(tabs, one, "tab-b", sync=False)  # not the holder, not synced
    # joint 0, joint 9, direction 0: the message parses but cannot be a joint; empty motion id
    for kind, motion in (
        ("joint 9", {"kind": "joint_jog", "joint": 9, "direction": 1}),
        ("joint 0", {"kind": "joint_jog", "joint": 0, "direction": 1}),
        ("direction 0", {"kind": "joint_jog", "joint": 1, "direction": 0}),
        ("no kind", {"joint": 1, "direction": 1}),
    ):
        motion_id = uuid.uuid4().hex
        b.sent_ids.append(motion_id)
        b.send({"type": "motion_start", "robot_id": "r0", "motion_id": motion_id, "motion": motion})
        refused = b.wait_motion(motion_id, "refused")
        assert refused["code"] == "bad_message", kind
    b.send(
        {
            "type": "motion_start",
            "robot_id": "r0",
            "motion_id": "",
            "motion": {"kind": "joint_jog", "joint": 1, "direction": 1},
        }
    )
    answer = b.wait_for(lambda m: m["type"] == "motion_state" and m["motion_id"] == "", 3.0)
    assert (answer["status"], answer["code"]) == ("refused", "bad_message")
    b.check_one_answer_and_one_end()
    a.check_one_answer_and_one_end()


def test_not_lock_holder_comes_before_not_synced_and_not_synced_before_late(
    one: ServerRig, tabs: list[Tab]
) -> None:
    unsynced_holder = open_tab(tabs, one, "tab-a", sync=False)  # the first tab holds the lock
    other = open_tab(tabs, one, "tab-b", sync=False)
    # the second tab: neither holder nor synced nor on time: the lock comes first
    m1 = other.start_jog(age_ms=400)
    assert other.wait_motion(m1, "refused")["code"] == "not_lock_holder"
    # the holder, not yet synced and also late: not_synced comes first
    m2 = unsynced_holder.start_jog(age_ms=400)
    assert unsynced_holder.wait_motion(m2, "refused")["code"] == "not_synced"
    unsynced_holder.sync()
    # synced, but late
    m3 = unsynced_holder.start_jog(age_ms=400)
    assert unsynced_holder.wait_motion(m3, "refused")["code"] == "late"
    other.check_one_answer_and_one_end()
    unsynced_holder.check_one_answer_and_one_end()


def test_late_comes_before_motion_active_and_the_limit_is_150_ms(
    one: ServerRig, tabs: list[Tab]
) -> None:
    a = open_tab(tabs, one, "tab-a")
    enable_robot(one, "tab-a")
    # A tab that stalls sends nothing for a while, so its next message is old when it arrives
    # (`t_ms` never goes back): the first motion, never heartbeated, lives 300 ms, in which the
    # tab can send a start that is 100 ms old (on time) and one that is 160 ms old (late).
    for _attempt in range(4):
        first = a.start_jog(1, 1)
        a.wait_motion(first, "started")
        time.sleep(0.12)
        on_time = a.start_jog(2, 1, age_ms=100)
        wait_until(lambda m=on_time: a.motion_states(m) != [], 2.0, "an answer")
        late = a.start_jog(2, 1, age_ms=160)
        wait_until(lambda m=late: a.motion_states(m) != [], 2.0, "an answer")
        still_active = ended_reason(one, first) is None
        wait_ended(one, first, 3.0)
        wait_until(lambda: one.runtime.registry.snapshot("r0").control.at_rest, 4.0, "at rest")
        if still_active:
            break
    assert still_active, "the first motion ended before the late start was sent"
    # 100 ms old is on time: the next check, motion_active, answers. 160 ms is late, and `late`
    # is checked before `motion_active`.
    assert a.motion_states(on_time)[0]["code"] == "motion_active"
    assert a.motion_states(late)[0]["code"] == "late"
    a.check_one_answer_and_one_end()


def test_a_reused_id_is_bad_message_then_motion_active_and_an_earlier_failure_wins(
    one: ServerRig, tabs: list[Tab]
) -> None:
    a = open_tab(tabs, one, "tab-a")
    b = open_tab(tabs, one, "tab-b")
    enable_robot(one, "tab-a")
    first = a.start_jog(1, 1)
    a.wait_motion(first, "started")
    beats = a.heartbeats(first)
    # the id of the active motion again: a reused id answers bad_message before motion_active
    a.start_jog(1, 1, motion_id=first)
    refused = a.wait_motion(first, "refused")
    assert refused["code"] == "bad_message"
    # a new id while one is active: motion_active
    other = a.start_jog(1, 1)
    assert a.wait_motion(other, "refused")["code"] == "motion_active"
    # a reused id from a client that also fails an earlier check gets the earlier code
    b.sent_ids.append(first)
    b.send(
        {
            "type": "motion_start",
            "robot_id": "r0",
            "motion_id": first,
            "motion": {"kind": "joint_jog", "joint": 1, "direction": 1},
        }
    )
    reply = b.wait_for(lambda m: m["type"] == "motion_state" and m["motion_id"] == first, 3.0)
    assert reply["code"] == "not_lock_holder"
    a.stop_motion(first)
    a.wait_motion(first, "ended")
    beats.set()
    # after it ended, the id is still never accepted again
    reuse = a.start_jog(1, 1, motion_id=first)
    assert reuse == first
    wait_until(
        lambda: len([m for m in a.motion_states(first) if m["status"] == "refused"]) >= 2,
        3.0,
        "the second refusal of the reused id",
    )
    assert [m for m in a.motion_states(first) if m["status"] == "refused"][-1][
        "code"
    ] == "bad_message"
    assert len([m for m in a.motion_states(first) if m["status"] == "started"]) == 1


def test_motion_active_comes_before_the_plan_token_check(one: ServerRig, tabs: list[Tab]) -> None:
    a = open_tab(tabs, one, "tab-a")
    enable_robot(one, "tab-a")
    first = a.start_jog(1, 1)
    a.wait_motion(first, "started")
    beats = a.heartbeats(first)
    second = a.start_plan("no-such-plan")  # void as well, but the registry answers first
    assert a.wait_motion(second, "refused")["code"] == "motion_active"
    a.stop_motion(first)
    a.wait_motion(first, "ended")
    beats.set()
    third = a.start_plan("no-such-plan")
    refused = a.wait_motion(third, "refused")
    assert refused["code"] == "plan_void"
    assert "unknown" in refused["message"]
    a.check_one_answer_and_one_end()


def test_the_core_refusals_arrive_as_the_cores_codes(
    server_factory: ServerFactory, tabs: list[Tab]
) -> None:
    rig = server_factory(
        robots=1,
        fake_config=server_fake(limits_for(1, 1, 0.02)),
        robot_extra=server_extra(limits_for(1, 1, 0.02)),
    )
    a = open_tab(tabs, rig, "tab-a")
    # the arm is disabled: the state refuses
    disabled = a.start_jog(1, -1)
    assert a.wait_motion(disabled, "refused")["code"] == "state_refused"
    enable_robot(rig, "tab-a")
    at_limit = a.start_jog(1, 1)  # 0.02 deg of room: below the 0.05 deg minimum
    refused = a.wait_motion(at_limit, "refused")
    assert refused["code"] == "at_limit"
    assert "Joint 1" in refused["message"]
    unknown = uuid.uuid4().hex
    a.sent_ids.append(unknown)
    a.send(
        {
            "type": "motion_start",
            "robot_id": "nobody",
            "motion_id": unknown,
            "motion": {"kind": "joint_jog", "joint": 1, "direction": 1},
        }
    )
    assert a.wait_motion(unknown, "refused")["code"] == "unknown_robot"
    # and the arm did not move for any of it
    assert rig.fakes[0].snapshot().servoj_total == 0
    a.check_one_answer_and_one_end()


def test_without_joint_limits_a_start_is_refused_limits_not_configured(
    server_factory: ServerFactory, tabs: list[Tab]
) -> None:
    rig = server_factory(robots=1, fake_config=server_fake(None), robot_extra=server_extra(None))
    a = open_tab(tabs, rig, "tab-a")
    enable_robot_no_motion_link(rig)
    motion_id = a.start_jog(1, 1)
    assert a.wait_motion(motion_id, "refused")["code"] == "limits_not_configured"
    a.check_one_answer_and_one_end()


def enable_robot_no_motion_link(rig: ServerRig) -> None:
    """Enable without waiting for the motion link (there is none without limits)."""
    wait_until(lambda: rig.runtime.registry.snapshot("r0").control.at_rest, 6.0, "at rest")
    token = post(rig, "/robots/r0/confirmations", "tab-a", json={"action": "enable"}).json()[
        "token"
    ]
    assert post(rig, "/robots/r0/enable", "tab-a", json={"confirm_token": token}).status_code == 202
    wait_until(
        lambda: request(rig, "GET", "/robots/r0/state").json()["state"] == "enabled_idle", 8.0
    )


# -- ownership -----------------------------------------------------------------------------------


def test_another_clients_heartbeat_and_stop_are_ignored_and_motion_state_goes_only_to_the_owner(
    one: ServerRig, tabs: list[Tab]
) -> None:
    a = open_tab(tabs, one, "tab-a")
    b = open_tab(tabs, one, "tab-b")
    enable_robot(one, "tab-a")
    motion_id = a.start_jog(1, 1)
    a.wait_motion(motion_id, "started")
    # B beats and stops a motion that is not its own: nothing happens
    for _ in range(8):
        b.heartbeat_once(motion_id)
        time.sleep(0.1)
    b.stop_motion(motion_id)
    time.sleep(0.3)
    # A sent no heartbeat: the watchdog ended the motion although B "beat"
    assert wait_ended(one, motion_id, 3.0) == "heartbeat_lost"
    a.wait_motion(motion_id, "ended")
    # a second motion: B's stop does not end it; A's own heartbeats keep it
    second = a.start_jog(1, -1)
    a.wait_motion(second, "started")
    beats = a.heartbeats(second)
    b.stop_motion(second)
    time.sleep(0.5)
    assert ended_reason(one, second) is None
    assert fake_speed(one) > 1.0
    a.stop_motion(second)
    ended = a.wait_motion(second, "ended")
    beats.set()
    assert ended["end_reason"] == "released"
    # B never received a motion_state, and its error messages are not about those motions
    assert b.motion_states() == []
    # nothing in what B received names A or A's motions
    raw = repr(b.snapshot())
    assert "tab-a" not in raw
    assert motion_id not in raw
    assert second not in raw
    # and what A received names no other client
    assert "tab-b" not in repr(a.snapshot())
    a.check_one_answer_and_one_end()


def test_no_client_id_of_a_motion_reaches_another_client_by_state_or_event(
    one: ServerRig, tabs: list[Tab]
) -> None:
    a = open_tab(tabs, one, "tab-a")
    enable_robot(one, "tab-a")
    watcher, _welcome = telemetry(one, client_id="tel-watcher", plots=False)
    try:
        motion_id = a.start_jog(1, 1)
        a.wait_motion(motion_id, "started")
        beats = a.heartbeats(motion_id)
        time.sleep(0.5)
        seen = watcher.collect(0.5)
        a.stop_motion(motion_id)
        a.wait_motion(motion_id, "ended")
        beats.set()
        seen += watcher.collect(0.6)
    finally:
        watcher.close()
    states = [m for m in seen if m["type"] == "state" and m["robot_id"] == "r0"]
    assert any(s["control"]["motion"] is not None for s in states)
    for s in states:
        motion = s["control"]["motion"]
        if motion is not None:
            assert motion["owner_client_id"] is None
            assert motion["kind"] == "joint_jog"
    assert "tab-a" not in repr(seen)
    rest = request(one, "GET", "/robots/r0/state", client_id="tab-b").json()
    assert "tab-a" not in repr(rest)


# -- the owner's connection ends, is replaced, falls silent, loses the lock ----------------------


def test_closing_the_owners_socket_stops_the_motion_at_once_with_connection_closed(
    one: ServerRig, tabs: list[Tab]
) -> None:
    a = open_tab(tabs, one, "tab-a")
    enable_robot(one, "tab-a")
    motion_id = a.start_jog(1, 1)
    a.wait_motion(motion_id, "started")
    beats = a.heartbeats(motion_id)
    wait_until(lambda: fake_speed(one) > 3.0, 3.0, "the arm moving")
    closed_ns = time.perf_counter_ns()
    beats.set()
    a.close()
    assert wait_ended(one, motion_id, 3.0) == "connection_closed"
    # the stop began at once: well before the 300 ms of the watchdog could have ended it
    record = motion_record(one, motion_id)
    assert (record["stop_begin_ns"] - closed_ns) / 1e9 < 0.15
    assert record["end_reason"] == "connection_closed"
    wait_until(lambda: fake_speed(one) < 0.2, 3.0, "the arm at rest")
    assert one.runtime.registry.snapshot("r0").control.stop.latched is False


def test_a_connection_that_replaces_the_owner_stops_its_motion(
    one: ServerRig, tabs: list[Tab]
) -> None:
    a = open_tab(tabs, one, "tab-a")
    enable_robot(one, "tab-a")
    motion_id = a.start_jog(1, 1)
    a.wait_motion(motion_id, "started")
    beats = a.heartbeats(motion_id)
    wait_until(lambda: fake_speed(one) > 3.0, 3.0, "the arm moving")
    started = time.perf_counter()
    replacement = open_tab(tabs, one, "tab-a")  # the same client id: the older one is closed
    assert a.wait_closed(3.0) == 4410
    beats.set()
    assert wait_ended(one, motion_id, 3.0) == "connection_closed"
    assert time.perf_counter() - started < 1.0
    wait_until(lambda: fake_speed(one) < 0.2, 3.0, "the arm at rest")
    # the new connection did not inherit the motion: it gets no motion_state for it
    assert replacement.motion_states(motion_id) == []


def test_a_silent_owner_loses_the_motion_by_the_watchdog_and_the_socket_after_five_seconds(
    one: ServerRig, tabs: list[Tab]
) -> None:
    a = open_tab(tabs, one, "tab-a")
    enable_robot(one, "tab-a")
    motion_id = a.start_jog(1, 1)  # no heartbeat, no message of any kind afterwards
    a.wait_motion(motion_id, "started")
    assert wait_ended(one, motion_id, 2.0) == "heartbeat_lost"
    assert a.wait_motion(motion_id, "ended")["end_reason"] == "heartbeat_lost"
    wait_until(lambda: fake_speed(one) < 0.2, 3.0, "the arm at rest")
    # five seconds of silence: the server closes the connection
    assert a.wait_closed(8.0) == 4408
    assert fake_speed(one) < 0.2


def test_releasing_the_lock_mid_jog_ends_the_motion_lock_lost(
    one: ServerRig, tabs: list[Tab]
) -> None:
    a = open_tab(tabs, one, "tab-a")
    enable_robot(one, "tab-a")
    motion_id = a.start_jog(1, 1)
    a.wait_motion(motion_id, "started")
    beats = a.heartbeats(motion_id)
    wait_until(lambda: fake_speed(one) > 3.0, 3.0, "the arm moving")
    a.lock_message("lock_release")
    reason = wait_ended(one, motion_id, 2.0)
    beats.set()
    assert reason == "lock_lost"
    assert a.wait_motion(motion_id, "ended")["end_reason"] == "lock_lost"
    wait_until(lambda: fake_speed(one) < 0.2, 3.0, "the arm at rest")
    # the lock is free now: a start is refused, then the same tab takes it again and may jog
    again = a.start_jog(1, 1)
    assert a.wait_motion(again, "refused")["code"] == "not_lock_holder"
    a.lock_message("lock_request")
    wait_until(a.holds, 3.0, "the lock back")
    ok = a.start_jog(1, -1)
    a.wait_motion(ok, "started")
    a.stop_motion(ok)
    a.wait_motion(ok, "ended")
    a.check_one_answer_and_one_end()


def test_a_take_over_halts_the_owners_motion(one: ServerRig, tabs: list[Tab]) -> None:
    a = open_tab(tabs, one, "tab-a")
    b = open_tab(tabs, one, "tab-b")
    enable_robot(one, "tab-a")
    motion_id = a.start_jog(1, 1)
    a.wait_motion(motion_id, "started")
    beats = a.heartbeats(motion_id)
    wait_until(lambda: fake_speed(one) > 3.0, 3.0, "the arm moving")
    b.lock_message("take_over")
    wait_until(b.holds, 6.0, "tab-b to hold the lock")
    beats.set()
    reason = wait_ended(one, motion_id, 3.0)
    assert reason in ("halted", "lock_lost")  # session.md 5: halt first; ws: lock lost
    ended = a.wait_motion(motion_id, "ended")
    assert ended["end_reason"] == reason
    wait_until(lambda: fake_speed(one) < 0.2, 3.0, "the arm at rest")
    assert b.motion_states() == []
    # B, the new holder, can now start a motion of its own
    mine = b.start_jog(2, 1)
    b.wait_motion(mine, "started")
    b.stop_motion(mine)
    b.wait_motion(mine, "ended")
    a.check_one_answer_and_one_end()
    b.check_one_answer_and_one_end()


# -- the shutdown halt ---------------------------------------------------------------------------


def test_the_shutdown_halts_a_running_motion_on_every_robot(
    server_factory: ServerFactory, tabs: list[Tab]
) -> None:
    rig = server_factory(robots=2, fake_config=server_fake(), robot_extra=server_extra())
    a = open_tab(tabs, rig, "tab-a")
    for robot_id in rig.robot_ids:
        enable_robot(rig, "tab-a", robot_id)
    ids = {robot_id: a.start_jog(1, 1, robot_id=robot_id) for robot_id in rig.robot_ids}
    beat = [a.heartbeats(mid, rid) for rid, mid in ids.items()]
    for mid in ids.values():
        a.wait_motion(mid, "started")
    for index in range(2):
        wait_until(lambda i=index: fake_speed(rig, 1, i) > 3.0, 3.0, "both arms moving")
    rig.runtime.request_shutdown("test")
    rig.runtime.wait_shutdown(8.0)
    for event in beat:
        event.set()
    for mid in ids.values():
        # BOARD.md ruling 81: the shutdown asks the web server to stop (step 1) and halts every
        # robot (step 2); the owner's socket closing can reach the core first. Both are a
        # planned stop without a latch.
        assert ended_reason(rig, mid) in ("halted", "connection_closed")
    for index in range(2):
        wait_until(lambda i=index: fake_speed(rig, 1, i) < 0.2, 3.0, "the arm at rest")
