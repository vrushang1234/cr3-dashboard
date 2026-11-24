"""S1's session: two Python clients driving two fake robots through the cycle of M7 8.2, a sampler
reading the server from outside, and the judging of the 25 criteria.

Differences from the task file's text, each reported in the run's notes and in the T7.8 report:

* The page (headless Chromium, `pageprobe.py`) is a viewer with the telemetry and Plots open; the
  page does not hold control or press buttons. Both robots are driven by Python clients (the one
  called "page" holds `cr3`, the "other" holds `cr3b`).
* The fake robot's control line gives no arrival times (`received` drops `time_ns`), so the ServoJ
  arrival intervals of criteria 9 to 12 are read from `snapshot` (`servoj_total`,
  `last_servoj_ns`, the fake's own clock) at about 100 Hz while a jog runs. An interval is used
  only when two consecutive arrivals were both seen.
* The idle point (criteria 3, 4, 5, 7, 19) needs the whole server quiet, so the two clients meet
  at it: the later one's step 9 ends the idle point, then the second client waits half a cycle
  before starting its cycle again. A pair of cycles therefore takes about 1.5 cycles of one
  robot.
"""

# ruff: noqa: PLC0415, ARG002, SIM105
from __future__ import annotations

import itertools
import json
import os
import threading
import time
import uuid
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import httpx
from websockets.exceptions import ConnectionClosed
from websockets.sync.client import connect

from tests.soak.pageprobe import PageProbe
from tests.soakutil import (
    NO_KEEPALIVE,
    Collector,
    Result,
    ServerProcess,
    Sim,
    SoakParams,
    dir_stats,
    judge_s1,
    proc_figures,
    socket_table,
)


class StepFailed(Exception):
    """A step of the script did not go as the script expects (recorded, the cycle goes on)."""


# -- one client: REST and the control socket ----------------------------------------------------


