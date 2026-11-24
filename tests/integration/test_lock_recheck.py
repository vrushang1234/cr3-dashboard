"""Ruling 129(c) (R4B-M2): the control lock is checked again after the request body has been
read, immediately before the submit, in every changing route, and in `motion_start` after its
last await.

Black box: a real server on a fake robot (joint limits and a gripper configured), tabs on
`/ws/control` (`LiveTab`, `tests/integration/test_api_drag.py`), a telemetry watcher for what the
second tab is sent, and requests whose body is held back on a raw socket (`tests/heldbody.py`):
`Expect: 100-continue` makes the server say exactly when the route has passed its first lock
check and is waiting for the body. Then the lock moves (tab B takes over; or A releases it; or
A's control connection closes and the lock's grace period runs out), then the body arrives:
`403 not_lock_holder`, nothing reaches the fake robot, nothing is stored (the configuration, the
points files, the backups), no confirmation is consumed (B redeeming A's token is told
`other_client`, not `used`; after a release A redeems it itself), B can act, and A's client id is
in nothing B receives (ruling 5).

The list of routes is not typed by hand: it is every route of `backend.api.schema.ROUTES` marked
`lock` that declares a request body, plus every other `lock` route that the server shows reading
a body (`100 Continue`). A route on that list that this module has no recipe for fails.

`motion_start` arrives in one WebSocket message, so its body cannot be held back; its last await
before the submit is the hub sending notices to the requesting connection. Nothing outside the
server can hold that await open (it only suspends when the socket's buffer is full), so that one
test reaches inside (ruling 112(d)): it wraps the hub's `_send_notices` so that the call made
from `_motion_start` waits until the test has moved the lock. The release and expiry cases do
not exist for `motion_start`: they would arrive on the same connection, whose messages are
handled one after the other.

Cost (measured; 25 tests, 42 s on `-n 4` with the seven routes without a body, ruling 189(a)):
about 21 servers on `-n 2`, plus 6 s serial (the expiry case
waits out the 5 s grace once, for all routes together).
"""

from __future__ import annotations

import asyncio
import json
import sys
import threading
import time
import uuid
from collections.abc import Callable, Iterator
from dataclasses import dataclass, field
from typing import Any

import pytest

from backend.api.schema import ROUTES, Route
from backend.session.control_lock import LOCK_GRACE_S
from tests.conftest import ServerFactory
from tests.eeapiutil import settle_s
from tests.heldbody import HeldRequest, RawResponse
from tests.integration.test_api_drag import Clients, LiveTab
from tests.motionutil import WIDE_LIMITS
from tests.serverutil import ServerRig, request
from tests.support import wait_until
from tests.wsmotion import enable_robot, server_extra, server_fake

# What the server asks the fake robot by itself while nobody commands anything (and the halt of
# a take-over of an arm at rest): queries only.
READ_ONLY = frozenset({"robotmode", "geterrorid"})
STEP = {"kind": "cartesian_step", "frame": "base", "axis": "x", "direction": 1, "step": 5}
EVENT_KINDS = ("plan", "point", "operation", "end_effector", "config")


@pytest.fixture
def clients() -> Iterator[Clients]:
    opened = Clients()
    yield opened
    opened.close()


# -- the server and what must not change -----------------------------------------------------------


def lock_server(server_factory: ServerFactory) -> ServerRig:
    rig: ServerRig = server_factory(
        robots=1,
        robot_extra=server_extra(WIDE_LIMITS, end_effector={"driver": "dh_ag145"}),
        fake_config=server_fake(WIDE_LIMITS),
    )
    return rig


def stored_files(rig: ServerRig) -> dict[str, bytes]:
    """Every file a changing route may write: the configuration folder, the points files and
    the backups."""
    roots = [rig.runtime.options.config_path.parent, rig.data_dir / "backups"]
    found: dict[str, bytes] = {}
    for root in roots:
        if root.exists():
            for path in sorted(root.rglob("*")):
                if path.is_file():
                    found[str(path)] = path.read_bytes()
    for path in (rig.data_dir / "points.json", rig.data_dir / "sim" / "points.json"):
        if path.exists():
            found[str(path)] = path.read_bytes()
    return found


def changing_commands(rig: ServerRig, after: int) -> list[str]:
    return [r.text for r in rig.fakes[0].received()[after:] if r.name not in READ_ONLY]


def event_count(rig: ServerRig) -> dict[str, int]:
    events, _ = rig.runtime.registry.events.since(0, limit=100000)
    return {kind: sum(1 for e in events if e.kind == kind) for kind in EVENT_KINDS}


