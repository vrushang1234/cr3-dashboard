"""M6 section 9.1 (T6.10), criteria 1 and 2, and section 4: the saved-points routes.

`GET/POST /robots/{id}/points`, `PATCH/DELETE /robots/{id}/points/{point_id}` through
`httpx.ASGITransport`, the control and telemetry sockets real, on fake robots. The capture is taken
by the core (`save_point`) and equals the fake robot's own position and frames; the file is the
simulated robot's own (`data/sim/points.json`, never the real robots'); every name problem is
`422 invalid_request` with the field `name` and the problem; the `point` events reach a second tab
and carry no client id (ruling 5).

Cost (measured on the development machine): about 45 s of one worker for the file, a server of
two seconds per test.
"""

from __future__ import annotations

import json
import time
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest

from backend.session.phase_lock import PhaseRecord, write_phase_lock
from backend.sim.kinematics import Pose
from tests.conftest import ServerFactory
from tests.motionutil import START
from tests.pointutil import (
    CAPTURE,
    POINT_FIELDS,
    A,
    B,
    create_point,
    error_of,
    field_problems,
    list_points,
    place,
    point_events,
    points_file,
    read_points_file,
)
from tests.serverutil import ServerRig, build_server, request, stop_server
from tests.support import wait_until
from tests.wsmotion import Tab, enable_robot, post, server_extra, server_fake
from tests.wsutil import WsClient, telemetry

OWNER = "owner-7f3a9c1e"  # distinctive: a client id is a secret (ruling 5)
OTHER = "viewer-52b8d0aa"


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


@pytest.fixture
def one(server_factory: ServerFactory) -> ServerRig:
    return server_factory(robots=1, fake_config=server_fake(), robot_extra=server_extra())


def owner_and_viewer(rig: ServerRig, tabs: list[Tab]) -> tuple[Tab, Tab]:
    a, b = Tab(rig, OWNER), Tab(rig, OTHER)
    tabs.extend([a, b])
    wait_until(a.holds, 4.0, "the owner to hold the lock")
    return a, b


def patch(rig: ServerRig, client_id: str, point_id: str, body: Any, robot_id: str = "r0") -> Any:
    return request(
        rig, "PATCH", f"/robots/{robot_id}/points/{point_id}", client_id=client_id, json=body
    )


def delete(rig: ServerRig, client_id: str, point_id: str, robot_id: str = "r0") -> Any:
    return request(rig, "DELETE", f"/robots/{robot_id}/points/{point_id}", client_id=client_id)


def frames_of_view(rig: ServerRig, robot_id: str = "r0") -> tuple[Any, ...]:
    packet = rig.runtime.registry.snapshot(robot_id).feedback.packet
    return packet.user_frame, packet.tool_frame


# -- create, list, rename, re-teach, delete -------------------------------------------------------


