"""Ruling 129(a) (R4B-B1, the blocker): from the shutdown's first act every operator command to
the core is refused `shutting_down` and nothing is sent; `stop` is still accepted and runs; step 4
looks again for drag mode that is ours; an arm left enabled or in drag mode at exit is logged at
ERROR. Also the HTTP side: a `drag/start` whose body is held back across the shutdown request.

A real `ServerRuntime` on fake robots, shut down as `tests/faults/test_shutdown_phase4.py` does
(`tests/shutdownutil.py`), judged by the commands' results, the fake robots' own record of what
arrived and their state at exit, the events and the log. Real time throughout: serial (ruling 82).

How each instant of the sequence is reached (none reaches into the product's private state):

- **before step 2**: from the runtime's step-1 hook (`add_stop_listener`, the public call the
  server uses to stop uvicorn), which the shutdown thread calls after it has told the units to
  refuse commands and before step 2: the commands are submitted from inside the shutdown thread.
- **after step 3's look, before step 4**: r0 is in drag mode of ours and the fake robot holds its
  reply to `StopDrag()` for 0.3 s (`reply_delay_by_command`), so step 3 lasts that long and step
  4 cannot begin; the commands are submitted (from the test thread) when the fake robot has
  received that `StopDrag()`. This is the reviewer's sequence: a `drag_start` reaching the core
  for a robot that step 3 had found not in drag mode.
- **during step 4**: r0's `DisableRobot()` reply is held for 0.5 s; the commands go when the fake
  robot has received it.
- **during step 5**: r2's `ModbusClose` reply is held for 0.2 s (inside the step's 0.3 s); the
  commands go when the fake robot has received it.

Step 4's second look needs drag mode that becomes ours after step 3's snapshot. With the
refusal in place no operator command can do that, so there is no black-box way: the test submits
`drag_start` with origin `server` (a command the refusal lets through, as it must let the
sequence's own) through the unit's public `submit` during the stretched step 3 (ruling 112(d):
the one way to stand for a command that got past the refusal).

Cost (measured): about 15 s in the serial pass (eight tests). T6.28 adds ruling 137(a) through
the runtime (a gripper write queued before the first act, about 3.5 s) and 137(f)(ii) (a jog at
the first act ends by its `motion_stop` or its lost heartbeat, about 3 s), which calls the unit's
`refuse_commands_for_shutdown()` directly for the exact instant (ruling 112(d)).
"""

from __future__ import annotations

import logging
import threading
import time
from collections.abc import Callable, Iterator
from dataclasses import dataclass

import pytest

from backend.core.drivers import Command, CommandResult
from backend.core.state_machine import CommandKind
from tests.conftest import CoreFactory, ServerFactory
from tests.dragutil import DragRig, drag_rig
from tests.heldbody import HeldRequest
from tests.integration.test_api_drag import Clients, at_rest, drag_token, in_drag_mode
from tests.motionutil import WIDE_LIMITS
from tests.serverutil import ServerRig
from tests.shutdownutil import (
    DRAG_FAILED_EXIT_S,
    GRIPPER,
    LIMITS,
    after,
    assert_inside_total,
    commands,
    connect_gripper,
    first,
    hold_object,
    names,
    robot_rigs,
    shut_down,
    timeline,
)
from tests.support import wait_until
from tests.wsmotion import enable_robot, server_extra, server_fake

# What an operator command refused at shutdown must not have caused, on any robot.
FORBIDDEN = frozenset({"startdrag", "enablerobot", "modbuscreate", "setholdregs", "poweron"})
OPERATOR = ("drag_start", "enable", "gripper_connect", "gripper_move", "jog_start", "save_point")
INSTANTS = ("before_step_2", "after_step_3_look", "during_step_4", "during_step_5")


@pytest.fixture
def logs(caplog: pytest.LogCaptureFixture) -> pytest.LogCaptureFixture:
    caplog.set_level(logging.INFO)
    return caplog


@pytest.fixture
def clients() -> Iterator[Clients]:
    opened = Clients()
    yield opened
    opened.close()


@dataclass
class Batch:
    """The commands submitted at one instant, and what the core answered."""

    t_ns: int = 0
    results: dict[str, CommandResult] | None = None
    servoj_before: int = 0


