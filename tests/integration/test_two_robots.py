"""T7.7 part A (`docs/tasks/M7-hardening.md` 9.2, `docs/architecture/testing.md` 7.2): every phase's
capability works on two robots at once.

A real server on two fake robots, `cr3` and `cr3b`, with the values of 9.1
(`tests/tworobotutil.py`),
through the REST routes and the control and telemetry sockets; what is judged is each fake robot's
own record of what it received. Written from the specification, not from the product.

Row 3's speeds: the cap is one number for the server (`core.md` 2.1), so the two arms get 18 and
9 deg/s through the operator's speed fraction (1.0 and 0.5); see `tests/tworobotutil.py`.

Rows 9 and 10 are safety-relevant. Proven by breaking the product: see each test's docstring.

Cost (measured on the development machine, `-n 0`): see the report of T7.7a.
"""

from __future__ import annotations

import csv
import threading
import time
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest

from backend.sim.records import ReceivedCommand
from tests.motionutil import START
from tests.pointutil import (
    KINEMATICS,
    A,
    B,
    L,
    create_point,
    list_points,
    place,
    ready_plan,
    request_goto,
    run_goto,
    wait_token,
)
from tests.serverutil import ServerRig, request, stop_server
from tests.support import wait_until
from tests.tworobotutil import (
    CLIENT_1,
    CLIENT_2,
    CLIENT_3,
    CR3,
    CR3B,
    JOINT_CAPS_DEG_S,
    PAYLOADS,
    ROBOTS,
    SPEED_FRACTIONS,
    HeldTab,
    build_two_robots,
    enable_text,
    events_of,
    fake_of,
    gaps_ms,
    hold_both,
    hold_split,
    motion_end_reason,
    names,
    operator_stop,
    peak_speed_deg_s,
    record,
    servoj_targets,
    servoj_times_ns,
    set_speed,
    state_of,
    texts,
)
from tests.wsmotion import Tab, enable_robot, plan_through_the_route, post

# A pose well away from START in joint 1, for the arm that must be told apart from the other.
C = (START[0] - 46.0, START[1] + 8.0, START[2], START[3], START[4] + 6.0, START[5] - 30.0)


@pytest.fixture
def two(tmp_path: Path, _bounded_gc_pauses: None) -> Iterator[ServerRig]:
    rig = build_two_robots(tmp_path)
    yield rig
    stop_server(rig)


@pytest.fixture
def tabs(two: ServerRig) -> Iterator[list[Tab]]:  # noqa: ARG001 - orders the teardown
    """Every tab of a test, closed before the server stops."""
    opened: list[Tab] = []
    yield opened
    for tab in opened:
        tab.close()


def split(rig: ServerRig, tabs: list[Tab]) -> tuple[HeldTab, HeldTab]:
    one, two_ = hold_split(rig)
    tabs.extend([one, two_])
    return one, two_


def both(rig: ServerRig, tabs: list[Tab]) -> HeldTab:
    tab = hold_both(rig)
    tabs.append(tab)
    return tab


def owner_of(robot_id: str) -> str:
    return CLIENT_1 if robot_id == CR3 else CLIENT_2


def enable_both_at_once(rig: ServerRig) -> tuple[dict[str, dict[str, Any]], dict[str, int]]:
    """Both confirmations first, then both Enable requests released together; the 202 bodies and
    the times (perf_counter_ns) at which each request was sent."""
    tokens: dict[str, str] = {}
    for robot_id in ROBOTS:
        wait_until(lambda rid=robot_id: state_of(rig, rid)["control"]["at_rest"], 6.0, "at rest")
        response = post(
            rig,
            f"/robots/{robot_id}/confirmations",
            owner_of(robot_id),
            json={"action": "enable"},
        )
        assert response.status_code == 201, response.text
        tokens[robot_id] = response.json()["token"]
    barrier = threading.Barrier(2)
    bodies: dict[str, dict[str, Any]] = {}
    sent_ns: dict[str, int] = {}
    statuses: dict[str, int] = {}

    def go(robot_id: str) -> None:
        barrier.wait(5.0)
        sent_ns[robot_id] = time.perf_counter_ns()
        response = post(
            rig,
            f"/robots/{robot_id}/enable",
            owner_of(robot_id),
            json={"confirm_token": tokens[robot_id]},
        )
        statuses[robot_id] = response.status_code
        bodies[robot_id] = response.json()

    threads = [threading.Thread(target=go, args=(rid,), name=f"enable-{rid}") for rid in ROBOTS]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(10.0)
    assert statuses == {CR3: 202, CR3B: 202}, (statuses, bodies)
    for robot_id in ROBOTS:
        wait_until(
            lambda rid=robot_id: state_of(rig, rid)["state"] == "enabled_idle",
            8.0,
            f"{robot_id} enabled_idle",
        )
        wait_until(
            lambda rid=robot_id: rig.runtime.registry.snapshot(rid).motion_link.state.value == "up",
            6.0,
            f"{robot_id} motion link up",
        )
    return bodies, sent_ns