class Client:
    def __init__(self, server: ServerProcess, client_id: str) -> None:
        self.server = server
        self.client_id = client_id
        self.http = httpx.Client(
            base_url=f"{server.base}/api/v1",
            headers={
                "X-CR3-Token": server.token,
                "X-CR3-Client": client_id,
                "Host": f"127.0.0.1:{server.port}",
            },
            timeout=15.0,
            limits=NO_KEEPALIVE,
        )
        self.mu = threading.Lock()
        self.messages: list[dict[str, Any]] = []
        self.you_hold: dict[str, bool] = {}
        self.active: dict[str, str] = {}  # motion_id -> robot_id (heartbeats go out for these)
        self.report_selftest = False
        self.closed = threading.Event()
        self._origin = time.perf_counter() * 1000.0
        self._last_t = 1.0
        self._n = 0
        self.ws: Any = None
        self._ticker: threading.Thread | None = None
        self.open()

    # -- the control socket ----------------------------------------------------------------------

    def open(self) -> None:
        self.closed.clear()
        self.you_hold = {}
        self.ws = connect(
            f"ws://127.0.0.1:{self.server.port}/ws/control",
            origin=f"http://127.0.0.1:{self.server.port}",
            open_timeout=5.0,
            close_timeout=2.0,
            max_size=None,
            legacy=True,
        )
        self._send_raw(
            {
                "type": "hello",
                "token": self.server.token,
                "build_id": None,
                "client_id": self.client_id,
                "t_ms": 1.0,
            }
        )
        self._last_t = 1.0
        self._origin = time.perf_counter() * 1000.0 - 5.0
        threading.Thread(target=self._read, args=(self.ws,), daemon=True).start()
        self.wait_message(lambda m: m["type"] == "welcome", 5.0)
        for n in range(5):
            self.send({"type": "ping", "n": n})
            time.sleep(0.05)
        self.wait_message(lambda m: m["type"] == "pong" and m.get("time_synced"), 5.0)
        self._ticker = threading.Thread(target=self._tick, args=(self.ws,), daemon=True)
        self._ticker.start()

    def _read(self, ws: Any) -> None:
        try:
            for raw in ws:
                message = json.loads(raw)
                with self.mu:
                    if message.get("type") == "control_state" and ws is self.ws:
                        self.you_hold[message["robot_id"]] = bool(message["you_hold"])
                    self.messages.append(message)
                    if len(self.messages) > 4000:
                        del self.messages[:2000]
        except Exception:  # noqa: BLE001 - closed
            pass
        if ws is self.ws:
            self.closed.set()

    def _send_raw(self, message: dict[str, Any]) -> None:
        try:
            self.ws.send(json.dumps(message))
        except ConnectionClosed as exc:
            raise StepFailed("the control socket is closed") from exc

    def send(self, message: dict[str, Any]) -> None:
        with self.mu:
            t = max(time.perf_counter() * 1000.0 - self._origin, self._last_t + 0.001)
            self._last_t = t
        self._send_raw({**message, "t_ms": t})

    def _tick(self, ws: Any) -> None:
        nxt = time.perf_counter()
        beat = 0
        while ws is self.ws and not self.closed.is_set():
            nxt += 0.1
            beat += 1
            try:
                for motion_id, robot_id in list(self.active.items()):
                    self._n += 1
                    self.send(
                        {
                            "type": "motion_heartbeat",
                            "robot_id": robot_id,
                            "motion_id": motion_id,
                            "n": self._n,
                        }
                    )
                if beat % 10 == 0 or self.report_selftest:  # every 100 ms during a self-test
                    self.send({"type": "ping", "n": 100 + beat})
                if beat % 10 == 0 and self.report_selftest:
                    self.send(
                        {
                            "type": "selftest_report",
                            "document_visible": True,
                            "plots_visible": True,
                            "viewer_visible": True,
                        }
                    )
            except Exception:  # noqa: BLE001 - closed
                return
            while time.perf_counter() < nxt:
                time.sleep(0.005)

    def wait_message(self, predicate: Any, timeout_s: float, since: int = 0) -> dict[str, Any]:
        deadline = time.perf_counter() + timeout_s
        seen = since
        while time.perf_counter() < deadline:
            with self.mu:
                chunk = self.messages[seen:]
                seen = len(self.messages) if seen < len(self.messages) else seen
            for message in chunk:
                if predicate(message):
                    return message
            time.sleep(0.01)
        raise StepFailed("timed out waiting for a message")

    def mark(self) -> int:
        with self.mu:
            return len(self.messages)

    def close_socket(self) -> None:
        self.closed.set()
        try:
            self.ws.close()
        except Exception:  # noqa: BLE001
            pass

    # -- the lock --------------------------------------------------------------------------------

    def holds(self, robot: str) -> bool:
        return bool(self.you_hold.get(robot, False))

    def lock(self, robot: str, take_over: bool = False) -> None:
        if self.holds(robot):
            return
        self.send({"type": "take_over" if take_over else "lock_request", "robot_id": robot})
        try:
            self.until(lambda: self.holds(robot), 3.0, f"{self.client_id} holds {robot}")
        except StepFailed:
            if take_over:
                raise
            self.send({"type": "take_over", "robot_id": robot})
            self.until(lambda: self.holds(robot), 5.0, f"{self.client_id} holds {robot}")

    # -- REST ------------------------------------------------------------------------------------

    def state(self, robot: str) -> dict[str, Any]:
        response = self.http.get(f"/robots/{robot}/state")
        response.raise_for_status()
        body: dict[str, Any] = response.json()
        return body

    def post(self, url: str, /, expect: tuple[int, ...] = (200, 201, 202), **body: Any) -> Any:
        path = url
        response = self.http.post(path, json=body) if body else self.http.post(path)
        if response.status_code not in expect:
            raise StepFailed(f"POST {path} -> {response.status_code} {response.text[:200]}")
        return response.json() if response.content else None

    def until(self, predicate: Any, timeout_s: float, what: str) -> None:
        deadline = time.perf_counter() + timeout_s
        while time.perf_counter() < deadline:
            try:
                if predicate():
                    return
            except httpx.HTTPError, KeyError:
                pass
            time.sleep(0.05)
        raise StepFailed(f"timed out: {what}")

    def wait_state(self, robot: str, names: tuple[str, ...], timeout_s: float = 10.0) -> None:
        self.until(lambda: self.state(robot)["state"] in names, timeout_s, f"{robot} in {names}")

    def confirm(self, robot: str, action: str) -> str:
        return str(self.post(f"/robots/{robot}/confirmations", action=action)["token"])

    # -- operations ------------------------------------------------------------------------------

    def enable(self, robot: str) -> None:
        self.wait_state(robot, ("disabled", "enabled_unclaimed", "enabled_idle"), 10.0)
        if self.state(robot)["state"] == "enabled_idle":
            self.until(
                lambda: self.state(robot)["motion_link"]["state"] == "up", 8.0, "motion link"
            )
            return
        self.until(lambda: self.state(robot)["control"]["at_rest"], 10.0, f"{robot} at rest")
        token = self.confirm(robot, "enable")
        self.post(f"/robots/{robot}/enable", confirm_token=token)
        self.wait_state(robot, ("enabled_idle",), 15.0)
        self.until(lambda: self.state(robot)["motion_link"]["state"] == "up", 8.0, "motion link")

    def disable(self, robot: str) -> None:
        self.post(f"/robots/{robot}/disable")
        self.wait_state(robot, ("disabled", "powered_off"), 10.0)

    def recover(self, robot: str, within_s: float = 30.0) -> float:
        """The operator's actions from any state until `enabled_idle`; the seconds it took."""
        began = time.perf_counter()
        while time.perf_counter() - began < within_s:
            s = self.state(robot)
            name = s["state"]
            if name == "enabled_idle":
                return time.perf_counter() - began
            try:
                if s["control"]["operation"] is not None:
                    pass
                elif name == "drag":
                    self.post(f"/robots/{robot}/drag/stop", expect=(200, 202, 409))
                elif s["control"]["stop"]["latched"]:
                    self.post(f"/robots/{robot}/clear-stop", expect=(200, 202, 409))
                elif name == "error" or s["alarms"]["items"]:
                    self.post(f"/robots/{robot}/clear-errors", expect=(200, 202, 409))
                elif name == "powered_off":
                    self.post(f"/robots/{robot}/power-on", expect=(200, 202, 409))
                elif name in ("disabled", "enabled_unclaimed"):
                    if not self.holds(robot):
                        self.lock(robot, take_over=True)
                    self.enable(robot)
                elif name == "external_control":
                    self.post(
                        f"/robots/{robot}/external-control/acknowledge", expect=(200, 202, 409)
                    )
            except StepFailed, httpx.HTTPError:
                pass
            time.sleep(0.25)
        raise StepFailed(f"{robot} not enabled_idle within {within_s} s")

    # -- motions ---------------------------------------------------------------------------------

    def start_motion(self, robot: str, motion: dict[str, Any]) -> str:
        motion_id = uuid.uuid4().hex
        mark = self.mark()
        self.send(
            {"type": "motion_start", "robot_id": robot, "motion_id": motion_id, "motion": motion}
        )
        reply = self.wait_message(
            lambda m: (
                m["type"] == "motion_state"
                and m["motion_id"] == motion_id
                and m["status"] in ("started", "refused", "ended")
            ),
            3.0,
            mark,
        )
        if reply["status"] == "refused":
            raise StepFailed(f"motion refused: {reply.get('code')} {reply.get('message')}")
        self.active[motion_id] = robot
        return motion_id

    def end_motion(self, motion_id: str, robot: str, reason: str = "pointerup") -> dict[str, Any]:
        mark = self.mark()
        self.send(
            {"type": "motion_stop", "robot_id": robot, "motion_id": motion_id, "reason": reason}
        )
        try:
            return self.wait_message(
                lambda m: (
                    m["type"] == "motion_state"
                    and m["motion_id"] == motion_id
                    and m["status"] == "ended"
                ),
                4.0,
                mark - 200 if mark > 200 else 0,
            )
        finally:
            self.active.pop(motion_id, None)

    def wait_ended(self, motion_id: str, timeout_s: float) -> dict[str, Any]:
        try:
            return self.wait_message(
                lambda m: (
                    m["type"] == "motion_state"
                    and m["motion_id"] == motion_id
                    and m["status"] == "ended"
                ),
                timeout_s,
                0,
            )
        finally:
            self.active.pop(motion_id, None)

    def rest(self, robot: str, timeout_s: float = 20.0) -> None:
        self.until(lambda: self.state(robot)["control"]["at_rest"], timeout_s, f"{robot} at rest")

    def plan(self, robot: str, request: dict[str, Any], timeout_s: float = 10.0) -> str:
        self.rest(robot)
        plan = self.post(f"/robots/{robot}/plans", **request)
        deadline = time.perf_counter() + timeout_s
        while plan["status"] == "planning" and time.perf_counter() < deadline:
            time.sleep(0.05)
            plan = self.http.get(f"/robots/{robot}/plans/{plan['plan_id']}").json()
        if plan["status"] != "ready":
            raise StepFailed(
                f"plan {request.get('kind')} is {plan['status']}: {plan.get('refusal')}"
            )
        return str(plan["plan_id"])

    def run_plan(self, robot: str, plan_id: str, timeout_s: float = 30.0) -> str | None:
        motion_id = self.start_motion(robot, {"kind": "plan", "plan_id": plan_id})
        ended = self.wait_ended(motion_id, timeout_s)
        reason = ended.get("end_reason")
        return None if reason is None else str(reason)

    def recover_to(self, robot: str, names: tuple[str, ...]) -> None:
        """Recover, then (when the robot is not already in one of `names`) leave it as it is."""
        if self.state(robot)["state"] not in names:
            self.recover(robot)

    def close(self) -> None:
        self.close_socket()
        self.http.close()