def submit_batch(r1: DragRig, r2: DragRig) -> dict[str, CommandResult]:
    """Every operator command of ruling 129(a), to r1 (enabled at rest) and r2 (disabled, its
    gripper connected and homed, holding an object), then `stop` to r1. Without the refusal the
    first command of each robot is admissible at the start of the sequence; the later ones may
    meet the earlier ones' operations (`busy`), and the check of the code stays exact."""
    results = {
        "gripper_move": r2.submit(
            CommandKind.GRIPPER_MOVE, opening_permille=1000, force_percent=None
        ),
        "gripper_connect": r2.submit(CommandKind.GRIPPER_CONNECT),
        "enable": r2.submit(CommandKind.ENABLE, confirmation_ok=True),
        "drag_start": r1.drag_start(confirmation_ok=True),
        "save_point": r1.submit(CommandKind.SAVE_POINT),
        "jog_start": r1.jog(2, 1, heartbeats=False)[1],
    }
    results["stop"] = r1.submit(CommandKind.STOP, reason="pressed during the shutdown")
    return results


def on_fake(rig: DragRig, received: str, then: Callable[[], None]) -> threading.Thread:
    """A thread that runs `then` as soon as the fake robot of `rig` has received `received`
    after now."""
    t0 = time.perf_counter_ns()

    def run() -> None:
        wait_until(
            lambda: any(r.name == received for r in after(rig.fake, t0)), 6.0, f"{received} sent"
        )
        then()

    thread = threading.Thread(target=run, name=f"on-{received}", daemon=True)
    thread.start()
    return thread


@pytest.mark.serial  # a: every arm disabled inside the exit's total
@pytest.mark.parametrize("instant", INSTANTS)
def test_every_operator_command_is_refused_shutting_down_and_nothing_is_sent(
    server_factory: ServerFactory, instant: str
) -> None:
    """At each instant: `drag_start` (confirmed), Enable (confirmed), Connect gripper, a gripper
    move, a jog start and a point save are each refused `shutting_down` and nothing of them
    reaches any robot; `stop` is accepted and latched; every arm ends disabled and out of drag
    mode, the object still held, inside the time the sequence allows.

    Proven by breaking the product: the core's refusal at admission removed (`_shutting_down`
    never read in `RobotCore.submit`) made every instant fail (T6.21 tests)."""
    server = server_factory(robots=3, serve=False, robot_extra={**LIMITS, **GRIPPER})
    r0, r1, r2 = robot_rigs(server)
    connect_gripper(r2)
    hold_object(r2)
    r1.enable()
    r1.wait_core_at_rest()
    batch = Batch()

    def fire() -> None:
        batch.t_ns = time.perf_counter_ns()
        batch.servoj_before = r1.fake.snapshot().servoj_total
        batch.results = submit_batch(r1, r2)

    waiter: threading.Thread | None = None
    if instant == "before_step_2":
        server.runtime.add_stop_listener(fire)
    elif instant == "after_step_3_look":
        r0.enable()
        server.runtime.registry.touch_attendance()
        r0.start_drag()
        r0.fake.faults.reply_delay_by_command = {"stopdrag": 0.3}
        waiter = on_fake(r0, "stopdrag", fire)
    elif instant == "during_step_4":
        r0.enable()
        r0.fake.faults.reply_delay_by_command = {"disablerobot": 0.5}
        waiter = on_fake(r0, "disablerobot", fire)
    else:
        r2.fake.faults.reply_delay_by_command = {"modbusclose": 0.2}
        waiter = on_fake(r2, "modbusclose", fire)
    exit_ = shut_down(server)
    if waiter is not None:
        waiter.join(2.0)
    assert batch.results is not None, "the instant was never reached"
    report = {k: (v.accepted, v.code) for k, v in batch.results.items()}
    for name in OPERATOR:
        assert report[name] == (False, "shutting_down"), (instant, report)
    assert batch.results["stop"].accepted, (instant, report)
    latched = [e for e in r1.latches(batch.t_ns) if e.robot_id == "r1"]
    assert latched, f"no Stop latched on r1 after it was accepted ({instant})"
    for rig in (r0, r1, r2):
        sent = [n for n in names(after(rig.fake, batch.t_ns)) if n in FORBIDDEN]
        assert sent == [], (instant, rig.robot_id, timeline(rig.fake, exit_))
    assert r1.fake.snapshot().servoj_total == batch.servoj_before
    for rig in (r0, r1, r2):
        snap = rig.fake.snapshot()
        assert (snap.enabled, snap.dragging) == (False, False), (instant, rig.robot_id, snap)
    assert r2.fake.snapshot().gripper_state == 2, "the object was let go"
    assert exit_.total_s <= DRAG_FAILED_EXIT_S, (instant, exit_.total_s)