def enable_each(rig: ServerRig) -> None:
    for robot_id in ROBOTS:
        enable_robot(rig, owner_of(robot_id), robot_id)


def rest_of(rig: ServerRig, robot_id: str) -> None:
    wait_until(
        lambda: rig.runtime.registry.snapshot(robot_id).control.at_rest, 6.0, f"{robot_id} at rest"
    )


def hold_to_deadline(duration_s: float) -> None:
    deadline = time.perf_counter() + duration_s
    while time.perf_counter() < deadline:
        time.sleep(0.02)


def start_jogs(
    rig: ServerRig,  # noqa: ARG001
    tab_of: dict[str, Tab],
    direction: int = -1,
) -> dict[str, tuple[str, threading.Event]]:
    """A joint-1 jog on each robot named in `tab_of`, heartbeats running; motion id and the
    event that ends the heartbeats."""
    started: dict[str, tuple[str, threading.Event]] = {}
    for robot_id, tab in tab_of.items():
        motion_id = tab.start_jog(1, direction, robot_id=robot_id)
        tab.wait_motion(motion_id, "started")
        started[robot_id] = (motion_id, tab.heartbeats(motion_id, robot_id))
    return started


def end_jogs(
    tab_of: dict[str, Tab], jogs: dict[str, tuple[str, threading.Event]]
) -> dict[str, str]:
    """Release every jog; the end reason of each as the owner's tab was told."""
    reasons: dict[str, str] = {}
    for robot_id, (motion_id, beats) in jogs.items():
        tab_of[robot_id].stop_motion(motion_id, robot_id)
        reasons[robot_id] = tab_of[robot_id].wait_motion(motion_id, "ended")["end_reason"]
        beats.set()
    return reasons


# -- row 1: Phase 1, both stream, a recording on each at the same time --


@pytest.mark.serial  # a: 123 to 127 recorded rows a second on each
def test_row_1_both_stream_and_a_recording_on_each_holds_125_rows_a_second_and_only_its_own_angles(
    two: ServerRig,
) -> None:
    """Row 1. Arms placed far apart (`A` and `C`) so that a row of one in the file of the other
    would show in the angles."""
    place(two, A, CR3)
    place(two, C, CR3B)
    started_ns: dict[str, int] = {}
    for robot_id in ROBOTS:
        response = post(two, f"/robots/{robot_id}/recordings", None, json={"label": "two"})
        assert response.status_code == 201, response.text
        started_ns[robot_id] = time.perf_counter_ns()
    hold_to_deadline(20.0)
    infos: dict[str, dict[str, Any]] = {}
    stopped_ns: dict[str, int] = {}
    for robot_id in ROBOTS:
        response = post(two, f"/robots/{robot_id}/recordings/stop", None)
        stopped_ns[robot_id] = time.perf_counter_ns()
        assert response.status_code == 200, response.text
        infos[robot_id] = response.json()
    for robot_id, arm in ((CR3, A), (CR3B, C)):
        info = infos[robot_id]
        seconds = (stopped_ns[robot_id] - started_ns[robot_id]) / 1e9
        rate = info["rows"] / seconds
        assert 123.0 <= rate <= 127.0, (robot_id, info["rows"], seconds, rate)
        assert info["dropped_rows"] == 0, info
        assert info["robot_id"] == robot_id, info
        assert info["status"] == "complete", info
        assert f"-{robot_id}-" in info["name"], info["name"]
        with Path(info["path"]).open(encoding="utf-8", newline="") as handle:
            rows = list(csv.DictReader(handle))
        assert len(rows) == info["rows"]
        for row in rows:
            for joint in range(6):
                assert abs(float(row[f"q_actual_deg_j{joint + 1}"]) - arm[joint]) < 0.5, (
                    robot_id,
                    row["packet_seq"],
                )


# -- row 2: Phase 2, Enable on both at the same moment --


