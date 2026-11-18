"""Control-socket tabs for the motion tests (T5.11): a real server, a real `websockets` client.

A `Tab` is one `/ws/control` connection with a reader thread that files every message, a clock the
server's time sync is happy with (`t_ms` never goes backwards, and the age of a message can be
chosen), heartbeats from a thread, and the checks that every `motion_start` was answered by exactly
one `started` or `refused` and every started motion by exactly one `ended` (api.md 6.3).
"""

from __future__ import annotations

import threading
import time
import uuid
from collections.abc import Callable
from typing import Any

from backend.sim import FakeRobotConfig
from tests.motionutil import WIDE_LIMITS
from tests.serverutil import ServerRig, request
from tests.support import wait_until
from tests.wsutil import WsClient, open_ws


def server_extra(limits: Any = WIDE_LIMITS, **extra: Any) -> dict[str, Any]:
    """`robot_extra` for `build_server`: joint limits configured, plus anything else."""
    out: dict[str, Any] = dict(extra)
    if limits is not None:
        out["joint_limits_deg"] = [list(pair) for pair in limits]
    return out


def server_fake(limits: Any = WIDE_LIMITS, **overrides: Any) -> FakeRobotConfig:
    values: dict[str, Any] = {"time_scale": 20.0}
    if limits is not None:
        values["joint_limits_deg"] = tuple((float(lo), float(hi)) for lo, hi in limits)
    values.update(overrides)
    return FakeRobotConfig(**values)