class TelemetryClient:
    """A `/ws/telemetry` subscriber of the plots, for the whole run, that reads and drops what it
    is sent. A timing self-test is valid only with one (`core.md` 13: "a telemetry client was
    subscribed to plots throughout"); the headless page's own plots are below its fold."""

    def __init__(self, server: ServerProcess) -> None:
        self.ws = connect(
            f"ws://127.0.0.1:{server.port}/ws/telemetry",
            origin=f"http://127.0.0.1:{server.port}",
            open_timeout=5.0,
            close_timeout=2.0,
            max_size=None,
            legacy=True,
        )
        self.ws.send(
            json.dumps(
                {
                    "type": "hello",
                    "token": server.token,
                    "build_id": None,
                    "client_id": "soak-plots",
                    "robots": None,
                    "plots": True,
                    "instance_id": None,
                    "last_event_seq": None,
                }
            )
        )
        self.messages = 0
        threading.Thread(target=self._drain, daemon=True, name="soak-plots").start()

    def _drain(self) -> None:
        try:
            for _ in self.ws:
                self.messages += 1
        except Exception:  # noqa: BLE001 - closed
            pass

    def close(self) -> None:
        try:
            self.ws.close()
        except Exception:  # noqa: BLE001
            pass


# -- reading ServoJ arrivals from the fake's snapshot -------------------------------------------


class ArrivalPoller:
    """The arrival times of one fake robot's ServoJ commands during a jog.

    Read from the fake robot's own record of what arrived (the control line's ``received`` reply,
    each entry with ``time_ns``, the fake's ``perf_counter_ns()`` when the command was complete):
    nothing is polled while the jog runs, so the harness puts no load on the server. The name is
    kept from the first version, which polled ``snapshot`` at 100 Hz.
    """

    def __init__(self, server: ServerProcess, robot: str) -> None:
        self.sim = Sim(server)
        self.robot = robot

    def start(self) -> None:
        self.sim.call(self.robot, "clear_received")

    def stop(self) -> list[int]:
        """The arrival times (ns) of every ServoJ since `start`, in order."""
        try:
            entries = self.sim.call(self.robot, "received")
        except Exception:  # noqa: BLE001 - nothing read: no intervals, nothing else
            return []
        return sorted(
            e["time_ns"] for e in entries if e["port"] == "motion" and e["name"] == "servoj"
        )

    @staticmethod
    def intervals(times: list[int]) -> tuple[list[float], dict[str, Any]]:
        """Intervals (ms) between consecutive arrivals, and the jog's n and first-to-last time."""
        out = [(b - a) / 1e6 for a, b in itertools.pairwise(times)]
        info: dict[str, Any] = {"n": len(times)}
        if len(times) >= 2:
            info["duration_ms"] = (times[-1] - times[0]) / 1e6
        return out, info


# -- the run ------------------------------------------------------------------------------------

DISTURBANCES = (
    "dashboard_dropped",
    "feedback_dropped",
    "motion_dropped_in_jog",
    "feedback_silent_in_jog",
    "alarm",
    "estop",
    "not_in_tcp_mode",
    "gripper_silent",
    "arm_held_back",
    "take_over",
    "control_closed_in_jog",
    "page_reloaded",
)
# the ones that drop or silence a link (criterion 15)
DROPS_LINK = {
    "dashboard_dropped",
    "feedback_dropped",
    "motion_dropped_in_jog",
    "feedback_silent_in_jog",
    "estop",
    "not_in_tcp_mode",
}