@dataclass
class Before:
    files: dict[str, bytes]
    received: int
    events: dict[str, int]

    @classmethod
    def take(cls, rig: ServerRig) -> Before:
        return cls(stored_files(rig), len(rig.fakes[0].received()), event_count(rig))

    def check_unchanged(self, rig: ServerRig) -> None:
        settle_s(0.3)  # whatever an accepted request would set off has had time to start
        assert changing_commands(rig, self.received) == []
        assert stored_files(rig) == self.files, "a file was written"
        assert event_count(rig) == self.events


# -- how to call each route ------------------------------------------------------------------------


@dataclass
class Ctx:
    rig: ServerRig
    a: LiveTab
    tokens: dict[str, str] = field(default_factory=dict)
    point_id: str = ""


@dataclass(frozen=True)
class Recipe:
    """How to make one route's request from tab A, and its token's action if it redeems one."""

    body: Callable[[Ctx], Any]
    path_params: Callable[[Ctx], dict[str, str]] = lambda _ctx: {}
    token_action: str | None = None  # the confirmation the body carries
    needs_point: bool = False


def _token(action: str) -> Callable[[Ctx], Any]:
    return lambda ctx: {"confirm_token": ctx.tokens[action]}


# The seven routes that take no body used not to read it, so they had no window; since ruling
# 189(a) they read it (to refuse one: `api.md` 1) and check the lock again after it: `{}` is what
# the holder sends, and each has its recipe here.
RECIPES: dict[tuple[str, str], Recipe] = {
    ("POST", "/robots/{id}/clear-stop"): Recipe(lambda _c: {}),
    ("POST", "/robots/{id}/power-on"): Recipe(lambda _c: {}),
    ("POST", "/robots/{id}/disable"): Recipe(lambda _c: {}),
    ("POST", "/robots/{id}/clear-errors"): Recipe(lambda _c: {}),
    ("POST", "/robots/{id}/external-control/acknowledge"): Recipe(lambda _c: {}),
    ("DELETE", "/robots/{id}/plans/{plan_id}"): Recipe(
        lambda _c: {}, lambda _ctx: {"plan_id": "no-such-plan"}
    ),
    ("DELETE", "/robots/{id}/points/{point_id}"): Recipe(
        lambda _c: {}, lambda ctx: {"point_id": ctx.point_id}, needs_point=True
    ),
    ("POST", "/robots/{id}/confirmations"): Recipe(lambda _c: {"action": "enable"}),
    ("POST", "/robots/{id}/enable"): Recipe(_token("enable"), token_action="enable"),
    ("PUT", "/robots/{id}/speed"): Recipe(lambda _c: {"fraction": 0.5}),
    ("PUT", "/robots/{id}/config/payload"): Recipe(
        lambda _c: {"mass_kg": 1.0, "center_mm": [0.0, 0.0, 50.0]}
    ),
    ("POST", "/robots/{id}/plans"): Recipe(lambda _c: dict(STEP)),
    ("PUT", "/robots/{id}/config/joint-limits"): Recipe(
        lambda _c: {"joint_limits_deg": [[-150.0, 150.0]] * 6}
    ),
    ("POST", "/robots/{id}/points"): Recipe(lambda _c: {"name": "taught while unlocked"}),
    ("PATCH", "/robots/{id}/points/{point_id}"): Recipe(
        lambda _c: {"name": "renamed while unlocked"},
        lambda ctx: {"point_id": ctx.point_id},
        needs_point=True,
    ),
    ("POST", "/robots/{id}/drag/start"): Recipe(_token("drag_start"), token_action="drag_start"),
    ("POST", "/robots/{id}/drag/stop"): Recipe(lambda _c: {}),
    ("POST", "/robots/{id}/end-effector/connect"): Recipe(lambda _c: {}),
    ("POST", "/robots/{id}/end-effector/home"): Recipe(
        _token("gripper_home"), token_action="gripper_home"
    ),
    ("POST", "/robots/{id}/end-effector/move"): Recipe(lambda _c: {"opening_permille": 500}),
    ("PUT", "/robots/{id}/end-effector/force"): Recipe(lambda _c: {"force_percent": 50}),
}
# The token routes and the route that redeems each action.
REDEEMS = {
    "enable": "/robots/r0/enable",
    "drag_start": "/robots/r0/drag/start",
    "gripper_home": "/robots/r0/end-effector/home",
}