def test_a_point_is_created_listed_renamed_reteached_and_deleted_with_revisions(
    one: ServerRig, tabs: list[Tab]
) -> None:
    """Criterion 1: every route, the capture equal to the fake robot's, revisions, the file."""
    owner_and_viewer(one, tabs)
    one.fakes[0].define_frame("user", 1, Pose(120.0, -40.0, 15.0, 0.0, 0.0, 30.0))
    one.fakes[0].define_frame("tool", 2, Pose(5.0, -3.0, 95.0, 10.0, 0.0, -20.0))
    one.fakes[0].select_frames(user_index=1, tool_index=2)
    q = (96.5, 12.25, 55.125, 20.0, -80.75, 60.5)
    place(one, q)
    wait_until(
        lambda: one.runtime.registry.snapshot("r0").feedback.packet.tool_index == 2,
        3.0,
        "the frames reported",
    )
    assert list_points(one, OWNER) == []
    response = post(one, "/robots/r0/points", OWNER, json={"name": "above the tray"})
    assert response.status_code == 201, response.text
    first = response.json()
    assert set(first) == POINT_FIELDS
    assert (first["robot_id"], first["name"], first["revision"]) == ("r0", "above the tray", 1)
    assert len(first["point_id"]) >= 32
    # the capture comes from the core: the fake robot's own joints, pose and frames
    fake = one.fakes[0].snapshot()
    assert tuple(first["joints_deg"]) == tuple(fake.joints_deg) == q
    assert tuple(first["pose"]) == tuple(fake.tool_pose)
    assert (first["user_index"], first["tool_index"]) == (1, 2)
    user_frame, tool_frame = frames_of_view(one)
    assert tuple(first["user_frame"]) == tuple(user_frame)
    assert tuple(first["tool_frame"]) == tuple(tool_frame)
    assert tuple(first["user_frame"]) != (0.0,) * 6
    assert first["created_utc"] == first["updated_utc"]
    assert first["created_utc"].endswith("Z")
    assert (first["frames_match"], first["inside_limits"]) == (True, True)
    # a second point, listed in order of creation; anyone may list
    place(one, A)
    second = create_point(one, OWNER, "  second  ")
    assert second["name"] == "second"  # stored trimmed
    listed = list_points(one, OTHER)
    assert [p["point_id"] for p in listed] == [first["point_id"], second["point_id"]]
    assert listed[0] == first
    assert len(list_points(one)) == 2  # and a client without an id
    # rename: revision + 1, the position untouched
    time.sleep(1.1)  # `updated_utc` has a resolution of one second
    renamed = patch(one, OWNER, first["point_id"], {"name": "Tray"})
    assert renamed.status_code == 200, renamed.text
    body = renamed.json()
    assert (body["name"], body["revision"]) == ("Tray", 2)
    assert {k: body[k] for k in CAPTURE} == {k: first[k] for k in CAPTURE}
    assert body["created_utc"] == first["created_utc"]
    assert body["updated_utc"] > first["updated_utc"]
    # re-teach: the position is the arm's now
    place(one, B)
    reteached = patch(one, OWNER, first["point_id"], {"reteach": True})
    assert reteached.status_code == 200, reteached.text
    body = reteached.json()
    assert (body["name"], body["revision"]) == ("Tray", 3)
    assert tuple(body["joints_deg"]) == tuple(one.fakes[0].snapshot().joints_deg)
    assert tuple(body["joints_deg"]) != q
    assert (body["user_index"], body["tool_index"]) == (1, 2)
    # rename and re-teach in one request: one revision
    both = patch(one, OWNER, first["point_id"], {"name": "Tray 2", "reteach": True})
    assert both.status_code == 200, both.text
    assert (both.json()["name"], both.json()["revision"]) == ("Tray 2", 4)
    # the file is the simulated robot's own, valid, in creation order, with revisions
    assert not (one.data_dir / "points.json").exists()
    document = read_points_file(points_file(one))
    assert document["format_version"] == 1
    assert [(p["name"], p["revision"], p["robot_id"]) for p in document["points"]] == [
        ("Tray 2", 4, "r0"),
        ("second", 1, "r0"),
    ]
    assert document["points"][0]["host"] == "127.0.0.1"
    # delete
    gone = delete(one, OWNER, first["point_id"])
    assert (gone.status_code, gone.content) == (204, b"")
    assert [p["name"] for p in list_points(one, OTHER)] == ["second"]
    again = delete(one, OWNER, first["point_id"])
    assert (again.status_code, error_of(again)["code"]) == (404, "not_found")
    assert [p["name"] for p in read_points_file(points_file(one))["points"]] == ["second"]
    # the events: one per change, written after the file, with what, id, name, revision
    events = point_events(one)
    assert [(e.data["what"], e.data["name"], e.data["revision"]) for e in events] == [
        ("saved", "above the tray", 1),
        ("saved", "second", 1),
        ("updated", "Tray", 2),
        ("updated", "Tray", 3),
        ("updated", "Tray 2", 4),
        ("deleted", "Tray 2", 4),
    ]
    assert {e.robot_id for e in events} == {"r0"}
    assert events[0].data["point_id"] == first["point_id"]