@dataclass
class Session:
    server: ServerProcess
    params: SoakParams
    result: Result
    deadline_s: float
    page: PageProbe | None = None
    col: Collector = field(default_factory=Collector)
    t0: float = field(default_factory=time.perf_counter)
    stop: threading.Event = field(default_factory=threading.Event)
    errors: list[str] = field(default_factory=list)
    unasked: list[str] = field(default_factory=list)
    expect_fault: dict[str, bool] = field(default_factory=dict)
    idle_masters: list[int] = field(default_factory=list)
    servo_in_drag: int = 0
    cycle_no: dict[str, int] = field(default_factory=dict)
    disturbance_no: int = 0
    gripper_ready: dict[str, bool] = field(default_factory=dict)
    parked: dict[str, threading.Event] = field(
        default_factory=lambda: {"cr3": threading.Event(), "cr3b": threading.Event()}
    )
    a_step4_done: threading.Event = field(default_factory=threading.Event)
    rss_trail: list[tuple[float, float]] = field(default_factory=list)
    stopped_by_stop: dict[str, bool] = field(default_factory=dict)
    quiet: threading.Event = field(default_factory=threading.Event)

    def now(self) -> float:
        return time.perf_counter() - self.t0

    def scaled(self, seconds: float) -> float:
        return seconds * self.params.cycle_scale

    def wait_event(self, event: threading.Event, timeout_s: float) -> bool:
        end = time.perf_counter() + timeout_s
        while time.perf_counter() < end and not self.stop.is_set():
            if event.is_set():
                return True
            time.sleep(0.05)
        return event.is_set()

    def hold(self, seconds: float) -> None:
        end = time.perf_counter() + seconds
        while time.perf_counter() < end and not self.stop.is_set():
            time.sleep(0.02)

    # -- steps -----------------------------------------------------------------------------------

    def jog(
        self,
        client: Client,
        robot: str,
        joint: int,
        direction: int,
        seconds: float,
        poller: ArrivalPoller,
        disturbed: bool = False,
        during: Any = None,
    ) -> None:
        client.rest(robot)
        poller.start()
        try:
            motion_id = client.start_motion(
                robot, {"kind": "joint_jog", "joint": joint, "direction": direction}
            )
        except StepFailed:
            poller.stop()
            raise
        began = time.perf_counter()
        try:
            if during is not None:
                during()
            self.hold(max(seconds - (time.perf_counter() - began), 0.0))
            try:
                client.end_motion(motion_id, robot)
            except StepFailed:
                pass
        except BaseException:
            poller.stop()
            raise
        time.sleep(0.15)
        obs = poller.stop()
        intervals, info = ArrivalPoller.intervals(obs)
        t = self.now()
        with self.col.lock:
            bucket = self.col.arrivals.setdefault(robot, [])
            bucket.extend({"t_s": t, "interval_ms": iv, "disturbed": disturbed} for iv in intervals)
            if info.get("duration_ms") is not None and not disturbed:
                self.col.jogs.append({"robot": robot, "t_s": t, "disturbed": False, **info})

    def step1(self, c: Client, r: str, p: ArrivalPoller) -> None:
        c.lock(r)
        c.enable(r)
        for joint in range(1, 7):
            for direction in (1, -1):
                self.jog(c, r, joint, direction, self.scaled(5.0), p)
        self.jog(c, r, 6, -1, self.scaled(40.0), p)
        self.jog(c, r, 6, 1, self.scaled(40.0) / 2.0, p)

    def step2(self, c: Client, r: str) -> None:
        for frame in ("base", "tool"):
            for axis, step in (("x", 5), ("y", 5), ("z", 5)):
                direction = 1 if self.cycle_no.get(r, 0) % 2 == 0 else -1
                plan_id = c.plan(
                    r,
                    {
                        "kind": "cartesian_step",
                        "frame": frame,
                        "axis": axis,
                        "direction": direction,
                        "step": step,
                    },
                )
                c.run_plan(r, plan_id)

    def step3(self, c: Client, r: str) -> None:
        names = [f"s{self.cycle_no.get(r, 0)}a", f"s{self.cycle_no.get(r, 0)}b"]
        ids: list[str] = []
        c.rest(r)
        ids.append(c.post(f"/robots/{r}/points", name=names[0])["point_id"])
        plan_id = c.plan(
            r, {"kind": "cartesian_step", "frame": "base", "axis": "x", "direction": 1, "step": 10}
        )
        c.run_plan(r, plan_id)
        c.rest(r)
        ids.append(c.post(f"/robots/{r}/points", name=names[1])["point_id"])
        try:
            for path in ("joint", "linear"):
                for point in (ids[0], ids[1]):
                    pid = c.plan(r, {"kind": "goto_point", "point_id": point, "path": path})
                    c.run_plan(r, pid)
            # one go-to released half way and continued
            pid = c.plan(r, {"kind": "goto_point", "point_id": ids[0], "path": "joint"})
            motion_id = c.start_motion(r, {"kind": "plan", "plan_id": pid})
            self.hold(1.0)
            c.end_motion(motion_id, r)
            pid = c.plan(r, {"kind": "goto_point", "point_id": ids[0], "path": "joint"})
            c.run_plan(r, pid)
        finally:
            for point in ids:
                c.http.delete(f"/robots/{r}/points/{point}")

    def step4(self, c: Client, r: str, p: ArrivalPoller) -> None:
        # Stop stops every robot (api.md 1), so it is pressed only while the other robot is parked
        # (disabled, between its cycles): `cr3` first in a pair of cycles, `cr3b` once `cr3` has
        # ended its cycle and waits at the idle point.
        if not self.wait_event(self.parked["cr3b" if r == "cr3" else "cr3"], 900.0):
            raise StepFailed("the other robot was not parked for the Stop")
        self.expect_fault[r] = True
        try:
            c.rest(r)
            p.start()
            try:
                motion_id = c.start_motion(r, {"kind": "joint_jog", "joint": 1, "direction": 1})
            except StepFailed:
                p.stop()
                raise
            self.hold(1.0)
            # Stop stops every robot (api.md 1): the other robot is latched too, by design, until
            # its own cycle clears it. The monitor does not count that latch as unasked.
            self.stopped_by_stop = {"cr3": True, "cr3b": True}
            c.post("/stop", reason="soak step 4")
            try:
                c.wait_ended(motion_id, 5.0)
            except StepFailed:
                pass
            p.stop()
            c.until(lambda: c.state(r)["control"]["stop"]["latched"], 5.0, "Stop latched")
            # a Stop latches every robot: the other robot's own cycle recovers itself
            c.until(lambda: c.state(r)["control"]["at_rest"], 20.0, f"{r} at rest")
            c.post(f"/robots/{r}/clear-stop", expect=(200, 202))
            c.until(lambda: not c.state(r)["control"]["stop"]["latched"], 10.0, "latch cleared")
        finally:
            self.expect_fault[r] = False
        c.recover(r)

    def step5(self, c: Client, r: str, sim: Sim) -> None:
        token = c.confirm(r, "drag_start")
        c.post(f"/robots/{r}/drag/start", confirm_token=token)
        c.wait_state(r, ("drag",), 10.0)
        before = sim.snapshot(r)
        base = list(before["joints_deg"])
        end = time.perf_counter() + self.scaled(10.0)
        k = 0
        while time.perf_counter() < end and not self.stop.is_set():
            k += 1
            moved = list(base)
            moved[5] = base[5] + 5.0 * ((k % 20) / 20.0)
            sim.call(r, "set_joints", joints_deg=moved)
            time.sleep(0.1)
        after = sim.snapshot(r)
        self.servo_in_drag += max(after["servoj_total"] - before["servoj_total"], 0)
        c.post(f"/robots/{r}/drag/stop")
        c.wait_state(r, ("enabled_idle",), 10.0)
        c.rest(r)
        c.post(f"/robots/{r}/points", name=f"d{self.cycle_no.get(r, 0)}")
        for point in c.http.get(f"/robots/{r}/points").json():
            if point["name"].startswith("d"):
                c.http.delete(f"/robots/{r}/points/{point['point_id']}")

    def connect_gripper(self, c: Client, r: str) -> None:
        """Step 6's Connect gripper, made at the start of the cycle: the route is accepted only with
        the arm disabled or unclaimed (api.md 4), and the arm is disabled between cycles."""
        c.lock(r)
        # The Stop of the other robot's step 4 latched this one too (api.md 1): clear it first.
        if c.state(r)["control"]["stop"]["latched"]:
            c.until(lambda: c.state(r)["control"]["at_rest"], 20.0, f"{r} at rest")
            c.post(f"/robots/{r}/clear-stop", expect=(200, 202, 409))
            c.until(lambda: not c.state(r)["control"]["stop"]["latched"], 10.0, "latch cleared")
        c.recover_to(r, ("disabled", "enabled_unclaimed", "enabled_idle"))
        if self.gripper_ok(c, r):
            return
        if c.state(r)["state"] == "enabled_idle":
            c.disable(r)
        c.post(f"/robots/{r}/end-effector/connect")
        c.until(lambda: self.gripper_ok(c, r), 10.0, "gripper connected")

    def gripper_ok(self, c: Client, r: str) -> bool:
        ee = c.state(r)["end_effector"]
        return bool(ee and ee["comms"] == "ok")

    def step6(self, c: Client, r: str, sim: Sim) -> None:
        sim.call(r, "set_gripper_object", width_permille=None)
        if not self.gripper_ok(c, r):
            raise StepFailed("the gripper is not connected")
        if not c.state(r)["end_effector"]["homed"]:
            token = c.confirm(r, "gripper_home")
            c.post(f"/robots/{r}/end-effector/home", confirm_token=token)
            c.until(lambda: bool(c.state(r)["end_effector"]["homed"]), 20.0, "gripper homed")
        for permille in (1000, 0, 300, 700, 1000):
            c.post(f"/robots/{r}/end-effector/move", opening_permille=permille)
            c.until(
                lambda p=permille: (
                    abs((c.state(r)["end_effector"]["opening_permille"] or 0) - p) < 30
                ),
                10.0,
                f"gripper at {permille}",
            )
        sim.call(r, "set_gripper_object", width_permille=400)
        c.post(f"/robots/{r}/end-effector/move", opening_permille=0)
        c.until(
            lambda: c.state(r)["end_effector"]["grasp"] in ("holding", "at_target"), 10.0, "grasp"
        )
        pid = c.plan(
            r, {"kind": "cartesian_step", "frame": "base", "axis": "z", "direction": 1, "step": 5}
        )
        c.run_plan(r, pid)
        c.post(f"/robots/{r}/end-effector/move", opening_permille=1000)
        c.until(
            lambda: (c.state(r)["end_effector"]["opening_permille"] or 0) > 900, 10.0, "released"
        )
        sim.call(r, "set_gripper_object", width_permille=None)

    def step7(self, c: Client, r: str) -> None:
        cycle = self.cycle_no.get(r, 0)
        every = int(os.environ.get("SOAK_EVERY", "10"))
        selftest_cycle = cycle % every == every - 1 and r == "cr3"
        c.post(f"/robots/{r}/recordings", expect=(200, 201, 409), label=f"soak{cycle}")
        if not selftest_cycle:
            self.hold(self.scaled(60.0))
            c.post(f"/robots/{r}/recordings/stop", expect=(200, 409))
            return
        # A diagnostics export (and the server's own process figures against the outside
        # reading) and a timing self-test. The self-test is valid only with a recording on every
        # robot, a plots subscriber, control pings every 100 ms and the page visible, and it runs
        # 60 s at least (`core.md` 13), whatever the scale of the cycle.
        other = "cr3b" if r == "cr3" else "cr3"
        c.post(f"/robots/{other}/recordings", expect=(200, 201, 409), label=f"soak{cycle}t")
        stored = c.post("/diagnostics", note="soak")
        try:
            compared = compare_procstat(Path(stored["path"]), list(self.rss_trail))
        except Exception as exc:  # noqa: BLE001
            compared = {"error": repr(exc)}
        self.result.extra.setdefault("procstat_vs_outside", []).append(compared)
        c.report_selftest = True
        try:
            c.post("/selftest", duration_s=60.0)
            c.until(lambda: not c.http.get("/selftest").json()["running"], 120.0, "self-test ended")
            latest = c.http.get("/selftest").json()["latest"]
            late = next(
                (k["value"] for k in latest["checks"] if k["name"] == "tick_late_fraction"), None
            )
            with self.col.lock:
                self.col.selftests.append(
                    {"verdict": latest["verdict"], "tick_late_fraction": late}
                )
            self.result.extra.setdefault("selftests_full", []).append(
                {"t_s": round(self.now(), 1), "result": latest}
            )
        finally:
            c.report_selftest = False
            for robot in (r, other):
                c.post(f"/robots/{robot}/recordings/stop", expect=(200, 409))

    def step9(self, c: Client, r: str) -> None:
        c.disable(r)
        self.hold(self.scaled(20.0))

    # -- disturbances ----------------------------------------------------------------------------

    def disturb(
        self, c: Client, other: Client, r: str, name: str, sim: Sim, p: ArrivalPoller
    ) -> None:
        began = self.now()
        record: dict[str, Any] = {
            "robot": r,
            "name": name,
            "t_s": began,
            "t_utc": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
            "drops_link": name in DROPS_LINK,
        }
        self.expect_fault[r] = True
        try:
            c.lock(r)
            c.recover(r)
            hold_jog = name.endswith("in_jog") or name == "arm_held_back"

            def inject() -> None:
                if name == "motion_dropped_in_jog":
                    sim.call(r, "drop_connections", port="motion")
                elif name == "feedback_silent_in_jog":
                    sim.call(r, "set_fault", name="feedback_silent", value=True)
                    time.sleep(0.5)
                    sim.call(r, "set_fault", name="feedback_silent", value=False)
                elif name == "arm_held_back":
                    sim.call(r, "set_fault", name="follower_frozen", value=True)
                    time.sleep(2.0)
                    sim.call(r, "set_fault", name="follower_frozen", value=False)
                elif name == "control_closed_in_jog":
                    c.close_socket()

            if hold_jog:
                self.jog(c, r, 6, 1, 3.0, p, disturbed=True, during=inject)
                if name == "control_closed_in_jog":
                    c.open()
            elif name == "dashboard_dropped":
                sim.call(r, "drop_connections", port="dashboard")
                time.sleep(2.0)
            elif name == "feedback_dropped":
                sim.call(r, "drop_connections", port="feedback")
                time.sleep(2.0)
            elif name == "alarm":
                sim.call(r, "set_alarms", controller=[1], servo={})
                time.sleep(2.0)
                sim.call(r, "set_alarms", controller=[], servo={})
            elif name == "estop":
                sim.call(r, "press_estop")
                time.sleep(2.0)
                sim.call(r, "release_estop")
            elif name == "not_in_tcp_mode":
                sim.call(r, "set_fault", name="tcp_mode", value="close_on_connect")
                sim.call(r, "drop_connections", port="dashboard")
                time.sleep(5.0)
                sim.call(r, "set_fault", name="tcp_mode", value="none")
            elif name == "gripper_silent":
                sim.call(r, "set_fault", name="gripper_silent", value="timeout")
                try:
                    c.post(
                        f"/robots/{r}/end-effector/move",
                        expect=(200, 202, 409, 422),
                        opening_permille=500,
                    )
                except StepFailed:
                    pass
                time.sleep(3.0)
                sim.call(r, "set_fault", name="gripper_silent", value="off")
            elif name == "take_over":
                other.lock(r, take_over=True)
                time.sleep(1.0)
                c.lock(r, take_over=True)
            elif name == "page_reloaded":
                if self.page is not None:
                    self.page.reload()
                time.sleep(2.0)
            record["end_t_s"] = self.now()
            time.sleep(1.0)
            record["state_reached"] = c.state(r)["state"]
            self.stable_faults(c, r)
            if not c.holds(r):
                c.lock(r, take_over=True)
            record["recover_s"] = round(c.recover(r), 2)
            record["recovered"] = True
        except (StepFailed, httpx.HTTPError) as exc:
            record["recovered"] = False
            record["error"] = str(exc)
            record.setdefault("state_reached", "?")
            record.setdefault("end_t_s", self.now())
            self.result.unexpected_event(f"disturbance {r}/{name} failed: {exc}")
        finally:
            self.expect_fault[r] = False
            record["end_t_s"] = max(record.get("end_t_s", began), began)
            with self.col.lock:
                self.col.disturbances.append(record)

    def stable_faults(self, c: Client, r: str) -> None:
        self.gripper_ready[r] = False

    # -- the two cycles --------------------------------------------------------------------------

    def one_cycle(
        self, c: Client, other: Client, r: str, sim: Sim, p: ArrivalPoller, names: tuple[str, ...]
    ) -> None:
        steps = (
            ("connect gripper", lambda: self.connect_gripper(c, r)),
            ("step 1", lambda: self.step1(c, r, p)),
            ("step 2", lambda: self.step2(c, r)),
            ("step 3", lambda: self.step3(c, r)),
            ("step 4", lambda: self.step4(c, r, p)),
            ("step 5", lambda: self.step5(c, r, sim)),
            ("step 6", lambda: self.step6(c, r, sim)),
            ("step 7", lambda: self.step7(c, r)),
        )
        for label, fn in steps:
            if self.stop.is_set():
                return
            try:
                try:
                    fn()
                finally:
                    if label == "step 4" and r == "cr3":
                        self.a_step4_done.set()
            except (StepFailed, httpx.HTTPError, KeyError) as exc:
                self.result.unexpected_event(
                    f"{r} cycle {self.cycle_no.get(r, 0)} {label}: {exc!r}"
                )
                self.expect_fault[r] = True
                try:
                    c.recover(r)
                except StepFailed, httpx.HTTPError:
                    pass
                finally:
                    self.expect_fault[r] = False
        if not self.stop.is_set() and names:
            # `cr3b` starts half way down the list, so that one pass of half the cycles of a
            # robot has drawn every kind of disturbance at least once.
            shift = len(names) // 2 if r == "cr3b" else 0
            self.disturb(c, other, r, names[(self.cycle_no.get(r, 0) + shift) % len(names)], sim, p)
        if not self.stop.is_set():
            try:
                self.step9(c, r)
            except (StepFailed, httpx.HTTPError) as exc:
                self.result.unexpected_event(f"{r} step 9: {exc!r}")

    def run(self, sampler: Sampler) -> None:
        """The two clients, the monitor and the sampler, until the deadline."""
        c_page = Client(self.server, "soak-page")
        c_other = Client(self.server, "soak-other")
        sim_a, sim_b = Sim(self.server), Sim(self.server)
        poll_a, poll_b = ArrivalPoller(self.server, "cr3"), ArrivalPoller(self.server, "cr3b")
        names = self.params.disturbances or DISTURBANCES
        self.parked["cr3b"].set()
        barrier = threading.Barrier(2, timeout=900)
        idle_lock = threading.Lock()

        def worker(
            client: Client, other: Client, robot: str, sim: Sim, poller: ArrivalPoller, delay: bool
        ) -> None:
            try:
                client.lock(robot)
                while not self.stop.is_set() and self.now() < self.deadline_s:
                    if delay:  # `cr3b` starts once `cr3` has pressed its Stop (step 4)
                        self.wait_event(self.a_step4_done, 900.0)
                        self.parked["cr3b"].clear()
                    else:
                        self.a_step4_done.clear()
                        self.parked["cr3"].clear()
                    self.one_cycle(client, other, robot, sim, poller, tuple(names))
                    self.cycle_no[robot] = self.cycle_no.get(robot, 0) + 1
                    self.parked[robot].set()
                    try:
                        barrier.wait()
                    except threading.BrokenBarrierError:
                        return
                    if robot == "cr3":  # both idle: the idle point
                        # Quiet first: the server closes a keep-alive HTTP connection of a client
                        # after 5 s, so the sockets of the idle point are the long-lived ones.
                        self.quiet.set()
                        time.sleep(6.5)
                        with idle_lock:
                            sampler.take(idle=True)
                        self.quiet.clear()
                    try:
                        barrier.wait()
                    except threading.BrokenBarrierError:
                        return
            except Exception as exc:  # noqa: BLE001 - the harness's own failure
                self.errors.append(f"{robot}: {exc!r}")
                self.stop.set()
                barrier.abort()

        threads = [
            threading.Thread(
                target=worker,
                args=(c_page, c_other, "cr3", sim_a, poll_a, False),
                name="page-cycle",
            ),
            threading.Thread(
                target=worker,
                args=(c_other, c_page, "cr3b", sim_b, poll_b, True),
                name="other-cycle",
            ),
        ]
        plots = TelemetryClient(self.server)
        monitor = threading.Thread(target=self.monitor, args=(c_page,), name="monitor", daemon=True)
        monitor.start()
        for t in threads:
            t.start()
        while any(t.is_alive() for t in threads):
            if self.now() >= self.deadline_s:
                self.stop.set()
            sampler.maybe_take()
            time.sleep(0.2)
            if self.stop.is_set():
                barrier.abort()
        for t in threads:
            t.join(60.0)
        plots.close()
        for client in (c_page, c_other):
            client.close()
        for sim in (sim_a, sim_b, poll_a.sim, poll_b.sim):
            sim.close()

    def monitor(self, client: Client) -> None:
        """Once a second: a latch or a fault of a robot nobody asked for is counted."""
        while not self.stop.is_set():
            if self.quiet.is_set():
                time.sleep(0.2)
                continue
            for robot in ("cr3", "cr3b"):
                try:
                    s = client.state(robot)
                except Exception:  # noqa: BLE001
                    continue
                faulty = s["state"] in ("stop_latched", "error", "not_in_tcp_mode", "wrong_robot")
                if not faulty:
                    self.stopped_by_stop[robot] = False
                if faulty and self.stopped_by_stop.get(robot):
                    continue
                if faulty and not any(self.expect_fault.values()):
                    self.unasked.append(f"{robot} {s['state']} at {self.now():.0f} s")
            time.sleep(1.0)