@pytest.mark.serial  # a: the exit inside its total
def test_step_4_looks_again_and_leaves_drag_mode_that_became_ours_after_step_3(
    server_factory: ServerFactory,
) -> None:
    """r0 in drag mode of ours with `StopDrag()`'s reply held (step 3 stretched); r1 enabled at
    rest, not in drag mode when step 3 looked. During step 3, `drag_start` reaches r1's core
    with origin `server` (see the module: there is no black-box way) and drag mode becomes ours.
    Step 4 looks again: r1 gets `StopDrag()` and then `DisableRobot()`, and ends disabled and out
    of drag mode.

    Proven by breaking the product: the second look removed (`again` always false in
    `_disable_all`) made it fail (no `StopDrag()` to r1, r1 left in drag mode) (T6.21 tests)."""
    server = server_factory(robots=2, serve=False, robot_extra=LIMITS)
    r0, r1 = robot_rigs(server)
    r1.enable()
    r1.wait_core_at_rest()
    r0.enable()
    server.runtime.registry.touch_attendance()
    r0.start_drag()
    r0.fake.faults.reply_delay_by_command = {"stopdrag": 0.3}
    results: list[CommandResult] = []

    def late_drag() -> None:
        results.append(
            r1.core.submit(
                Command("r1", CommandKind.DRAG_START, {"confirmation_ok": True}, "server", None)
            )
        )

    waiter = on_fake(r0, "stopdrag", late_drag)
    exit_ = shut_down(server)
    waiter.join(2.0)
    assert len(results) == 1, results
    assert results[0].accepted, results
    sent = commands(r1.fake, exit_.t_request_ns)
    assert names(sent) == ["startdrag", "stopdrag", "disablerobot"], timeline(r1.fake, exit_)
    snap = r1.fake.snapshot()
    assert (snap.enabled, snap.dragging) == (False, False), (snap, timeline(r1.fake, exit_))
    assert r0.fake.snapshot().enabled is False
    assert exit_.total_s <= DRAG_FAILED_EXIT_S, exit_.total_s


def test_an_arm_left_enabled_and_in_drag_mode_at_exit_is_logged_at_error(
    server_factory: ServerFactory, logs: pytest.LogCaptureFixture
) -> None:
    """The never-answered `StopDrag()` without the reserved Stop connection (`session.md` 10.1:
    the arm is left enabled and in drag mode): the log says, at ERROR and naming the robot, that
    the arm is left in drag mode and that it is left enabled."""
    server = server_factory(robots=1, serve=False, robot_extra=LIMITS)
    (rig,) = robot_rigs(server)
    rig.enable()
    server.runtime.registry.touch_attendance()
    rig.start_drag()
    rig.fake.faults.silent_commands = frozenset({"stopdrag"})
    exit_ = shut_down(server)
    snap = rig.fake.snapshot()
    assert (snap.enabled, snap.dragging) == (True, True), (snap, timeline(rig.fake, exit_))
    errors = [r.getMessage() for r in logs.records if r.levelno >= logging.ERROR]
    about_r0 = [m for m in errors if "r0" in m]
    assert any("drag" in m for m in about_r0), errors
    assert any("enabled" in m for m in about_r0), errors


# Ruling 137(a) through the runtime: r1's StopDrag() reply held 0.4 s stretches step 3, so that
# r0's step 5 (its ModbusClose, 0.3 s budget) runs from about 0.45 s after the request; r0's
# GetErrorID() reply, held 0.9 s from its write, is placed 0.6 s after the request, inside it.
STEP_3_HELD_S = 0.4
GRIPPER_HELD_S = 0.9
REPLY_AFTER_REQUEST_S = 0.6