def test_row_2_enable_on_both_at_once_carries_each_robots_payload_and_names_its_own_robot(
    two: ServerRig, tabs: list[Tab]
) -> None:
    split(two, tabs)
    bodies, sent_ns = enable_both_at_once(two)
    assert abs(sent_ns[CR3] - sent_ns[CR3B]) < 50_000_000, sent_ns  # the same moment
    for robot_id in ROBOTS:
        assert state_of(two, robot_id)["state"] == "enabled_idle"
        enables = texts(two, robot_id, "enablerobot")
        assert enables == [enable_text(robot_id)], (robot_id, enables)
        assert fake_of(two, robot_id).snapshot().payload == PAYLOADS[robot_id]
        ours = [
            e
            for e in events_of(two, "operation", robot_id)
            if e.data["op"] == "enable" and e.data["what"] == "succeeded"
        ]
        assert [e.data["operation_id"] for e in ours] == [bodies[robot_id]["operation_id"]]
    assert bodies[CR3]["operation_id"] != bodies[CR3B]["operation_id"]
    for event in events_of(two, "operation"):
        assert event.robot_id in ROBOTS
        if event.data["op"] == "enable":
            assert event.data["operation_id"] in {bodies[event.robot_id]["operation_id"]}, (
                event.robot_id,
                event.data,
            )


# -- row 3: Phase 3, a jog on both for 10 s --


@pytest.mark.serial  # a: no ServoJ gap above 45 ms on either arm
def test_row_3_a_jog_on_both_for_10_s_keeps_the_servoj_cadence_and_each_arms_own_cap(
    two: ServerRig, tabs: list[Tab]
) -> None:
    """Row 3: joint 1 of each arm in the negative direction (106 degrees of room to the soft
    limit at 150), `cr3` at speed fraction 1.0 (18 deg/s) and `cr3b` at 0.5 (9 deg/s)."""
    one, two_ = split(two, tabs)
    enable_each(two)
    tab_of: dict[str, Tab] = {CR3: one, CR3B: two_}
    for robot_id in ROBOTS:
        set_speed(two, owner_of(robot_id), robot_id, SPEED_FRACTIONS[robot_id])
    start_ns = time.perf_counter_ns()
    jogs = start_jogs(two, tab_of)
    hold_to_deadline(10.0)
    reasons = end_jogs(tab_of, jogs)
    assert reasons == {CR3: "released", CR3B: "released"}
    time.sleep(0.3)
    peaks: dict[str, float] = {}
    for robot_id in ROBOTS:
        times = servoj_times_ns(two, robot_id, start_ns)
        gaps = gaps_ms(times)
        assert len(gaps) > 250, (robot_id, len(gaps))
        own = [
            dict(r)
            for r in two.runtime.registry.unit(robot_id).diagnostics_view().motion_records
            if r.get("motion_id") == jogs[robot_id][0]
        ]
        # The product's own count of its ticks: the figure `core.md` 13.3 limits to 0.001.
        assert own[0]["late_ticks"] / len(gaps) <= 0.001, own[0]["late_ticks"]
        assert own[0]["skipped_ticks"] == 0
        assert own[0]["longest_send_interval_s"] <= 0.045
        # The same share as the fake robot saw it arrive: one arrival in 350 at 35.4 to 36.5 ms
        # was measured with ONE robot jogging as well, while the product's own record shows no
        # late tick (arrival-side jitter of the in-process fake), so the arrival share is held
        # to 0.01 and the 0.001 of the specification to the product's count above (T7.7a report).
        over_35 = sum(1 for g in gaps if g > 35.0)
        assert over_35 / len(gaps) <= 0.01, (robot_id, over_35, len(gaps), max(gaps))
        assert max(gaps) <= 45.0, (robot_id, max(gaps))
        peaks[robot_id] = peak_speed_deg_s(times, servoj_targets(two, robot_id, start_ns))
        cap = JOINT_CAPS_DEG_S[robot_id]
        assert 0.8 * cap <= peaks[robot_id] <= 1.05 * cap, (robot_id, peaks[robot_id], cap)
        snapshot = two.runtime.registry.snapshot(robot_id)
        assert snapshot.control.stop.latched is False
        assert state_of(two, robot_id)["state"] == "enabled_idle"
        assert fake_of(two, robot_id).snapshot().servoj_ignored_total == 0
    assert peaks[CR3B] < 0.7 * peaks[CR3], peaks  # told apart: each moved at its own speed


# -- row 4: Phase 3, a Cartesian step on each --