# -- the sampler --------------------------------------------------------------------------------


class Sampler:
    def __init__(self, session: Session) -> None:
        self.s = session
        self.http = httpx.Client(
            base_url=f"{session.server.base}/api/v1",
            headers={
                "X-CR3-Token": session.server.token,
                "X-CR3-Client": "soak-sampler",
                "Host": f"127.0.0.1:{session.server.port}",
            },
            timeout=10.0,
            limits=NO_KEEPALIVE,
        )
        self.sim = Sim(session.server)
        self.next_at = session.params.sample_s
        self.cpu_ns = 0
        self.takes = 0
        self.lock = threading.Lock()
        threading.Thread(target=self._trail, name="rss-trail", daemon=True).start()

    def _trail(self) -> None:
        """The server's resident memory once a second (UTC stamped), to compare the server's own
        process figures with (M7 12.2 criterion 5)."""
        nxt = time.perf_counter()
        while not self.s.stop.is_set():
            mb = proc_figures(self.s.server.pid).get("rss_mb")
            if mb is not None:
                self.s.rss_trail.append((datetime.now(UTC).timestamp(), mb))
                del self.s.rss_trail[:-7200]
            nxt += 1.0
            while time.perf_counter() < nxt and not self.s.stop.is_set():
                time.sleep(0.05)

    def maybe_take(self) -> None:
        if self.s.now() >= self.next_at:
            self.next_at += self.s.params.sample_s
            self.take()

    def take(self, idle: bool = False) -> None:
        with self.lock:
            cpu0 = time.thread_time_ns()
            if "harness" in self.s.params.inject_page:
                raise RuntimeError("injected harness failure")
            sample: dict[str, Any] = {"t_s": round(self.s.now(), 2), "idle": idle}
            sample.update(proc_figures(self.s.server.pid))
            if idle:
                sample["socket_table"] = socket_table(self.s.server.pid, self.s.server.children())
            sample["dirs"] = dir_stats(self.s.server.data_dir)
            health: dict[str, Any] = {}
            fake: dict[str, Any] = {}
            states: dict[str, str] = {}
            for robot in ("cr3", "cr3b"):
                try:
                    st = self.http.get(f"/robots/{robot}/state").json()
                    health[robot] = st["health"]
                    states[robot] = st["state"]
                except Exception:  # noqa: BLE001
                    health[robot] = None
                try:
                    snap = self.sim.snapshot(robot)
                    fake[robot] = {
                        "connections_open": snap["connections_open"],
                        "unmodelled_commands": snap["unmodelled_commands"],
                        "gripper_forbidden_writes": snap["gripper_forbidden_writes"],
                        "masters": sum(1 for m in snap["modbus_masters"] if m),
                        "dragging": snap["dragging"],
                    }
                except Exception:  # noqa: BLE001
                    fake[robot] = {}
            sample["health"] = health
            sample["fake"] = fake
            sample["states"] = states
            if idle and any(st not in ("disabled", "powered_off") for st in states.values()):
                sample["idle"] = idle = False  # the run ended mid-cycle: not an idle point
            if idle:
                self.s.idle_masters.append(
                    max((f.get("masters", 0) for f in fake.values()), default=0)
                )
            cpu_page = 0
            if self.s.page is not None:
                try:
                    sample.update(self.s.page.measure())
                except Exception as exc:  # noqa: BLE001
                    sample["page_error"] = repr(exc)
            self.cpu_ns += time.thread_time_ns() - cpu0 - cpu_page
            self.takes += 1
            sample["sampler_cpu_ms"] = round((time.thread_time_ns() - cpu0) / 1e6, 2)
            self.s.result.samples.append(sample)