def lock_routes() -> list[Route]:
    return [r for r in ROUTES if r.lock]


def body_routes() -> list[Route]:
    """Every lock route that declares a body, and every lock route this module has a recipe for
    (those that read a body without declaring one; `test_every_lock_route_that_reads_a_body_has_a
    _recipe` checks that no other one does)."""
    return [r for r in lock_routes() if r.request is not None or (r.method, r.path) in RECIPES]


def route_id(route: Route) -> str:
    return f"{route.method} {route.path}"


def concrete(route: Route, recipe: Recipe, ctx: Ctx) -> str:
    return route.path.format(id="r0", **recipe.path_params(ctx))


def prepare(rig: ServerRig, a: LiveTab, recipes: list[Recipe]) -> Ctx:
    """As tab A (holding the lock): a confirmation for every action a recipe redeems, and a
    point when one is needed."""
    ctx = Ctx(rig, a)
    for recipe in recipes:
        if recipe.token_action is not None and recipe.token_action not in ctx.tokens:
            ctx.tokens[recipe.token_action] = confirmation(rig, a.client_id, recipe.token_action)
        if recipe.needs_point and not ctx.point_id:
            wait_until(lambda: rig.runtime.registry.snapshot("r0").control.at_rest, 6.0, "rest")
            made = request(
                rig, "POST", "/robots/r0/points", client_id=a.client_id, json={"name": "p"}
            )
            assert made.status_code == 201, made.text
            ctx.point_id = made.json()["point_id"]
    return ctx


def confirmation(rig: ServerRig, client_id: str, action: str) -> str:
    response = request(
        rig, "POST", "/robots/r0/confirmations", client_id=client_id, json={"action": action}
    )
    assert response.status_code == 201, response.text
    token: str = response.json()["token"]
    return token


def recipe_for(route: Route) -> Recipe:
    recipe = RECIPES.get((route.method, route.path))
    if recipe is None:
        pytest.fail(
            f"{route_id(route)} needs the lock and reads a body, and this test does not know how "
            "to call it: add a recipe so that its re-check of the lock after the body is tested "
            "(ruling 129(c))"
        )
    return recipe


def check_refused(answer: RawResponse, holder_label: str | None) -> None:
    assert answer.status == 403, answer.text
    error = answer.error
    assert error["code"] == "not_lock_holder", error
    assert error["details"] == {"holder_client_id": None, "holder_label": holder_label}, error


def hold(rig: ServerRig, route: Route, recipe: Recipe, ctx: Ctx) -> HeldRequest:
    """A's request sent without its body; returns once the route waits for the body."""
    held = HeldRequest(
        rig, route.method, concrete(route, recipe, ctx), ctx.a.client_id, recipe.body(ctx)
    )
    assert held.wait_continue(), f"{route_id(route)} did not ask for its body"
    return held


def tab_b_takes_over(b: LiveTab) -> None:
    after = b.take_over()
    b.wait_state_after(after, lambda m: m["you_hold"], 5.0, "r0", "B holds the lock")


# -- the route list --------------------------------------------------------------------------------


def test_every_lock_route_that_reads_a_body_has_a_recipe(
    server_factory: ServerFactory, clients: Clients
) -> None:
    """The list derived from the application (ruling 189(a), 189(f)): every lock route has a
    recipe, and every lock route asks for its body (`100 Continue`) when the lock holder sends
    it one: since ruling 187(c) the routes that take no body read it to refuse one, so each has
    a window between the lock check and the submit and must check the lock again after it. A
    lock route that answers without reading its body fails this test, as does one with no
    recipe: it would escape the tests below."""
    missing = [route_id(r) for r in lock_routes() if (r.method, r.path) not in RECIPES]
    assert missing == [], f"lock routes with no recipe here: {missing}"
    unknown = [k for k in RECIPES if k not in {(r.method, r.path) for r in lock_routes()}]
    assert unknown == [], f"recipes for routes that are not lock routes: {unknown}"
    rig = lock_server(server_factory)
    a = clients.tab(rig)
    wait_until(a.holds, 4.0, "A holds the lock")
    reads: list[str] = []
    for route in lock_routes():
        if route.request is not None:
            continue
        path = route.path.format(id="r0", plan_id="no-such-plan", point_id=str(uuid.uuid4()))
        with HeldRequest(rig, route.method, path, a.client_id, b"{}") as held:
            if held.wait_continue():
                reads.append(route_id(route))
                held.send_body()
            held.response()
    expected = sorted(route_id(r) for r in lock_routes() if r.request is None)
    assert sorted(reads) == expected, (
        f"lock routes without a declared body that read one: {sorted(reads)}; "
        f"all of them must ({expected})"
    )
    assert len(lock_routes()) == 21  # api.md 4 and session.md 1: twenty-one routes need the lock