def test_row_4_a_cartesian_step_on_each_is_planned_on_its_own_arm_and_its_plan_id_is_its_robots(
    two: ServerRig, tabs: list[Tab]
) -> None:
    """Row 4. The arms stand 46 degrees apart in joint 1: a kinematics query of the plan that
    carried the other arm's angles would show in the record."""
    one, two_ = split(two, tabs)
    place(two, A, CR3)
    place(two, C, CR3B)
    enable_each(two)
    for robot_id in ROBOTS:
        fake_of(two, robot_id).clear_received()
    plans = {
        robot_id: plan_through_the_route(two, owner_of(robot_id), robot_id=robot_id)
        for robot_id in ROBOTS
    }
    for robot_id, arm in ((CR3, A), (CR3B, C)):
        plan = plans[robot_id]
        assert plan["status"] == "ready", plan
        assert plan["robot_id"] == robot_id, plan
        queries = texts_of_kinematics(two, robot_id)
        assert queries, f"{robot_id} planned without asking its own controller"
        for query in queries:
            first_six = [float(v) for v in query[query.index("(") + 1 : -1].split(",")[:6]]
            if query.lower().startswith("positivesolution"):
                assert max(abs(a - b) for a, b in zip(first_six, arm, strict=True)) < 25.0, (
                    robot_id,
                    query,
                )
    # a plan id of one robot is not found, and refused, on the other
    for owner, plan_robot, other_robot in ((CLIENT_1, CR3, CR3B), (CLIENT_2, CR3B, CR3)):
        found = request(
            two,
            "GET",
            f"/robots/{other_robot}/plans/{plans[plan_robot]['plan_id']}",
            client_id=owner,
        )
        assert found.status_code == 404, found.text
    servoj_before = {r: fake_of(two, r).snapshot().servoj_total for r in ROBOTS}
    motion_id = two_.start_plan(plans[CR3]["plan_id"], robot_id=CR3B)
    answer = two_.wait_for(
        lambda m: m["type"] == "motion_state" and m["motion_id"] == motion_id, 4.0, "an answer"
    )
    assert answer["status"] == "refused", answer
    time.sleep(0.3)
    assert {r: fake_of(two, r).snapshot().servoj_total for r in ROBOTS} == servoj_before
    # its own robot runs it
    ready_plan_id = plans[CR3]["plan_id"]
    wait_token(two, ready_plan_id)
    run_id, state = run_goto(one, ready_plan_id, CR3)
    assert state["status"] == "started", state
    beats = one.heartbeats(run_id, CR3)
    one.wait_motion(run_id, "ended", 12.0)
    beats.set()
    assert fake_of(two, CR3).snapshot().servoj_total > servoj_before[CR3]
    assert fake_of(two, CR3B).snapshot().servoj_total == servoj_before[CR3B]


def texts_of_kinematics(rig: ServerRig, robot_id: str) -> list[str]:
    return [r.text for r in record(rig, robot_id) if r.name in KINEMATICS]


# -- row 5: Phase 4, a joint go-to on cr3 while a linear go-to runs on cr3b --


def test_row_5_a_joint_go_to_on_cr3_and_a_linear_go_to_on_cr3b_both_arrive_with_their_own_points(
    two: ServerRig, tabs: list[Tab]
) -> None:
    one, two_ = split(two, tabs)
    point_of = {
        CR3: create_point(two, CLIENT_1, "target", B, CR3),
        CR3B: create_point(two, CLIENT_2, "target", L, CR3B),  # the same name: allowed
    }
    assert point_of[CR3]["point_id"] != point_of[CR3B]["point_id"]
    for robot_id in ROBOTS:
        listed = list_points(two, owner_of(robot_id), robot_id)
        assert [p["point_id"] for p in listed] == [point_of[robot_id]["point_id"]], robot_id
        assert [p["robot_id"] for p in listed] == [robot_id]
        other = CR3B if robot_id == CR3 else CR3
        refused = request_goto(two, owner_of(other), point_of[robot_id]["point_id"], robot_id=other)
        assert refused.status_code == 404, refused.text  # one robot's point on the other
    place(two, A, CR3)
    place(two, A, CR3B)
    enable_each(two)
    plans = {
        CR3: ready_plan(two, one, point_of[CR3]["point_id"], "joint", CR3),
        CR3B: ready_plan(two, two_, point_of[CR3B]["point_id"], "linear", CR3B),
    }
    assert plans[CR3]["kind"] != plans[CR3B]["kind"], plans
    runs = {
        CR3: run_goto(one, plans[CR3]["plan_id"], CR3),
        CR3B: run_goto(two_, plans[CR3B]["plan_id"], CR3B),
    }
    assert {r: s["status"] for r, (_m, s) in runs.items()} == {CR3: "started", CR3B: "started"}
    beats = [
        one.heartbeats(runs[CR3][0], CR3),
        two_.heartbeats(runs[CR3B][0], CR3B),
    ]
    ended = {
        CR3: one.wait_motion(runs[CR3][0], "ended", 30.0),
        CR3B: two_.wait_motion(runs[CR3B][0], "ended", 30.0),
    }
    for stop_beats in beats:
        stop_beats.set()
    for robot_id in ROBOTS:
        assert ended[robot_id]["end_reason"] == "arrived", ended[robot_id]
        arm = fake_of(two, robot_id).snapshot().joints_deg
        goal = point_of[robot_id]["joints_deg"]
        assert max(abs(a - g) for a, g in zip(arm, goal, strict=True)) < 0.5, (robot_id, arm)
        assert fake_of(two, robot_id).snapshot().servoj_total > 0
    for robot_id in ROBOTS:  # the lists are as they were
        assert len(list_points(two, owner_of(robot_id), robot_id)) == 1