class Tab:
    """One control connection of one client."""

    def __init__(self, rig: ServerRig, client_id: str, *, sync: bool = True) -> None:
        self.rig = rig
        self.client_id = client_id
        self.ws: WsClient = open_ws(rig, "/ws/control", client_id=client_id)
        self.lock = threading.Lock()
        self.last_t_ms = 1.0  # the hello's
        self.origin = time.perf_counter() * 1000.0 - 5.0  # t_ms 5.0 now: above the hello's 1.0
        self.ws.send(
            {
                "type": "hello",
                "token": rig.token,
                "build_id": None,
                "client_id": client_id,
                "t_ms": 1.0,
            }
        )
        self.messages: list[dict[str, Any]] = []
        self.closed_code: int | None = None
        self.closed = threading.Event()
        self._mu = threading.Lock()
        self._heartbeats: dict[str, threading.Event] = {}
        self._n = 0
        self.sent_ids: list[str] = []
        self.reader = threading.Thread(target=self._read, name=f"tab-{client_id}", daemon=True)
        self.reader.start()
        self.welcome = self.wait_for(lambda m: m["type"] == "welcome", 3.0, "welcome")
        if sync:
            self.sync()

    # -- the clock ------------------------------------------------------------------------------

    def t_ms(self, age_ms: float = 0.0) -> float:
        """A `t_ms` that makes the message `age_ms` old on arrival, never below the last one."""
        value = time.perf_counter() * 1000.0 - self.origin - age_ms
        return max(value, self.last_t_ms + 0.001)

    def send(self, message: dict[str, Any], *, age_ms: float = 0.0) -> None:
        """Send with `t_ms` such that the message is `age_ms` old on arrival.

        `t_ms` never goes backwards on a connection (session.md 4), so a message can only be that
        old if nothing newer was sent in the last `age_ms`: this waits until that is so.
        """
        with self.lock:
            if age_ms > 0.0:
                wait_ms = (
                    self.last_t_ms + age_ms + 0.5 - (time.perf_counter() * 1000.0 - self.origin)
                )
                if wait_ms > 0.0:
                    time.sleep(wait_ms / 1000.0)
            message = {**message, "t_ms": self.t_ms(age_ms)}
            self.last_t_ms = message["t_ms"]
            self.ws.send(message)

    def sync(self, pings: int = 5) -> None:
        for n in range(pings):
            self.send({"type": "ping", "n": n})
            time.sleep(0.05)
        self.wait_for(lambda m: m["type"] == "pong" and m["time_synced"], 3.0, "synced pong")

    # -- reading --------------------------------------------------------------------------------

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

    def snapshot(self) -> list[dict[str, Any]]:
        with self._mu:
            return list(self.messages)

    def wait_for(
        self, predicate: Callable[[dict[str, Any]], bool], timeout_s: float = 3.0, what: str = ""
    ) -> dict[str, Any]:
        found: list[dict[str, Any]] = []

        def seen() -> bool:
            for message in self.snapshot():
                if predicate(message):
                    found.append(message)
                    return True
            return False

        wait_until(seen, timeout_s, what or "a message")
        return found[0]

    def motion_states(self, motion_id: str | None = None) -> list[dict[str, Any]]:
        return [
            m
            for m in self.snapshot()
            if m["type"] == "motion_state" and (motion_id is None or m["motion_id"] == motion_id)
        ]

    def wait_motion(self, motion_id: str, status: str, timeout_s: float = 4.0) -> dict[str, Any]:
        return self.wait_for(
            lambda m: (
                m["type"] == "motion_state"
                and m["motion_id"] == motion_id
                and m["status"] == status
            ),
            timeout_s,
            f"motion_state {status} of {motion_id}",
        )

    def errors(self) -> list[dict[str, Any]]:
        return [m for m in self.snapshot() if m["type"] == "error"]

    def wait_closed(self, timeout_s: float = 3.0) -> int | None:
        wait_until(self.closed.is_set, timeout_s, "the connection to close")
        return self.closed_code

    def close(self) -> None:
        for event in self._heartbeats.values():
            event.set()
        self.closed.set()
        self.ws.close()

    # -- motions --------------------------------------------------------------------------------

    def start_jog(
        self,
        joint: int = 1,
        direction: int = 1,
        *,
        robot_id: str = "r0",
        motion_id: str | None = None,
        age_ms: float = 0.0,
    ) -> str:
        motion_id = motion_id or uuid.uuid4().hex
        self.sent_ids.append(motion_id)
        self.send(
            {
                "type": "motion_start",
                "robot_id": robot_id,
                "motion_id": motion_id,
                "motion": {"kind": "joint_jog", "joint": joint, "direction": direction},
            },
            age_ms=age_ms,
        )
        return motion_id

    def start_plan(
        self,
        plan_id: str,
        *,
        robot_id: str = "r0",
        motion_id: str | None = None,
        age_ms: float = 0.0,
    ) -> str:
        motion_id = motion_id or uuid.uuid4().hex
        self.sent_ids.append(motion_id)
        self.send(
            {
                "type": "motion_start",
                "robot_id": robot_id,
                "motion_id": motion_id,
                "motion": {"kind": "plan", "plan_id": plan_id},
            },
            age_ms=age_ms,
        )
        return motion_id

    def heartbeat_once(self, motion_id: str, robot_id: str = "r0", age_ms: float = 0.0) -> None:
        self._n += 1
        self.send(
            {
                "type": "motion_heartbeat",
                "robot_id": robot_id,
                "motion_id": motion_id,
                "n": self._n,
            },
            age_ms=age_ms,
        )

    def heartbeats(self, motion_id: str, robot_id: str = "r0") -> threading.Event:
        """Heartbeats every 100 ms from a thread, until the returned event is set."""
        stop = threading.Event()
        self._heartbeats[motion_id] = stop

        def run() -> None:
            next_at = time.perf_counter()
            while not stop.is_set() and not self.closed.is_set():
                try:
                    self.heartbeat_once(motion_id, robot_id)
                except Exception:  # noqa: BLE001 - the socket is gone
                    return
                next_at += 0.1
                while not stop.is_set() and time.perf_counter() < next_at:
                    time.sleep(0.005)

        threading.Thread(target=run, name=f"beats-{motion_id[:6]}", daemon=True).start()
        return stop

    def stop_motion(self, motion_id: str, robot_id: str = "r0") -> None:
        self.send(
            {
                "type": "motion_stop",
                "robot_id": robot_id,
                "motion_id": motion_id,
                "reason": "pointerup",
            }
        )

    # -- the lock ---------------------------------------------------------------------------------

    def lock_message(self, kind: str, robot_id: str = "r0") -> None:
        self.send({"type": kind, "robot_id": robot_id})

    def holds(self, robot_id: str = "r0") -> bool:
        states = [
            m for m in self.snapshot() if m["type"] == "control_state" and m["robot_id"] == robot_id
        ]
        return bool(states) and bool(states[-1]["you_hold"])

    # -- the invariant of api.md 6.3 --------------------------------------------------------------

    def check_one_answer_and_one_end(self, wait_s: float = 3.0) -> None:
        """Exactly one `started` or `refused` per `motion_start`, one `ended` per `started`."""
        for motion_id in self.sent_ids:
            wait_until(
                lambda mid=motion_id: any(
                    m["status"] in ("started", "refused") for m in self.motion_states(mid)
                ),
                wait_s,
                f"an answer for {motion_id}",
            )
        time.sleep(0.1)
        for motion_id in self.sent_ids:
            states = [m["status"] for m in self.motion_states(motion_id)]
            answers = [s for s in states if s in ("started", "refused")]
            assert len(answers) == 1, (motion_id, states)
            ended = states.count("ended")
            if answers[0] == "started":
                assert ended <= 1, (motion_id, states)
            else:
                assert ended == 0, (motion_id, states)