def test_the_list_is_readable_by_anyone_and_a_point_of_one_robot_is_not_found_on_another(
    server_factory: ServerFactory, tabs: list[Tab]
) -> None:
    """Two robots: points on one are not on the other; the ids are not shared."""
    rig = server_factory(robots=2, fake_config=server_fake(), robot_extra=server_extra())
    owner_and_viewer(rig, tabs)
    rig.fakes[1].clear_received()
    made = create_point(rig, OWNER, "shared name", A, "r0")
    assert list_points(rig, OTHER, "r1") == []
    assert [p["point_id"] for p in list_points(rig, OTHER, "r0")] == [made["point_id"]]
    # the same name on the other robot is not taken there
    other = create_point(rig, OWNER, "shared name", B, "r1")
    assert other["point_id"] != made["point_id"]
    assert tuple(other["joints_deg"]) == tuple(rig.fakes[1].snapshot().joints_deg)
    assert tuple(made["joints_deg"]) == tuple(A)
    # a point of r0 is not found under r1: not renamed, not deleted
    assert patch(rig, OWNER, made["point_id"], {"name": "x"}, "r1").status_code == 404
    assert delete(rig, OWNER, made["point_id"], "r1").status_code == 404
    assert [p["name"] for p in list_points(rig, OTHER, "r0")] == ["shared name"]
    assert delete(rig, OWNER, other["point_id"], "r1").status_code == 204
    assert [p["point_id"] for p in list_points(rig, OTHER, "r0")] == [made["point_id"]]
    events = point_events(rig)
    assert [(e.robot_id, e.data["what"]) for e in events] == [
        ("r0", "saved"),
        ("r1", "saved"),
        ("r1", "deleted"),
    ]
    # nothing but queries reached the fake that took part in neither plan nor move
    assert [r.name for r in rig.fakes[1].received() if r.name == "servoj"] == []


# -- names ----------------------------------------------------------------------------------------

BAD_NAMES = [
    ("", "empty"),
    ("   ", "empty"),
    ("\t \n", "empty"),
    ("n" * 41, "too_long"),
    ("  " + "n" * 41 + "  ", "too_long"),
    ("n" * 200 + "n", "too_long"),  # the model bounds the raw name (ruling 120(c))
    (" " * 150 + "n" * 51 + " " * 150, "too_long"),
    ("bad\x00name", "control_character"),
    ("bad\tname", "control_character"),
    ("bad\nname", "control_character"),
    ("bad\x7fname", "control_character"),
]
BAD_IDS = [
    "empty", "blank", "whitespace", "41", "41-padded", "201-raw", "300-raw-51-trimmed",
    "nul", "tab", "newline", "delete-char",
]  # fmt: skip


@pytest.mark.parametrize(("name", "problem"), BAD_NAMES, ids=BAD_IDS)
def test_a_bad_name_is_422_with_the_field_and_the_problem_and_changes_nothing(
    one: ServerRig, tabs: list[Tab], name: str, problem: str
) -> None:
    owner_and_viewer(one, tabs)
    made = create_point(one, OWNER, "keeper", A)
    before = points_file(one).read_bytes()
    events_before = len(point_events(one))
    one.fakes[0].clear_received()
    refused = post(one, "/robots/r0/points", OWNER, json={"name": name})
    assert refused.status_code == 422, refused.text
    assert error_of(refused)["code"] == "invalid_request"
    assert error_of(refused)["robot_id"] == "r0"
    assert field_problems(refused) == [("name", problem)]
    renamed = patch(one, OWNER, made["point_id"], {"name": name})
    assert renamed.status_code == 422, renamed.text
    assert field_problems(renamed) == [("name", problem)]
    assert [(p["name"], p["revision"]) for p in list_points(one)] == [("keeper", 1)]
    assert points_file(one).read_bytes() == before
    assert len(point_events(one)) == events_before
    assert one.fakes[0].snapshot().servoj_total == 0