# -- row 6: Phase 4, drag mode on cr3 while cr3b jogs --


@pytest.mark.serial  # a: no ServoJ gap above 45 ms while the other drags
def test_row_6_drag_mode_on_cr3_gets_no_servoj_while_cr3b_jogs_undisturbed(
    two: ServerRig, tabs: list[Tab]
) -> None:
    one, two_ = split(two, tabs)
    enable_each(two)
    rest_of(two, CR3)
    token = post(two, f"/robots/{CR3}/confirmations", CLIENT_1, json={"action": "drag_start"})
    assert token.status_code == 201, token.text
    started = post(
        two, f"/robots/{CR3}/drag/start", CLIENT_1, json={"confirm_token": token.json()["token"]}
    )
    assert started.status_code == 202, started.text
    wait_until(lambda: state_of(two, CR3)["state"] == "drag", 6.0, "cr3 in drag mode")
    wait_until(lambda: state_of(two, CR3)["control"]["operation"] is None, 6.0, "no operation")
    assert fake_of(two, CR3).snapshot().dragging is True
    start_ns = time.perf_counter_ns()
    jogs = start_jogs(two, {CR3B: two_})
    hold_to_deadline(4.0)
    assert end_jogs({CR3B: two_}, jogs) == {CR3B: "released"}
    time.sleep(0.2)
    assert fake_of(two, CR3).snapshot().servoj_total == 0
    assert servoj_times_ns(two, CR3, 0) == []
    assert state_of(two, CR3)["state"] == "drag"
    assert fake_of(two, CR3).snapshot().dragging is True
    times = servoj_times_ns(two, CR3B, start_ns)
    assert len(times) > 80
    assert max(gaps_ms(times)) <= 45.0, max(gaps_ms(times))
    assert state_of(two, CR3B)["state"] == "enabled_idle"
    assert two.runtime.registry.snapshot(CR3B).control.stop.latched is False
    stopped = post(two, f"/robots/{CR3}/drag/stop", CLIENT_1)
    assert stopped.status_code == 202, stopped.text
    wait_until(lambda: state_of(two, CR3)["state"] == "enabled_idle", 6.0, "drag mode ended")
    assert names(two, CR3B, start_ns).count("stopdrag") == 0
    assert one.holds(CR3)


# -- row 7: Phase 4, Connect gripper, Home, a move and a grasp on both --


def modbus_of(rig: ServerRig, robot_id: str) -> list[ReceivedCommand]:
    return [
        r
        for r in record(rig, robot_id)
        if r.name in {"modbuscreate", "modbusclose", "getholdregs", "setholdregs"}
    ]


def index_of(text: str) -> int | None:
    """The master index a `SetHoldRegs(`, `GetHoldRegs(` or `ModbusClose(` command carries."""
    name = text.lower()
    if not name.startswith(("setholdregs(", "getholdregs(", "modbusclose(")):
        return None
    return int(text[text.index("(") + 1 :].split(",", maxsplit=1)[0].rstrip(")"))


def gripper_state_of(rig: ServerRig, robot_id: str) -> dict[str, Any]:
    state: dict[str, Any] = state_of(rig, robot_id)["end_effector"]
    return state