# -- the run, finalised -------------------------------------------------------------------------


def scan_log(data_dir: Path, err_text: str, expected: tuple[str, ...]) -> dict[str, Any]:
    bad = 0
    first_lines: list[str] = []
    for path in sorted((data_dir / "logs").glob("server.jsonl*")):
        for line in path.read_text(encoding="utf-8", errors="replace").splitlines():
            try:
                row = json.loads(line)
            except ValueError:
                continue
            if row.get("level") == "ERROR":
                code = (
                    (row.get("data") or {}).get("code")
                    if isinstance(row.get("data"), dict)
                    else None
                )
                if code not in expected:
                    bad += 1
                    first_lines.append(line[:300])
    return {
        "bad_error_lines": bad,
        "tracebacks": err_text.count("Traceback (most recent call last)"),
        "first": first_lines[:5],
    }


def run_s1(
    params: SoakParams,
    work_dir: Path,
    *,
    port: int | None = None,
) -> Result:
    """Run S1 for `params.minutes` and return the judged result (written by the caller)."""
    from tests.soakutil import ui_dir_for

    config = {
        "minutes": params.minutes,
        "warmup_min": params.warmup_min,
        "sample_s": params.sample_s,
        "hour_s": params.hour_s,
        "cycle_scale": params.cycle_scale,
        "inject": params.inject,
        "inject_page": params.inject_page,
        "disturbances": list(params.disturbances),
        "robots": ["cr3 (reserve_stop_connection: true)", "cr3b (false)"],
        "time_scale": 1.0,
    }
    result = Result("S1", config, params.out_dir)
    ui = ui_dir_for(page=params.page, scratch=work_dir)  # raises before any process starts
    server = ServerProcess(work_dir, port=port, inject=params.inject, ui_dir=ui)
    server.start()  # a failed start leaves nothing
    session: Session | None = None
    try:
        session = Session(server, params, result, params.minutes * 60.0)
        if params.page:
            try:
                session.page = PageProbe(f"{server.base}/", params.inject_page)
                time.sleep(3.0)
            except Exception as exc:  # noqa: BLE001
                result.notes.append(f"the page could not be started: {exc!r}")
                session.page = None
        sampler = Sampler(session)
    except BaseException:
        if session is not None and session.page is not None:
            session.page.close()
        server.abort()  # the orderly end first, then a kill by pid, fake robots included
        raise
    try:
        session.t0 = time.perf_counter()
        time.sleep(3.0)  # the feedback rate reads its full value only after a second
        sampler.take()
        session.run(sampler)
    except Exception as exc:  # noqa: BLE001
        session.errors.append(f"run: {exc!r}")
    finally:
        reached = session.now()
        # the final counters of the fakes, then the server is ended the orderly way
        final: dict[str, Any] = {}
        sim = Sim(server)
        for robot in ("cr3", "cr3b"):
            try:
                final[robot] = sim.snapshot(robot)
            except Exception:  # noqa: BLE001
                final[robot] = None
        page_stats: dict[str, Any] = {}
        if session.page is not None:
            session.page.pump(0.3)
            page_stats = {
                "console_errors": len(session.page.console_errors),
                "unasked_reloads": session.page.unasked_reloads(),
            }
            result.extra["console_errors_seen"] = session.page.console_errors[:10]
            session.page.close()
        sim.close()
        sampler.http.close()
        sampler.sim.close()
        server.stop()
    err_text = server.stderr_text()
    log = scan_log(server.data_dir, err_text, params.expected_codes)
    records = list((server.data_dir / "state" / "motion-records").rglob("*.jsonl"))
    backups = [p for p in (server.data_dir / "backups").glob("*") if p.is_dir()]
    run: dict[str, Any] = {
        "reached_s": reached,
        "harness_error": "; ".join(session.errors) or None,
        "unasked_latches": len(session.unasked),
        "other_robot_problems": other_robot_problems(session),
        "unmodelled_commands": [
            f["unmodelled_commands"] for f in final.values() if f and f["unmodelled_commands"]
        ],
        "gripper_forbidden_writes": sum(
            (f or {}).get("gripper_forbidden_writes", 0) for f in final.values()
        ),
        "max_masters_at_idle": max(session.idle_masters, default=None),
        "servoj_while_dragging": session.servo_in_drag,
        "record_file_max_bytes": max((p.stat().st_size for p in records), default=0),
        "backups_max_files": max((len(list(p.iterdir())) for p in backups), default=0),
        **page_stats,
    }
    if any(v is None for v in final.values()):
        run["unmodelled_commands"] = None
    result.criteria = judge_s1(
        result.samples,
        session.col.arrivals,
        session.col.jogs,
        session.col.disturbances,
        session.col.selftests,
        log,
        params,
        run,
    )
    result.disturbances = session.col.disturbances
    result.extra["log"] = log
    result.extra["load_average_at_end"] = (
        list(os.getloadavg()) if hasattr(os, "getloadavg") else None
    )
    result.extra["backlog_rises"] = backlog_rises(result.samples, session.col.disturbances)
    all_iv = sorted(
        (a["interval_ms"], robot, round(a["t_s"], 1))
        for robot, items in session.col.arrivals.items()
        for a in items
        if not a["disturbed"]
    )
    result.extra["servoj_intervals"] = {
        "count": len(all_iv),
        "largest": all_iv[-12:],
        "median_ms": all_iv[len(all_iv) // 2][0] if all_iv else None,
    }
    result.extra["jogs"] = session.col.jogs[:20]
    result.extra["jog_outliers"] = [
        j for j in session.col.jogs if abs(j["duration_ms"] - (j["n"] - 1) * 30.0) > 5.0
    ]
    result.extra["servoj_gaps_over_35_ms"] = [
        [round(a["interval_ms"], 2), robot, round(a["t_s"], 1)]
        for robot, items in session.col.arrivals.items()
        for a in items
        if a["interval_ms"] > 35.0 and not a["disturbed"]
    ]
    result.extra["unasked"] = session.unasked[:20]
    result.extra["cycles"] = dict(session.cycle_no)
    result.extra["sampler_cpu_ms_per_take"] = round(sampler.cpu_ns / 1e6 / max(sampler.takes, 1), 2)
    result.extra["sampler_cpu_share_at_period"] = round(
        sampler.cpu_ns / 1e9 / max(sampler.takes, 1) / params.sample_s, 5
    )
    result.extra["procstat_note"] = "see compare_procstat in tests/soak/session.py"
    return result


def other_robot_problems(session: Session) -> list[str]:
    """Criterion 18: a ServoJ gap above 45 ms of one robot during the other's disturbance, or the
    other robot's own fault or latch (the monitor's `unasked` counts the latter)."""
    problems: list[str] = []
    with session.col.lock:
        disturbances = list(session.col.disturbances)
        arrivals = {k: list(v) for k, v in session.col.arrivals.items()}
    for d in disturbances:
        other = "cr3b" if d["robot"] == "cr3" else "cr3"
        for a in arrivals.get(other, []):
            if (
                d["t_s"] - 1.0 <= a["t_s"] <= d.get("end_t_s", d["t_s"]) + 1.0
                and a["interval_ms"] > 45.0
            ):
                problems.append(
                    f"{other} gap {a['interval_ms']:.1f} ms during {d['robot']}/{d['name']}"
                )
    return problems


def compare_procstat(zip_path: Path, trail: list[tuple[float, float]]) -> dict[str, Any]:
    """M7 12.2 criterion 5: every sample of the server's own ring (``server/process.json`` of a
    diagnostics export, each stamped ``t_utc`` to the second) against the outside reading taken
    within 2 s of it (`trail`: UTC epoch seconds and resident MB, one a second), within 5 %."""
    import zipfile
    from datetime import datetime

    with zipfile.ZipFile(zip_path) as archive:
        try:
            document = json.loads(archive.read("server/process.json"))
        except KeyError:
            return {"present": False}
    rows = []
    for own in document.get("samples") or []:
        if own.get("rss_bytes") is None:
            continue
        at = datetime.strptime(own["t_utc"], "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=UTC).timestamp()
        near = [(abs(t - at), mb) for t, mb in trail if abs(t - at) <= 2.0]
        if not near:
            continue
        dt, outside = min(near)
        own_mb = own["rss_bytes"] / (1024.0 * 1024.0)
        rows.append(
            {
                "t_utc": own["t_utc"],
                "own_mb": round(own_mb, 2),
                "outside_mb": round(outside, 2),
                "dt_s": round(dt, 2),
                "diff": round(abs(own_mb - outside) / outside, 4),
            }
        )
    worst = max((r["diff"] for r in rows), default=None)
    return {
        "present": True,
        "compared": len(rows),
        "worst_diff": worst,
        "within_5_percent": None if worst is None else worst <= 0.05,
        "rows": rows,
    }


def backlog_rises(
    samples: list[dict[str, Any]], disturbances: list[dict[str, Any]]
) -> list[dict[str, Any]]:
    """Every rise of ``backlog_events`` or ``resync_events`` between two samples: robot, the two
    times, the amounts, both robots' states at the later sample, and the nearest disturbance."""
    out: list[dict[str, Any]] = []
    prev: dict[str, tuple[float, dict[str, Any]]] = {}
    for sample in samples:
        for robot, health in (sample.get("health") or {}).items():
            if health is None:
                continue
            if robot in prev:
                t0, h0 = prev[robot]
                rose = {
                    k: health[k] - h0[k]
                    for k in ("backlog_events", "resync_events")
                    if health[k] > h0[k]
                }
                if rose:
                    near = min(
                        disturbances,
                        key=lambda d: abs(d["t_s"] - sample["t_s"]),
                        default=None,
                    )
                    out.append(
                        {
                            "robot": robot,
                            "between_s": [t0, sample["t_s"]],
                            "rose": rose,
                            "states": sample.get("states"),
                            "lag_ms_max_10s": health.get("lag_ms_max_10s"),
                            "nearest_disturbance": None
                            if near is None
                            else [near["robot"], near["name"], near["t_s"], near.get("end_t_s")],
                        }
                    )
            prev[robot] = (sample["t_s"], health)
    return out