def test_forty_characters_are_allowed_and_a_padded_name_is_stored_trimmed(
    one: ServerRig, tabs: list[Tab]
) -> None:
    """Ruling 120(c): the points store judges the TRIMMED name; the model only bounds the raw one
    at 200 characters."""
    owner_and_viewer(one, tabs)
    forty = "é" * 40
    padded = " " * 11 + "n" * 38 + " " * 11  # 60 raw characters, 38 trimmed
    assert len(padded) == 60
    place(one, A)
    first = post(one, "/robots/r0/points", OWNER, json={"name": forty})
    assert first.status_code == 201, first.text
    assert first.json()["name"] == forty
    second = post(one, "/robots/r0/points", OWNER, json={"name": padded})
    assert second.status_code == 201, second.text
    assert second.json()["name"] == "n" * 38
    just_inside = post(one, "/robots/r0/points", OWNER, json={"name": " " * 120 + "m" * 40 + " "})
    assert just_inside.status_code == 201, just_inside.text
    assert just_inside.json()["name"] == "m" * 40
    stored = [p["name"] for p in read_points_file(points_file(one))["points"]]
    assert stored == [forty, "n" * 38, "m" * 40]
    # a rename takes the same rules
    renamed = patch(one, OWNER, first.json()["point_id"], {"name": " " * 20 + "q" * 38 + " " * 20})
    assert renamed.status_code == 200, renamed.text
    assert renamed.json()["name"] == "q" * 38
    # 41 trimmed is refused, whatever the padding
    refused = post(one, "/robots/r0/points", OWNER, json={"name": " " + "m" * 41})
    assert (refused.status_code, field_problems(refused)) == (422, [("name", "too_long")])


def test_a_name_that_is_taken_is_refused_ignoring_case_and_blanks(
    one: ServerRig, tabs: list[Tab]
) -> None:
    owner_and_viewer(one, tabs)
    a = create_point(one, OWNER, "Home", A)
    b = create_point(one, OWNER, "Park", B)
    for name in ("Home", "home", "HOME", "  hOmE  "):
        refused = post(one, "/robots/r0/points", OWNER, json={"name": name})
        assert refused.status_code == 422, (name, refused.text)
        assert field_problems(refused) == [("name", "taken")], name
    renamed = patch(one, OWNER, b["point_id"], {"name": "hOME"})
    assert renamed.status_code == 422, renamed.text
    assert field_problems(renamed) == [("name", "taken")]
    assert sorted(p["name"] for p in list_points(one)) == ["Home", "Park"]
    assert [p["revision"] for p in list_points(one)] == [1, 1]
    # a deleted point frees its name
    assert delete(one, OWNER, a["point_id"]).status_code == 204
    again = post(one, "/robots/r0/points", OWNER, json={"name": "HOME"})
    assert again.status_code == 201, again.text


def test_the_501st_point_of_a_robot_is_too_many_and_foreign_points_stay_in_the_file(
    tmp_path: Path,
) -> None:
    """`too_many` at the 501st (path `points`); records of another robot id and of another host
    are not this robot's, are not counted, and stay in the file untouched."""

    def record(n: int, robot_id: str = "r0", host: str = "127.0.0.1") -> dict[str, Any]:
        return {
            "point_id": f"00000000-0000-4000-8000-{n:012d}",
            "robot_id": robot_id,
            "host": host,
            "name": f"p{n}",
            "revision": 1,
            "joints_deg": list(A),
            "pose": [209.0, -305.0, 376.0, -173.0, 0.8, 117.3],
            "user_index": 0,
            "tool_index": 0,
            "user_frame": [0.0] * 6,
            "tool_frame": [0.0] * 6,
            "created_utc": "2026-11-20T17:05:00Z",
            "updated_utc": "2026-11-20T17:05:00Z",
        }

    mine = [record(n) for n in range(500)]
    foreign = [record(900, "r9"), record(901, "r0", "192.168.5.11")]
    sim_file = tmp_path / "data" / "sim" / "points.json"
    sim_file.parent.mkdir(parents=True)
    sim_file.write_text(
        json.dumps({"format_version": 1, "points": [*mine, *foreign]}), encoding="utf-8"
    )
    rig = build_server(
        tmp_path, robots=1, fake_config=server_fake(), robot_extra=server_extra(), serve=True
    )
    owner = None
    try:
        owner = Tab(rig, OWNER)
        wait_until(owner.holds, 4.0, "the lock")
        place(rig, A)
        assert len(list_points(rig, OWNER)) == 500  # the foreign ones are not shown
        refused = post(rig, "/robots/r0/points", OWNER, json={"name": "the 501st"})
        assert refused.status_code == 422, refused.text
        assert field_problems(refused) == [("points", "too_many")]
        assert len(list_points(rig, OWNER)) == 500
        assert len(read_points_file(sim_file)["points"]) == 502
        # one out, one in
        assert delete(rig, OWNER, mine[0]["point_id"]).status_code == 204
        made = post(rig, "/robots/r0/points", OWNER, json={"name": "the 500th"})
        assert made.status_code == 201, made.text
        stored = read_points_file(sim_file)["points"]
        assert [p for p in stored if p["robot_id"] != "r0" or p["host"] != "127.0.0.1"] == foreign
        assert len(stored) == 502
        # a rename or re-teach never needs room
        full = patch(rig, OWNER, made.json()["point_id"], {"name": "renamed"})
        assert full.status_code == 200, full.text
    finally:
        if owner is not None:
            owner.close()
        stop_server(rig)