@pytest.mark.serial  # a: the close within 0.005 s of the held reply's end
def test_a_gripper_write_queued_before_the_shutdown_is_never_written(
    server_factory: ServerFactory,
) -> None:
    """Ruling 137(a) (RR-A-M1) through the runtime's real shutdown: r0's gripper connected and
    homed, holding an object (the arm disabled); r0's main dashboard connection held by a
    `GetErrorID()` whose reply the fake holds; a move to open (1000) accepted, its write waiting
    in the queue (the manager's thread blocked in that exchange). r1, in drag mode of ours with
    its `StopDrag()` reply held, stretches step 3, so that the held reply comes during the
    shutdown, in r0's step 5. At the first act (the step-1 hook) the write is still waiting. No
    `SetHoldRegs` arrives from the first act on, during the shutdown or after it until 1.0 s
    after the held reply; the shutdown's own `ModbusClose` goes, after the held reply; the
    object stays held, `gripper_writes_total` unchanged from the first act; the shutdown ends
    inside its total.

    Proven by breaking the product: the shutdown clause of `_register_refusal_locked` removed
    made it fail (the write went out during the shutdown, when the held reply came)."""
    server = server_factory(robots=2, serve=False, robot_extra={**LIMITS, **GRIPPER})
    r0, r1 = robot_rigs(server)
    connect_gripper(r0)
    hold_object(r0)
    r1.enable()
    server.runtime.registry.touch_attendance()
    r1.start_drag()
    r1.fake.faults.reply_delay_by_command = {"stopdrag": STEP_3_HELD_S}
    time.sleep(0.6)  # just after r0's alarm refresh: the held one below is written at once
    r0.fake.faults.reply_delay_by_command = {"geterrorid": GRIPPER_HELD_S}
    t0 = time.perf_counter_ns()
    assert r0.submit(CommandKind.REFRESH_ALARMS).accepted
    wait_until(lambda: "geterrorid" in names(after(r0.fake, t0)), 1.0, "the held GetErrorID()")
    held_reply_ns = first(r0.fake, "geterrorid", t0).time_ns + int(GRIPPER_HELD_S * 1e9)
    r0.fake.faults.reply_delay_by_command = {}  # only that one is held
    move = r0.submit(CommandKind.GRIPPER_MOVE, opening_permille=1000, force_percent=None)
    assert move.accepted, move

    def write_queued() -> bool:
        return any(j.command.startswith("SetHoldRegs") for j in r0.core.job_queue.pending())

    wait_until(write_queued, 0.3, "the write queued behind the held reply")
    at_first_act: dict[str, int | bool] = {}

    def first_act() -> None:
        at_first_act["t_ns"] = time.perf_counter_ns()
        at_first_act["writes"] = r0.fake.snapshot().gripper_writes_total
        at_first_act["queued"] = write_queued()

    server.runtime.add_stop_listener(first_act)
    wait_until(
        lambda: time.perf_counter_ns() >= held_reply_ns - int(REPLY_AFTER_REQUEST_S * 1e9),
        1.0,
        "the moment to request the shutdown",
    )
    exit_ = shut_down(server)
    lines = timeline(r0.fake, exit_)
    assert at_first_act, "the step-1 hook was never called"
    assert at_first_act["queued"], "precondition: the write still waited at the first act"
    t_act = int(at_first_act["t_ns"])
    assert t_act < held_reply_ns, "precondition: the reply still held at the first act"
    wait_until(
        lambda: time.perf_counter_ns() > held_reply_ns + int(1.0e9), 3.0, "1.0 s after the reply"
    )
    reply_s = exit_.at_s(held_reply_ns)
    sent = [r for r in after(r0.fake, t_act) if r.name == "setholdregs"]
    assert sent == [], (reply_s, lines)
    close = first(r0.fake, "modbusclose", t_act)
    assert close.time_ns >= held_reply_ns - int(0.005e9), (reply_s, lines)
    snap = r0.fake.snapshot()
    assert snap.gripper_writes_total == at_first_act["writes"], (reply_s, lines)
    assert snap.gripper_state == 2, "the object was let go"
    assert_inside_total(exit_)


HEARTBEAT_TIMEOUT_S = 0.300  # motion.md 2
SETTLED_BY_S = 1.5  # the motion's end event comes after its planned stop has settled


@pytest.mark.serial  # a: the jog ends between the heartbeat timeout and SETTLED_BY_S
@pytest.mark.parametrize("tab", ["sends-motion-stop", "sends-nothing"])
def test_a_jog_running_at_the_shutdowns_first_act_ends_by_its_stop_or_its_lost_heartbeat(
    core_factory: CoreFactory, tab: str
) -> None:
    """Ruling 137(f)(ii): a command that only stops is never refused by the shutdown's flag. A jog
    running (its heartbeats sent every 50 ms) when the unit is told to refuse commands (the
    shutdown's first act, made by calling the unit's public `refuse_commands_for_shutdown()`
    directly: ruling 112(d)'s allowance, for the exact instant). `motion_heartbeat` is then
    refused `shutting_down`. The tab sends `motion_stop`: accepted, the jog ends `released`
    (measured: its end event about 0.46 s after, when the planned stop has settled). The tab
    sends nothing more: the jog ends `heartbeat_lost`, no sooner than the heartbeat timeout
    (0.3 s) after the first act (measured: about 0.79 s). Either way a planned stop, no fault,
    within 1.5 s; `stop` is accepted afterwards."""
    rig = drag_rig(core_factory)
    rig.wait_core_at_rest()
    motion_id, result = rig.jog(2, 1)
    assert result.accepted, result
    rig.wait_servoj(3)
    time.sleep(0.2)
    last_ok = rig.submit(
        CommandKind.MOTION_HEARTBEAT, motion_id=motion_id, effective_ns=time.perf_counter_ns()
    )
    assert last_ok.accepted, last_ok
    t_act = time.perf_counter_ns()
    rig.core.refuse_commands_for_shutdown()
    try:
        heartbeat = rig.submit(
            CommandKind.MOTION_HEARTBEAT, motion_id=motion_id, effective_ns=time.perf_counter_ns()
        )
        assert (heartbeat.accepted, heartbeat.code) == (False, "shutting_down"), heartbeat
        if tab == "sends-motion-stop":
            released = rig.release(motion_id)
            assert released.accepted, released
        end = rig.wait_motion_end(motion_id, 3.0)
    finally:
        rig.stop_heartbeats()
    end_s = (end.t_ns - t_act) / 1e9
    if tab == "sends-motion-stop":
        assert end.data["end_reason"] == "released", end.data
    else:
        assert end.data["end_reason"] == "heartbeat_lost", end.data
        assert end_s >= HEARTBEAT_TIMEOUT_S, end_s
    assert end_s <= SETTLED_BY_S, end_s
    assert end.data.get("fault") is None, end.data
    stop = rig.submit(CommandKind.STOP, reason="pressed during the shutdown")
    assert stop.accepted, stop


