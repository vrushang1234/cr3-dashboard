"""Helpers for the points and go-to API tests of M6 (T6.10): a real server on fake robots.

A point is taught as the operator does it: the arm is put somewhere while it is DISABLED (the fake
robot's `set_joints`; an enabled arm is never moved from outside) and `POST .../points` stores what
the core captured. Everything goes through the REST routes, the control socket (`tests/wsmotion.py`)
and the fake robot's own record; nothing here reads a private attribute of the product.

Positions (the fake robot's own kinematics, `tests/gotoutil.py`):

- `A`: the fake robot's start position;
- `B`: a small joint move from `A` (6, 3, 4, 5, 2 and 7 degrees), so a go-to is over in a few
  seconds;
- `L`: the flange 30 mm along x from `A` with the same orientation (a straight line needs no
  verified angle convention).
"""

from __future__ import annotations

import json
import time
from collections.abc import Sequence
from pathlib import Path
from typing import Any

from tests.gotoutil import shifted
from tests.motionutil import START
from tests.serverutil import ServerRig, request
from tests.support import wait_until
from tests.wsmotion import Tab, enable_robot, post

A = START
B = (
    START[0] - 6.0,
    START[1] + 3.0,
    START[2] - 4.0,
    START[3] + 5.0,
    START[4] + 2.0,
    START[5] - 7.0,
)
L = shifted(START, (30.0, 0.0, 0.0))
KINEMATICS = frozenset({"positivesolution", "inversesolution"})
CAPTURE = ("joints_deg", "pose", "user_index", "tool_index", "user_frame", "tool_frame")
POINT_FIELDS = {
    "point_id", "robot_id", "name", "revision", "joints_deg", "pose", "user_index", "tool_index",
    "user_frame", "tool_frame", "created_utc", "updated_utc", "frames_match", "inside_limits",
}  # fmt: skip


def error_of(response: Any) -> dict[str, Any]:
    body: dict[str, Any] = response.json()["error"]
    return body


def field_problems(response: Any) -> list[tuple[str, str]]:
    """`(path, problem)` of every field of an `invalid_request` answer."""
    return [(f["path"], f["problem"]) for f in error_of(response)["details"]["fields"]]


def place(rig: ServerRig, joints: Sequence[float], robot_id: str = "r0") -> None:
    """Put the (disabled) fake arm at `joints` and wait until the server sees it there, at rest."""
    index = rig.robot_ids.index(robot_id)
    fake = rig.fakes[index]
    fake.set_joints(tuple(joints))
    goal = tuple(fake.snapshot().joints_deg)

    def there() -> bool:
        snapshot = rig.runtime.registry.snapshot(robot_id)
        view = snapshot.feedback
        return (
            view is not None
            and tuple(view.packet.q_actual_deg) == goal
            and snapshot.control.at_rest
        )

    wait_until(there, 6.0, f"the server's view at {list(joints)} and at rest")


def create_point(
    rig: ServerRig,
    client_id: str,
    name: str,
    joints: Sequence[float] | None = None,
    robot_id: str = "r0",
) -> dict[str, Any]:
    """Place the arm (if `joints` is given) and `POST` a point; the `Point` body of the `201`."""
    if joints is not None:
        place(rig, joints, robot_id)
    response = post(rig, f"/robots/{robot_id}/points", client_id, json={"name": name})
    assert response.status_code == 201, response.text
    body: dict[str, Any] = response.json()
    return body


def list_points(
    rig: ServerRig, client_id: str | None = None, robot_id: str = "r0"
) -> list[dict[str, Any]]:
    response = request(rig, "GET", f"/robots/{robot_id}/points", client_id=client_id)
    assert response.status_code == 200, response.text
    body: list[dict[str, Any]] = response.json()
    return body


def request_goto(
    rig: ServerRig,
    client_id: str,
    point_id: str,
    path: str = "joint",
    robot_id: str = "r0",
) -> Any:
    return post(
        rig,
        f"/robots/{robot_id}/plans",
        client_id,
        json={"kind": "goto_point", "point_id": point_id, "path": path},
    )