def test_row_7_gripper_commands_on_both_reach_only_their_own_robot_and_their_own_master(
    two: ServerRig, tabs: list[Tab]
) -> None:
    """Row 7. `cr3b`'s controller already holds two masters (leaked by a crashed client), so its
    gripper's master index is 2 and `cr3`'s is 0: an index of one used on the other would show."""
    split(two, tabs)
    fake_of(two, CR3B).leak_modbus_masters(2)
    for robot_id in ROBOTS:
        response = post(two, f"/robots/{robot_id}/end-effector/connect", owner_of(robot_id))
        assert response.status_code == 202, response.text
    for robot_id in ROBOTS:
        wait_until(
            lambda rid=robot_id: (
                gripper_state_of(two, rid)["comms"] == "ok"
                and not gripper_state_of(two, rid)["connecting"]
            ),
            8.0,
            f"{robot_id} gripper connected",
        )
    for robot_id in ROBOTS:
        confirmation = post(
            two,
            f"/robots/{robot_id}/confirmations",
            owner_of(robot_id),
            json={"action": "gripper_home"},
        )
        assert confirmation.status_code == 201, confirmation.text
        home = post(
            two,
            f"/robots/{robot_id}/end-effector/home",
            owner_of(robot_id),
            json={"confirm_token": confirmation.json()["token"]},
        )
        assert home.status_code == 202, home.text
    for robot_id in ROBOTS:
        wait_until(
            lambda rid=robot_id: (
                gripper_state_of(two, rid)["homed"] is True
                and not gripper_state_of(two, rid)["homing"]
            ),
            10.0,
            f"{robot_id} homed",
        )
    enable_each(two)
    force_of = {CR3: 40, CR3B: 70}
    move_of = {CR3: 800, CR3B: 900}
    width_of = {CR3: 400, CR3B: 700}
    for robot_id in ROBOTS:
        response = request(
            two,
            "PUT",
            f"/robots/{robot_id}/end-effector/force",
            client_id=owner_of(robot_id),
            json={"force_percent": force_of[robot_id]},
        )
        assert response.status_code in (200, 202), response.text
        response = post(
            two,
            f"/robots/{robot_id}/end-effector/move",
            owner_of(robot_id),
            json={"opening_permille": move_of[robot_id]},
        )
        assert response.status_code == 202, response.text
        wait_until(
            lambda rid=robot_id: (
                abs(fake_of(two, rid).snapshot().gripper_opening_permille - move_of[rid]) <= 15
            ),
            8.0,
            f"{robot_id} gripper moved",
        )
    for robot_id in ROBOTS:  # the grasp: close on the object
        fake_of(two, robot_id).set_gripper_object(width_of[robot_id])
        response = post(
            two,
            f"/robots/{robot_id}/end-effector/move",
            owner_of(robot_id),
            json={"opening_permille": 0},
        )
        assert response.status_code == 202, response.text
    for robot_id in ROBOTS:
        wait_until(
            lambda rid=robot_id: fake_of(two, rid).snapshot().gripper_state == 2,
            8.0,
            f"{robot_id} caught its object",
        )
        wait_until(
            lambda rid=robot_id: gripper_state_of(two, rid)["grasp"] == "holding",
            6.0,
            f"{robot_id} reports holding",
        )
        assert (
            abs(fake_of(two, robot_id).snapshot().gripper_opening_permille - width_of[robot_id])
            <= 25
        )
    expected_index = {CR3: 0, CR3B: 2}
    for robot_id in ROBOTS:
        commands = modbus_of(two, robot_id)
        assert [c.name for c in commands].count("modbuscreate") == 1, (robot_id, commands)
        indexes = {index_of(c.text) for c in commands} - {None}
        assert indexes == {expected_index[robot_id]}, (robot_id, indexes)
        values = " ".join(c.text for c in commands if c.name == "setholdregs")
        other = CR3B if robot_id == CR3 else CR3
        assert f"{{{move_of[robot_id]}}}" in values
        assert f"{{{force_of[robot_id]}}}" in values
        assert f"{{{move_of[other]}}}" not in values, (robot_id, values)
        assert f"{{{force_of[other]}}}" not in values, (robot_id, values)
        assert fake_of(two, robot_id).snapshot().gripper_forbidden_writes == 0


# -- row 8: one client holds both locks and jogs cr3; its control socket closes --