# -- bodies, unknown ids --------------------------------------------------------------------------


@pytest.mark.parametrize(
    "body",
    [{}, {"name": None}, {"reteach": False}, {"name": None, "reteach": False}],
    ids=["empty", "null-name", "no-reteach", "both-nothing"],
)
def test_a_patch_that_changes_nothing_is_invalid_request(
    one: ServerRig, tabs: list[Tab], body: dict[str, Any]
) -> None:
    owner_and_viewer(one, tabs)
    made = create_point(one, OWNER, "Home", A)
    before = points_file(one).read_bytes()
    response = patch(one, OWNER, made["point_id"], body)
    assert response.status_code == 422, response.text
    assert error_of(response)["code"] == "invalid_request"
    assert error_of(response)["details"]["fields"], response.text
    same = patch(one, OWNER, made["point_id"], {"name": "Home"})  # the name it has
    assert same.status_code == 422, same.text
    assert [p["revision"] for p in list_points(one)] == [1]
    assert points_file(one).read_bytes() == before
    assert len(point_events(one)) == 1  # the creation only


def test_an_unknown_point_or_robot_is_404_and_a_bad_body_is_422(
    one: ServerRig, tabs: list[Tab]
) -> None:
    owner_and_viewer(one, tabs)
    made = create_point(one, OWNER, "Home", A)
    for call in (
        lambda: patch(one, OWNER, "no-such-point", {"name": "x"}),
        lambda: patch(one, OWNER, "no-such-point", {"reteach": True}),
        lambda: delete(one, OWNER, "no-such-point"),
    ):
        response = call()
        assert (response.status_code, error_of(response)["code"]) == (404, "not_found")
        assert error_of(response)["robot_id"] == "r0"
    for method, path in (
        ("GET", "/robots/nobody/points"),
        ("POST", "/robots/nobody/points"),
        ("PATCH", f"/robots/nobody/points/{made['point_id']}"),
        ("DELETE", f"/robots/nobody/points/{made['point_id']}"),
    ):
        kwargs = {"json": {"name": "x"}} if method in ("POST", "PATCH") else {}
        response = request(one, method, path, client_id=OWNER, **kwargs)
        assert (response.status_code, error_of(response)["code"]) == (404, "unknown_robot"), path
    for content in (b"", b"not json", b"[1]", b'{"name": 5}', b'{"name": "a", "extra": 1}'):
        response = request(one, "POST", "/robots/r0/points", client_id=OWNER, content=content)
        assert response.status_code == 422, (content, response.text)
        assert error_of(response)["code"] == "invalid_request"
    for content in (b"not json", b"[1]", b'{"reteach": "yes"}', b'{"nope": 1}'):
        response = request(
            one, "PATCH", f"/robots/r0/points/{made['point_id']}", client_id=OWNER, content=content
        )
        assert response.status_code == 422, (content, response.text)
    assert [(p["name"], p["revision"]) for p in list_points(one)] == [("Home", 1)]


# -- what the core refuses -----------------------------------------------------------------------