def plan_goto(
    rig: ServerRig,
    client_id: str,
    point_id: str,
    path: str = "joint",
    robot_id: str = "r0",
    timeout_s: float = 10.0,
) -> dict[str, Any]:
    """Request a go-to plan and poll until it is no longer `planning`; the `Plan` body."""
    response = request_goto(rig, client_id, point_id, path, robot_id)
    assert response.status_code == 202, response.text
    plan: dict[str, Any] = response.json()
    deadline = time.perf_counter() + timeout_s
    while plan["status"] == "planning" and time.perf_counter() < deadline:
        time.sleep(0.05)
        plan = request(
            rig, "GET", f"/robots/{robot_id}/plans/{plan['plan_id']}", client_id=client_id
        ).json()
    return plan


def wait_token(rig: ServerRig, plan_id: str, timeout_s: float = 4.0) -> None:
    """The plan's token is issued by the control socket's watcher shortly after `ready`; a
    `motion_start` before that would find the token unknown. Wait for the `plan` event."""
    wait_until(
        lambda: any(
            e.kind == "plan"
            and e.data["plan"]["plan_id"] == plan_id
            and e.data["plan"]["status"] == "ready"
            for e in rig.runtime.registry.events.since(0, limit=100000)[0]
        ),
        timeout_s,
        "the plan event",
    )
    time.sleep(0.15)  # the watcher polls every few tens of milliseconds


def run_goto(tab: Tab, plan_id: str, robot_id: str = "r0") -> tuple[str, dict[str, Any]]:
    """`motion_start` for the plan; the motion id and the first `motion_state` of it."""
    motion_id = tab.start_plan(plan_id, robot_id=robot_id)
    wait_until(lambda: tab.motion_states(motion_id) != [], 4.0, "an answer")
    return motion_id, tab.motion_states(motion_id)[0]


def motion_events(rig: ServerRig, robot_id: str = "r0") -> list[dict[str, Any]]:
    events, _ = rig.runtime.registry.events.since(0, limit=100000)
    return [
        {**e.data, "robot_id": e.robot_id}
        for e in events
        if e.kind == "motion" and e.robot_id == robot_id
    ]


def point_events(rig: ServerRig) -> list[Any]:
    events, _ = rig.runtime.registry.events.since(0, limit=100000)
    return [e for e in events if e.kind == "point"]


def kinematics_received(rig: ServerRig, robot_id: str = "r0") -> list[str]:
    fake = rig.fakes[rig.robot_ids.index(robot_id)]
    return [r.name for r in fake.received() if r.name in KINEMATICS]


def points_file(rig: ServerRig, *, simulated: bool = True) -> Path:
    return rig.data_dir / "sim" / "points.json" if simulated else rig.data_dir / "points.json"


def read_points_file(path: Path) -> dict[str, Any]:
    document: dict[str, Any] = json.loads(path.read_text(encoding="utf-8"))
    return document


def teach_and_enable(
    rig: ServerRig,
    owner: str,
    *,
    goal: Sequence[float] = B,
    start: Sequence[float] = A,
    name: str = "target",
    robot_id: str = "r0",
) -> dict[str, Any]:
    """Teach a point at `goal`, put the arm at `start`, enable it: the point, ready to go to."""
    point = create_point(rig, owner, name, goal, robot_id)
    place(rig, start, robot_id)
    enable_robot(rig, owner, robot_id)
    wait_until(lambda: rig.runtime.registry.snapshot(robot_id).control.at_rest, 4.0, "at rest")
    return point


def ready_plan(
    rig: ServerRig, tab: Tab, point_id: str, path: str = "joint", robot_id: str = "r0"
) -> dict[str, Any]:
    """A `ready` go-to plan whose token the control socket has issued."""
    plan = plan_goto(rig, tab.client_id, point_id, path, robot_id)
    assert plan["status"] == "ready", plan
    wait_token(rig, plan["plan_id"])
    return plan


def arm_joints(rig: ServerRig, robot_id: str = "r0") -> tuple[float, ...]:
    return tuple(rig.fakes[rig.robot_ids.index(robot_id)].snapshot().joints_deg)


def apart_deg(a: Sequence[float], b: Sequence[float]) -> float:
    return max(abs(x - y) for x, y in zip(a, b, strict=True))