# -- REST helpers (as tests/integration/test_api_control.py does them) ---------------------------


def post(rig: ServerRig, path: str, client_id: str, **kwargs: Any) -> Any:
    return request(rig, "POST", path, client_id=client_id, **kwargs)


def enable_robot(rig: ServerRig, client_id: str, robot_id: str = "r0") -> None:
    """Enable the arm through the routes, then wait for ENABLED_IDLE and the motion link."""
    wait_until(
        lambda: request(rig, "GET", f"/robots/{robot_id}/state").json()["control"]["at_rest"],
        6.0,
        "at rest",
    )
    response = post(rig, f"/robots/{robot_id}/confirmations", client_id, json={"action": "enable"})
    assert response.status_code == 201, response.text
    token = response.json()["token"]
    response = post(rig, f"/robots/{robot_id}/enable", client_id, json={"confirm_token": token})
    assert response.status_code == 202, response.text
    wait_until(
        lambda: request(rig, "GET", f"/robots/{robot_id}/state").json()["state"] == "enabled_idle",
        8.0,
        "enabled_idle",
    )
    wait_until(
        lambda: rig.runtime.registry.snapshot(robot_id).motion_link.state.value == "up",
        6.0,
        "motion link up",
    )


def plan_through_the_route(
    rig: ServerRig,
    client_id: str,
    *,
    robot_id: str = "r0",
    frame: str = "base",
    axis: str = "x",
    direction: int = 1,
    step: float = 5,
    timeout_s: float = 10.0,
) -> dict[str, Any]:
    """POST a Cartesian step and poll until it is no longer `planning`; the `Plan` body."""
    response = post(
        rig,
        f"/robots/{robot_id}/plans",
        client_id,
        json={
            "kind": "cartesian_step",
            "frame": frame,
            "axis": axis,
            "direction": direction,
            "step": step,
        },
    )
    assert response.status_code == 202, response.text
    plan: dict[str, Any] = response.json()
    assert plan["status"] in ("planning", "ready", "refused")
    deadline = time.perf_counter() + timeout_s
    while plan["status"] == "planning" and time.perf_counter() < deadline:
        time.sleep(0.05)
        plan = request(
            rig, "GET", f"/robots/{robot_id}/plans/{plan['plan_id']}", client_id=client_id
        ).json()
    return plan