def test_saving_while_the_arm_moves_or_without_fresh_feedback_is_refused_and_stores_nothing(
    one: ServerRig, tabs: list[Tab]
) -> None:
    owner_and_viewer(one, tabs)
    made = create_point(one, OWNER, "Home", A)
    before = points_file(one).read_bytes()
    fake = one.fakes[0]
    # the arm moves (a disabled arm turned by hand)
    fake.set_joint_speeds((0.0, 0.0, 0.0, 0.0, 0.0, 8.0))
    try:
        wait_until(
            lambda: not one.runtime.registry.snapshot("r0").control.at_rest, 3.0, "not at rest"
        )
        created = post(one, "/robots/r0/points", OWNER, json={"name": "moving"})
        assert (created.status_code, error_of(created)["code"]) == (409, "not_at_rest")
        reteach = patch(one, OWNER, made["point_id"], {"reteach": True})
        assert (reteach.status_code, error_of(reteach)["code"]) == (409, "not_at_rest")
        both = patch(one, OWNER, made["point_id"], {"name": "Away", "reteach": True})
        assert (both.status_code, error_of(both)["code"]) == (409, "not_at_rest")
        # a rename needs no position: it is allowed while the arm moves
        renamed = patch(one, OWNER, made["point_id"], {"name": "Renamed"})
        assert renamed.status_code == 200, renamed.text
    finally:
        fake.set_joint_speeds((0.0,) * 6)
    wait_until(lambda: one.runtime.registry.snapshot("r0").control.at_rest, 4.0, "at rest")
    assert [p["name"] for p in list_points(one)] == ["Renamed"]
    assert before != points_file(one).read_bytes()
    # packets arrive but their clock stops: the feedback is not fresh (the list says so: null)
    fake.faults.feedback_timestamp_frozen = True
    try:
        wait_until(
            lambda: list_points(one)[0]["frames_match"] is None, 4.0, "the feedback to go stale"
        )
        stale = post(one, "/robots/r0/points", OWNER, json={"name": "stale"})
        assert (stale.status_code, error_of(stale)["code"]) == (409, "feedback_not_fresh")
        reteach = patch(one, OWNER, made["point_id"], {"reteach": True})
        assert (reteach.status_code, error_of(reteach)["code"]) == (409, "feedback_not_fresh")
    finally:
        fake.faults.feedback_timestamp_frozen = False
    names = [p["name"] for p in list_points(one)]
    assert names == ["Renamed"]
    assert [p["revision"] for p in list_points(one)] == [2]  # nothing stored by a refusal


# -- the lock -------------------------------------------------------------------------------------


def test_only_the_lock_holder_changes_points_and_anyone_lists_them(
    one: ServerRig, tabs: list[Tab]
) -> None:
    owner_and_viewer(one, tabs)
    made = create_point(one, OWNER, "Home", A)
    before = points_file(one).read_bytes()
    responses: list[Any] = []
    for call in (
        lambda: post(one, "/robots/r0/points", OTHER, json={"name": "intruder"}),
        lambda: patch(one, OTHER, made["point_id"], {"name": "intruder"}),
        lambda: delete(one, OTHER, made["point_id"]),
        lambda: post(one, "/robots/r0/points", "nobody-at-all", json={"name": "intruder"}),
    ):
        response = call()
        responses.append(response)
        assert response.status_code == 403, response.text
        assert error_of(response)["code"] == "not_lock_holder"
    no_client = request(one, "POST", "/robots/r0/points", json={"name": "no client"})
    assert 400 <= no_client.status_code < 500  # no X-CR3-Client: nobody holds the lock
    assert [p["name"] for p in list_points(one, OTHER)] == ["Home"]
    assert points_file(one).read_bytes() == before
    assert len(point_events(one)) == 1
    # nothing the viewer got names the owner's id (ruling 5)
    assert not [r for r in responses if OWNER in r.text]
    # after a take-over the other tab is the holder
    _a, b = tabs
    b.lock_message("take_over")
    wait_until(b.holds, 6.0, "the viewer to hold the lock")
    assert patch(one, OTHER, made["point_id"], {"name": "Mine"}).status_code == 200
    assert patch(one, OWNER, made["point_id"], {"name": "Back"}).status_code == 403


# -- flags ----------------------------------------------------------------------------------------