@pytest.mark.serial  # a: the stop begins within 0.15 s of the close
def test_row_8_a_closed_control_socket_ends_the_jog_and_keeps_both_locks_for_5_s_then_frees_them(
    two: ServerRig, tabs: list[Tab]
) -> None:
    holder = both(two, tabs)
    enable_robot(two, CLIENT_1, CR3)
    other = HeldTab(two, CLIENT_2)
    tabs.append(other)
    assert not other.holds(CR3)
    assert not other.holds(CR3B)
    motion_id = holder.start_jog(1, -1, robot_id=CR3)
    holder.wait_motion(motion_id, "started")
    holder.heartbeats(motion_id, CR3)
    wait_until(
        lambda: max(abs(v) for v in fake_of(two, CR3).snapshot().joint_speeds_deg_s) > 3.0,
        4.0,
        "cr3 moving",
    )
    closed_ns = time.perf_counter_ns()
    holder.close()
    wait_until(lambda: motion_end_reason(two, CR3, motion_id) is not None, 3.0, "the jog to end")
    assert motion_end_reason(two, CR3, motion_id) == "connection_closed"
    rows = two.runtime.registry.unit(CR3).diagnostics_view().motion_records
    stop_begin_ns = next(r for r in rows if r.get("motion_id") == motion_id)["stop_begin_ns"]
    assert (stop_begin_ns - closed_ns) / 1e9 < 0.15  # at once, not by the watchdog
    hold_to_deadline(1.5)  # inside the 5.0 s: both locks are kept for the same client
    for robot_id in ROBOTS:
        other.lock_message("lock_request", robot_id)
    for robot_id in ROBOTS:
        refused = other.wait_for(
            lambda m, rid=robot_id: (
                m["type"] == "control_state"
                and m["robot_id"] == rid
                and m.get("code") == "lock_held"
            ),
            3.0,
            f"lock_held for {robot_id}",
        )
        assert refused["you_hold"] is False
    freed: dict[str, float] = {}
    for robot_id in ROBOTS:
        wait_until(
            lambda rid=robot_id: any(
                e.data["how"] == "expired" for e in events_of(two, "control_lock", rid)
            ),
            7.0,
            f"{robot_id}'s lock freed",
        )
        event = next(
            e for e in events_of(two, "control_lock", robot_id) if e.data["how"] == "expired"
        )
        freed[robot_id] = (event.t_ns - closed_ns) / 1e9
        assert event.data["holder_client_id"] is None
    for robot_id, seconds in freed.items():
        assert 4.9 <= seconds <= 5.4, (robot_id, seconds)
    for robot_id in ROBOTS:
        other.lock_message("lock_request", robot_id)
    wait_until(lambda: other.holds(CR3) and other.holds(CR3B), 4.0, "the freed locks granted")


# -- row 9: the operator's Stop while both move --


def test_row_9_the_operators_stop_latches_both_and_clear_stop_is_per_robot(
    two: ServerRig, tabs: list[Tab]
) -> None:
    """Row 9 (`PLAN.md` decision 35: Stop stops every robot; Clear Stop is per robot).

    Proven by breaking the product: `POST /stop` made to latch only the first robot (the loop of
    the route over `registry.units` cut to its first unit) failed this test at the second robot's
    latch (T7.7a)."""
    one, two_ = split(two, tabs)
    enable_each(two)
    tab_of: dict[str, Tab] = {CR3: one, CR3B: two_}
    jogs = start_jogs(two, tab_of)
    wait_until(
        lambda: all(
            max(abs(v) for v in fake_of(two, r).snapshot().joint_speeds_deg_s) > 1.0 for r in ROBOTS
        ),
        4.0,
        "both arms moving",
    )
    response = operator_stop(two, CLIENT_3)
    assert response.status_code == 200, response.text
    for robot_id in ROBOTS:
        wait_until(
            lambda rid=robot_id: two.runtime.registry.snapshot(rid).control.stop.latched,
            1.0,
            f"{robot_id} latched",
        )
    for robot_id, (motion_id, beats) in jogs.items():
        beats.set()
        wait_until(
            lambda rid=robot_id, mid=motion_id: motion_end_reason(two, rid, mid) is not None,
            3.0,
            f"{robot_id}'s jog to end",
        )
        assert motion_end_reason(two, robot_id, motion_id) == "stop"
    for robot_id in ROBOTS:
        wait_until(
            lambda rid=robot_id: state_of(two, rid)["state"] == "stop_latched", 4.0, "stop_latched"
        )
        wait_until(
            lambda rid=robot_id: state_of(two, rid)["control"]["stop"]["phase"] == "at_rest",
            5.0,
            f"{robot_id} at rest",
        )
    cleared = post(two, f"/robots/{CR3}/clear-stop", CLIENT_1)
    assert cleared.status_code == 202, cleared.text
    wait_until(lambda: state_of(two, CR3)["state"] == "enabled_idle", 5.0, "cr3 cleared")
    assert two.runtime.registry.snapshot(CR3).control.stop.latched is False
    hold_to_deadline(0.6)
    assert two.runtime.registry.snapshot(CR3B).control.stop.latched is True
    assert state_of(two, CR3B)["state"] == "stop_latched"
    other_clear = post(two, f"/robots/{CR3B}/clear-stop", CLIENT_1)
    assert other_clear.status_code == 403, other_clear.text  # client 1 does not hold cr3b
    cleared_b = post(two, f"/robots/{CR3B}/clear-stop", CLIENT_2)
    assert cleared_b.status_code == 202, cleared_b.text
    wait_until(lambda: state_of(two, CR3B)["state"] == "enabled_idle", 5.0, "cr3b cleared")


# -- row 10: shutdown while cr3 is in drag mode and cr3b holds an object --