@pytest.mark.parametrize("web", ["web-server-stopping", "web-server-still-serving"])
def test_a_drag_start_whose_body_is_held_back_across_the_shutdown_request_is_refused(
    server_factory: ServerFactory, clients: Clients, web: str
) -> None:
    """Over HTTP: the holder's `drag/start`, with a valid confirmation, has passed its checks
    before the body (`100 Continue`) when the shutdown is requested; the body arrives once step 1
    is done (the `stopping` event). Refused, nothing sent, the arm ends disabled and not in drag
    mode. Which refusal depends on what the web layer has done by then, and both are right:

    - `web-server-stopping`: the shutdown asks the web server to stop as the real server does
      (`__main__` registers `should_exit` as the step-1 listener), which closes the control
      connections; the route's re-check of the lock after the body (ruling 129(c)) refuses it:
      `403 not_lock_holder` (as ruling 133(b) records). The tab no longer has control.
    - `web-server-still-serving`: the web server keeps the tab connected (this rig's server is
      not told to stop), and steps 2 and 3 are stretched by r1, in drag mode of ours with its
      `StopDrag()` reply held 0.3 s, so that step 4 has not yet disabled r0 (a disable resets the
      session and voids the confirmation: `409 confirmation_void`, `session_reset`, which is what
      an unstretched run gives). The request passes the web layer, which checked `stopping`
      before the request arrived, and reaches the core, which refuses it: `503 shutting_down`
      (ruling 129(a): the decision is the unit's, under its admission lock).
    """
    rig: ServerRig = server_factory(
        robots=2, robot_extra=server_extra(WIDE_LIMITS), fake_config=server_fake(WIDE_LIMITS)
    )
    holder = clients.tab(rig)
    fake = rig.fakes[0]
    if web == "web-server-stopping":
        server = rig.uvicorn_server
        assert server is not None
        rig.runtime.add_stop_listener(lambda: setattr(server, "should_exit", True))
    else:
        in_drag_mode(rig, holder, "r1")
        rig.fakes[1].faults.reply_delay_by_command = {"stopdrag": 0.3}
    enable_robot(rig, holder.client_id)
    at_rest(rig)
    token = drag_token(rig, holder.client_id)
    with HeldRequest(
        rig, "POST", "/robots/r0/drag/start", holder.client_id, {"confirm_token": token}
    ) as held:
        assert held.wait_continue(), "drag/start did not ask for its body"
        mark = rig.runtime.registry.events.last_seq
        t_request = time.perf_counter_ns()
        rig.runtime.request_shutdown("test")
        wait_until(
            lambda: any(
                e.kind == "server" and e.data.get("what") == "stopping"
                for e in rig.runtime.registry.events.since(mark, limit=1000)[0]
            ),
            3.0,
            "the stopping event (step 1 done)",
        )
        if web == "web-server-stopping":
            holder.wait_closed(3.0)
        else:
            wait_until(
                lambda: "stopdrag" in names(after(rig.fakes[1], t_request)), 3.0, "step 3 begun"
            )
        held.send_body()
        answer = held.response()
    expected = (403, "not_lock_holder") if web == "web-server-stopping" else (503, "shutting_down")
    assert (answer.status, answer.error["code"]) == expected, answer.text
    assert rig.runtime.wait_shutdown(8.0)
    assert "startdrag" not in names(after(fake, 0))
    for each in rig.fakes:
        snap = each.snapshot()
        assert (snap.enabled, snap.dragging) == (False, False), snap