def test_frames_match_follows_the_active_frames_and_is_null_without_fresh_feedback(
    one: ServerRig, tabs: list[Tab]
) -> None:
    owner_and_viewer(one, tabs)
    fake = one.fakes[0]
    mine = Pose(10.0, 0.0, 0.0, 0.0, 0.0, 0.0)
    fake.define_frame("user", 1, mine)
    fake.select_frames(user_index=1, tool_index=0)
    wait_until(
        lambda: one.runtime.registry.snapshot("r0").feedback.packet.user_index == 1, 3.0, "user 1"
    )
    made = create_point(one, OWNER, "Home", A)
    assert made["frames_match"] is True
    fake.select_frames(user_index=0, tool_index=0)
    wait_until(
        lambda: list_points(one)[0]["frames_match"] is False, 3.0, "frames_match false (index)"
    )
    fake.select_frames(user_index=1, tool_index=0)
    wait_until(lambda: list_points(one)[0]["frames_match"] is True, 3.0, "frames_match true")
    # the definition of the active frame changed, the index did not
    fake.define_frame("user", 1, Pose(0.0, 0.0, 1.0, 0.0, 0.0, 0.0))
    wait_until(
        lambda: list_points(one)[0]["frames_match"] is False, 3.0, "frames_match false (definition)"
    )
    fake.define_frame("user", 1, mine)
    wait_until(lambda: list_points(one)[0]["frames_match"] is True, 3.0, "frames_match true again")
    # without fresh feedback it is not known
    fake.faults.feedback_timestamp_frozen = True
    try:
        wait_until(lambda: list_points(one)[0]["frames_match"] is None, 3.0, "frames_match null")
    finally:
        fake.faults.feedback_timestamp_frozen = False
    wait_until(lambda: list_points(one)[0]["frames_match"] is True, 3.0, "frames_match known")


def test_inside_limits_is_false_for_a_point_outside_the_soft_limits_and_null_without_limits(
    server_factory: ServerFactory, tabs: list[Tab]
) -> None:
    """A point beyond a soft limit can be saved and shown (it can never be moved to)."""
    limits = [[-150.0, 103.0], *[list(pair) for pair in server_extra()["joint_limits_deg"][1:]]]
    rig = server_factory(
        robots=1, fake_config=server_fake(limits), robot_extra=server_extra(limits)
    )
    owner_and_viewer(rig, tabs)
    outside = create_point(rig, OWNER, "outside", START)  # J1 106.08 > 103
    inside = create_point(rig, OWNER, "inside", B)  # J1 100.08
    assert (outside["inside_limits"], inside["inside_limits"]) == (False, True)
    listed = {p["name"]: p["inside_limits"] for p in list_points(rig)}
    assert listed == {"outside": False, "inside": True}
    place(rig, START)
    reteached = patch(rig, OWNER, inside["point_id"], {"reteach": True})
    assert reteached.status_code == 200
    assert reteached.json()["inside_limits"] is False


def test_inside_limits_is_null_when_the_limits_are_not_configured(
    server_factory: ServerFactory, tabs: list[Tab]
) -> None:
    rig = server_factory(robots=1, fake_config=server_fake(None), robot_extra=server_extra(None))
    owner_and_viewer(rig, tabs)
    made = create_point(rig, OWNER, "Home", A)
    assert made["inside_limits"] is None
    assert list_points(rig)[0]["inside_limits"] is None


# -- events and secrets ---------------------------------------------------------------------------


def test_point_events_reach_a_second_tab_and_name_no_client(
    one: ServerRig, tabs: list[Tab], clients: list[WsClient]
) -> None:
    """Criterion 2: both tabs see the `point` events; ruling 5: no client id in them."""
    owner_and_viewer(one, tabs)
    viewer_tel, _welcome = telemetry(one, client_id=OTHER)
    owner_tel, _welcome = telemetry(one, client_id=OWNER)
    clients.extend([viewer_tel, owner_tel])
    seen: dict[str, list[dict[str, Any]]] = {"viewer": [], "owner": []}

    def gather() -> None:
        for key, client in (("viewer", viewer_tel), ("owner", owner_tel)):
            for message in client.collect(0.05):
                if message["type"] == "events":
                    seen[key].extend(e for e in message["events"] if e["kind"] == "point")

    made = create_point(one, OWNER, "Home", A)
    assert patch(one, OWNER, made["point_id"], {"name": "Base"}).status_code == 200
    assert delete(one, OWNER, made["point_id"]).status_code == 204
    wait_until(lambda: (gather(), all(len(v) >= 3 for v in seen.values()))[1], 5.0, "3 events")
    for key, events in seen.items():
        assert [(e["data"]["what"], e["data"]["revision"]) for e in events] == [
            ("saved", 1),
            ("updated", 2),
            ("deleted", 2),
        ], key
        assert [e["data"]["name"] for e in events] == ["Home", "Base", "Base"]
        assert all(e["data"]["point_id"] == made["point_id"] for e in events)
        assert all(e["robot_id"] == "r0" for e in events)
        assert OWNER not in json.dumps(events), "the owner's client id is in a point event"
    # the list and every refusal the viewer gets say nothing of the owner either
    assert OWNER not in json.dumps(list_points(one, OTHER))
    refused = post(one, "/robots/r0/points", OTHER, json={"name": "x"})
    assert OWNER not in refused.text