# -- B takes over while A's body is in flight ------------------------------------------------------


@pytest.mark.parametrize("route", body_routes(), ids=route_id)
def test_a_body_that_arrives_after_a_take_over_is_refused_and_nothing_happens(
    server_factory: ServerFactory, clients: Clients, route: Route
) -> None:
    """Every lock route, one at a time. Proven by breaking the product: the second check of the
    lock removed from each of the seven routes that take no body (ruling 189(a); clear-stop B217,
    power-on B218, disable B219, clear-errors B220, external-control/acknowledge B221, DELETE
    plans B222, DELETE points B223) fails this test for that route."""
    recipe = recipe_for(route)
    rig = lock_server(server_factory)
    a = clients.tab(rig)
    wait_until(a.holds, 4.0, "A holds the lock")
    b = clients.tab(rig)
    watcher = clients.watcher(rig, b.client_id)
    ctx = prepare(rig, a, [recipe])
    with hold(rig, route, recipe, ctx) as held:
        tab_b_takes_over(b)
        before = Before.take(rig)
        held.send_body()
        answer = held.response()
    check_refused(answer, b.label)
    before.check_unchanged(rig)
    if recipe.token_action is not None:
        # A's token was not consumed by the refusal: B redeeming it is told `other_client`
        # (a take-over voids it, session.md 7), not `used`; B's own confirmation works.
        void = request(
            rig,
            "POST",
            REDEEMS[recipe.token_action],
            client_id=b.client_id,
            json={"confirm_token": ctx.tokens[recipe.token_action]},
        )
        assert void.status_code == 409, void.text
        assert void.json()["error"]["details"] == {"reason": "other_client"}, void.text
    if route.path == "/robots/{id}/confirmations" or recipe.token_action is not None:
        assert confirmation(rig, b.client_id, recipe.token_action or "enable")
    # B can act: B's own Enable (with its own confirmation) is accepted.
    enable_robot(rig, b.client_id)
    assert a.client_id not in json.dumps(b.snapshot())
    assert a.client_id not in watcher.everything()


# -- A releases the lock, or the lock expires, while the bodies are in flight ----------------------


def held_for_every_route(rig: ServerRig, a: LiveTab) -> tuple[Ctx, list[tuple[Route, HeldRequest]]]:
    routes = body_routes()
    recipes = [recipe_for(r) for r in routes]
    ctx = prepare(rig, a, recipes)
    helds = [(r, hold(rig, r, recipe, ctx)) for r, recipe in zip(routes, recipes, strict=True)]
    return ctx, helds


def send_every_body(helds: list[tuple[Route, HeldRequest]]) -> dict[str, RawResponse]:
    answers: dict[str, RawResponse] = {}
    for route, held in helds:
        held.send_body()
        answers[route_id(route)] = held.response()
        held.close()
    return answers


def test_bodies_that_arrive_after_the_holder_released_the_lock_are_refused(
    server_factory: ServerFactory, clients: Clients
) -> None:
    """Every route at once: A's requests wait for their bodies, A releases the lock, the bodies
    arrive: each `403 not_lock_holder` (nobody holds the lock), nothing sent or stored. A then
    takes the lock again and its own enable token is still good (it was not consumed)."""
    rig = lock_server(server_factory)
    a = clients.tab(rig)
    wait_until(a.holds, 4.0, "A holds the lock")
    b = clients.tab(rig)
    watcher = clients.watcher(rig, b.client_id)
    ctx, helds = held_for_every_route(rig, a)
    try:
        mark = a.mark()
        a.lock_message("lock_release")
        a.wait_state_after(mark, lambda m: not m["you_hold"], 3.0, "r0", "A released")
        before = Before.take(rig)
        answers = send_every_body(helds)
    finally:
        for _route, held in helds:
            held.close()
    for name, answer in answers.items():
        assert answer.status == 403, (name, answer.text)
        check_refused(answer, None)
    before.check_unchanged(rig)
    mark = a.mark()
    a.lock_message("lock_request")
    a.wait_state_after(mark, lambda m: m["you_hold"], 3.0, "r0", "A holds the lock again")
    redeemed = request(
        rig,
        "POST",
        "/robots/r0/enable",
        client_id=a.client_id,
        json={"confirm_token": ctx.tokens["enable"]},
    )
    assert redeemed.status_code == 202, redeemed.text
    assert a.client_id not in json.dumps(b.snapshot())
    assert a.client_id not in watcher.everything()