@pytest.mark.serial  # a: the shutdown ends within 4.3 s
def test_row_10_shutdown_with_cr3_in_drag_mode_and_cr3b_holding_an_object(
    two: ServerRig, tabs: list[Tab]
) -> None:
    """Row 10 (`session.md` 10.1): both disabled inside 4.0 s; `StopDrag()` only to `cr3`; one
    `ModbusClose` each; no register write after the request.

    Proven by breaking the product: the shutdown's step 3 (`_leave_drag_all` submitting no
    `drag_stop`) made the `StopDrag()` arrive 0.50 s late, from the Stop of cause
    `drag_stop_failed`, and failed the step-3 budget assertion; the step 5 skipped
    (`_release_modbus_all` returning at once) left no `ModbusClose` and failed the count (T7.7a).
    """
    split(two, tabs)
    for robot_id in ROBOTS:
        response = post(two, f"/robots/{robot_id}/end-effector/connect", owner_of(robot_id))
        assert response.status_code == 202, response.text
    for robot_id in ROBOTS:
        wait_until(
            lambda rid=robot_id: (
                gripper_state_of(two, rid)["comms"] == "ok"
                and not gripper_state_of(two, rid)["connecting"]
            ),
            8.0,
            f"{robot_id} gripper connected",
        )
    # cr3b: home and grasp an object
    confirmation = post(
        two, f"/robots/{CR3B}/confirmations", CLIENT_2, json={"action": "gripper_home"}
    )
    assert confirmation.status_code == 201, confirmation.text
    home = post(
        two,
        f"/robots/{CR3B}/end-effector/home",
        CLIENT_2,
        json={"confirm_token": confirmation.json()["token"]},
    )
    assert home.status_code == 202, home.text
    wait_until(
        lambda: (
            gripper_state_of(two, CR3B)["homed"] is True
            and not gripper_state_of(two, CR3B)["homing"]
        ),
        10.0,
        "cr3b homed",
    )
    enable_each(two)
    fake_of(two, CR3B).set_gripper_object(500)
    grasp = post(two, f"/robots/{CR3B}/end-effector/move", CLIENT_2, json={"opening_permille": 0})
    assert grasp.status_code == 202, grasp.text
    wait_until(lambda: fake_of(two, CR3B).snapshot().gripper_state == 2, 8.0, "cr3b holds")
    # cr3: drag mode on
    rest_of(two, CR3)
    token = post(two, f"/robots/{CR3}/confirmations", CLIENT_1, json={"action": "drag_start"})
    assert token.status_code == 201, token.text
    started = post(
        two, f"/robots/{CR3}/drag/start", CLIENT_1, json={"confirm_token": token.json()["token"]}
    )
    assert started.status_code == 202, started.text
    wait_until(lambda: state_of(two, CR3)["state"] == "drag", 6.0, "cr3 in drag mode")
    wait_until(lambda: state_of(two, CR3)["control"]["operation"] is None, 6.0, "no operation")
    assert fake_of(two, CR3).snapshot().dragging is True
    assert fake_of(two, CR3B).snapshot().enabled is True
    writes_before = {r: fake_of(two, r).snapshot().gripper_writes_total for r in ROBOTS}
    request_ns = time.perf_counter_ns()
    two.runtime.request_shutdown("test")
    assert two.runtime.wait_shutdown(8.0), "the shutdown did not finish"
    total_s = (time.perf_counter_ns() - request_ns) / 1e9
    assert total_s <= 4.0 + 0.3, total_s
    for robot_id in ROBOTS:
        assert fake_of(two, robot_id).snapshot().enabled is False, robot_id
        assert "disablerobot" in names(two, robot_id, request_ns), robot_id
        closes = [r for r in record(two, robot_id) if r.name == "modbusclose"]
        assert len(closes) == 1, (robot_id, [c.text for c in closes])
        assert "setholdregs" not in names(two, robot_id, request_ns), robot_id
        assert fake_of(two, robot_id).snapshot().gripper_writes_total == writes_before[robot_id]
        assert fake_of(two, robot_id).snapshot().gripper_forbidden_writes == 0
    assert names(two, CR3, request_ns).count("stopdrag") == 1
    # step 3 (StopDrag) comes before step 4 (DisableRobot), each inside its own budget
    after_request = record(two, CR3, request_ns)
    stop_drag = next(r for r in after_request if r.name == "stopdrag")
    disable = next(r for r in after_request if r.name == "disablerobot")
    assert stop_drag.time_ns < disable.time_ns
    assert (stop_drag.time_ns - request_ns) / 1e9 <= 0.5  # step 3's own budget
    assert names(two, CR3B).count("stopdrag") == 0
    assert fake_of(two, CR3).snapshot().dragging is False