# -- storage --------------------------------------------------------------------------------------


def test_a_storage_failure_answers_storage_error_and_changes_nothing(
    one: ServerRig, tabs: list[Tab]
) -> None:
    owner_and_viewer(one, tabs)
    made = create_point(one, OWNER, "Home", A)
    target = points_file(one)
    before = target.read_bytes()
    events_before = len(point_events(one))
    # the file's directory is replaced by a plain file: nothing can be written there
    holder_dir = target.parent
    moved = holder_dir.with_name("sim-moved")
    holder_dir.rename(moved)
    holder_dir.write_text("in the way", encoding="utf-8")
    try:
        responses = [
            post(one, "/robots/r0/points", OWNER, json={"name": "New"}),
            patch(one, OWNER, made["point_id"], {"name": "Other"}),
            patch(one, OWNER, made["point_id"], {"reteach": True}),
            delete(one, OWNER, made["point_id"]),
        ]
        for response in responses:
            assert response.status_code == 500, response.text
            error = error_of(response)
            assert error["code"] == "storage_error"
            assert error["robot_id"] == "r0"
            assert "path" in error["details"]
        # nothing changed in memory, no event was published
        assert [(p["name"], p["revision"]) for p in list_points(one)] == [("Home", 1)]
        assert len(point_events(one)) == events_before
    finally:
        holder_dir.unlink()
        moved.rename(holder_dir)
    assert target.read_bytes() == before
    # and the next change works
    assert patch(one, OWNER, made["point_id"], {"name": "Other"}).status_code == 200


def test_a_real_robots_points_are_kept_in_their_own_file(tmp_path: Path) -> None:
    """A robot that is not simulated keeps its points in `data/points.json`, never in the
    simulator's file."""
    write_phase_lock(tmp_path / "data", [PhaseRecord("r0", "127.0.0.1", 3)])
    rig = build_server(
        tmp_path,
        robots=1,
        fake_config=server_fake(),
        robot_extra=server_extra(),
        simulated=False,
    )
    tab: Tab | None = None
    try:
        tab = Tab(rig, OWNER)
        wait_until(tab.holds, 4.0, "the lock")
        made = create_point(rig, OWNER, "Real", A)
        assert made["name"] == "Real"
        assert [
            p["name"] for p in read_points_file(points_file(rig, simulated=False))["points"]
        ] == ["Real"]
        assert not points_file(rig, simulated=True).exists()
    finally:
        if tab is not None:
            tab.close()
        stop_server(rig)


def test_enabled_arm_at_rest_can_save_and_reteach(one: ServerRig, tabs: list[Tab]) -> None:
    """`save_point` is allowed in the enabled states too: a point is taught with the arm held."""
    owner_and_viewer(one, tabs)
    place(one, A)
    enable_robot(one, OWNER)
    wait_until(lambda: one.runtime.registry.snapshot("r0").control.at_rest, 4.0, "at rest")
    made = post(one, "/robots/r0/points", OWNER, json={"name": "Held"})
    assert made.status_code == 201, made.text
    assert tuple(made.json()["joints_deg"]) == tuple(one.fakes[0].snapshot().joints_deg)
    again = patch(one, OWNER, made.json()["point_id"], {"reteach": True})
    assert again.status_code == 200
    assert again.json()["revision"] == 2