@pytest.mark.serial  # a: the lock kept for the 5 s grace less 0.1 s
def test_bodies_that_arrive_after_the_lock_expired_are_refused(
    server_factory: ServerFactory, clients: Clients
) -> None:
    """Every route at once: A's requests wait for their bodies, A's control connection closes
    and the lock's grace period runs out (the lock is free), the bodies arrive: each
    `403 not_lock_holder`, nothing sent or stored. Serial: it waits out the 5 s grace."""
    rig = lock_server(server_factory)
    a = clients.tab(rig)
    wait_until(a.holds, 4.0, "A holds the lock")
    b = clients.tab(rig)
    watcher = clients.watcher(rig, b.client_id)
    _ctx, helds = held_for_every_route(rig, a)
    try:
        mark = b.mark()
        closed = time.perf_counter()
        a.close()
        b.wait_state_after(
            mark,
            lambda m: m["lock"]["holder_label"] is None,
            LOCK_GRACE_S + 2.0,
            "r0",
            "the lock free after its grace",
        )
        assert time.perf_counter() - closed >= LOCK_GRACE_S - 0.1
        before = Before.take(rig)
        answers = send_every_body(helds)
    finally:
        for _route, held in helds:
            held.close()
    for name, answer in answers.items():
        assert answer.status == 403, (name, answer.text)
        check_refused(answer, None)
    before.check_unchanged(rig)
    assert a.client_id not in json.dumps(b.snapshot())
    assert a.client_id not in watcher.everything()


# -- motion_start ----------------------------------------------------------------------------------


class HeldNotices:
    """Reaches inside (ruling 112(d)): no request from outside can keep `motion_start`'s last
    await open, so the hub's `_send_notices` is wrapped on the instance; the call made from
    `_motion_start` waits (yielding to the event loop) until `release` is set. Every other
    caller is passed straight through."""

    def __init__(self, hub: Any) -> None:
        self.hub = hub
        self.entered = threading.Event()
        self.release = threading.Event()
        self._original = hub._send_notices

    def __enter__(self) -> HeldNotices:
        original = self._original

        def wrapped(notices: Any) -> Any:
            if sys._getframe(1).f_code.co_name != "_motion_start":
                return original(notices)

            async def held() -> None:
                self.entered.set()
                # the release comes from another thread: polled, yielding to the event loop
                while not self.release.is_set():  # noqa: ASYNC110
                    await asyncio.sleep(0.01)
                await original(notices)

            return held()

        self.hub._send_notices = wrapped
        return self

    def __exit__(self, *_exc: object) -> None:
        self.release.set()
        self.hub._send_notices = self._original


def test_a_motion_start_whose_last_await_outlasts_a_take_over_is_refused(
    server_factory: ServerFactory, clients: Clients
) -> None:
    """A holds the lock, the arm enabled at rest; A's `motion_start` (a jog) is held at its
    last await (see `HeldNotices`) while B takes over; then it goes on: refused
    `not_lock_holder`, no motion command reaches the fake robot, B holds the lock."""
    rig = lock_server(server_factory)
    a = clients.tab(rig)
    wait_until(a.holds, 4.0, "A holds the lock")
    b = clients.tab(rig)
    watcher = clients.watcher(rig, b.client_id)
    enable_robot(rig, a.client_id)
    wait_until(lambda: rig.runtime.registry.snapshot("r0").control.at_rest, 6.0, "at rest")
    hub = rig.app.state.web.control
    with HeldNotices(hub) as notices:
        motion_id = a.start_jog(1, 1)
        assert notices.entered.wait(3.0), "motion_start never reached its last await"
        tab_b_takes_over(b)
        before = Before.take(rig)
        servoj = rig.fakes[0].snapshot().servoj_total
        notices.release.set()
        answer = a.wait_motion(motion_id, "refused", 3.0)
    assert answer["code"] == "not_lock_holder", answer
    assert [m["status"] for m in a.motion_states(motion_id)] == ["refused"]
    settle_s(0.3)
    assert rig.fakes[0].snapshot().servoj_total == servoj
    before.check_unchanged(rig)
    assert b.holds()
    assert a.client_id not in json.dumps(b.snapshot())
    assert a.client_id not in watcher.everything()
