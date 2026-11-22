"""Randomised runs of the Stop path through the real core on the fake robot (T6.29 tests, BOARD.md
ruling 141(f), from the final review's script), and the checks of the rulings over their record.

A run draws a plan from a seed (`draw_plan`): timed events from a profile's set, and, by chance,
whole scenarios ("macros") that reach what single events rarely reach: the hang's precondition
of ruling 141(a) (a `DisableRobot()` closed on its first write, the link kept down, a restart of
the sequence while that job is still queued, and the restart's disable rung merging into it),
and the give-up after three restarts (ruling 134(b)). `run_plan` builds a core on a new fake
robot, carries the plan out, heals everything (every fault off, the listener open, drag mode off,
the arm still), and submits Clear Stop until it is accepted. `check_run` then judges the record.

**The record.** The fake robot's own record of what arrived and when is the black-box part. The
rest comes from recording wrappers put on one core instance (nothing in the product is changed):
every claim of a `STOP` job and every end of its exchange (with the latch then current), every
`STOP` job queued (and whether it merged), every job dropped, every restart of the sequence, and
every admitted Clear Stop, Enable, Power on, jog and go-to, with the facts the guards read at
that moment. These names are the product's private methods; the wrappers only observe.

**The checks** (rulings 86, 114(a), 127, 134, 135, 137(i), 141 and 142):

1. every claim is for the current latch, and that latch is set;
2. no job is written more than twice, and a second write only after its first ended `closed`;
3. the first writes of one latch are in the order of issue;
4. the reserved connection carries only `RobotMode()` and the three Stop commands;
5. every `ResetRobot()` arrives at least a tick (less the arrival tolerance) after the last
   `ServoJ`, and no `ServoJ` arrives after it before the next stream is admitted;
6. Clear Stop is never admitted with a claim of the current latch, the reset owed, the
   sequence's `DisableRobot()` outstanding, the newest fresh view showing drag mode on with the
   arm enabled (unless given up), or the fake arm enabled and in drag mode (unless given up; a
   drag mode switched on less than 25 ms before is allowed: the view may not show it yet);
7. no `EnableRobot()` or `PowerOn()` arrives unless an Enable or Power on was admitted before
   it, and that admission, if made under the latch, found the sequence at rest with no
   `DisableRobot()` outstanding and no restart due; and no latch came between the admission and
   the arrival (ruling 134(c): an operation's command is not written after a latch);
8. once the fake answers everything, both links are up, the arm is still and no operation is
   pending, Clear Stop is accepted within `HEAL_BOUND_S` (or the latch is already clear): no
   record outlives its job (ruling 141(a));
9. whenever a robot's snapshot shows its Stop latch set (read after every step and at the end,
   on the second robot too), that robot's `power` capability is available (ruling 167(a)).

A failing run prints its whole timeline (the plan, what each event returned, the Stop events,
every claim and end, the queue and drops, the admissions, the arrivals).
"""

from __future__ import annotations

import json
import os
import random
import secrets
import time
from collections import Counter
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from backend.core.snapshot import LinkState, StopPhase
from backend.core.state_machine import CommandKind, RobotState
from tests.conftest import CoreFactory
from tests.dragutil import DragRig
from tests.motionrig import Heartbeats
from tests.stopcarryutil import DRIFT, make_rig, prepare, reserved_violations, server_stop

STOPS = ("stopdrag", "resetrobot", "disablerobot")
HEAL_BOUND_S = 5.0  # from "healed and ready" to Clear Stop accepted
LINKS_BACK_S = 20.0  # from the heal to both links up (the reconnect back-off)
FENCE_MIN_MS = 25.0  # one tick (30 ms) less the arrival tolerance of two ports (5 ms)
DRAG_SEEN_MS = 25.0  # a drag mode switched on this recently may not be in the view yet
ARRIVAL_TOL_NS = 5_000_000

# Weights of the single events of each profile.
PROFILES: dict[str, dict[str, float]] = {
    "full": {
        "stop": 5,
        "fault": 2,
        "clear": 6,
        "enable": 3,
        "enable_burst": 1,
        "power_on": 1.5,
        "power_off": 0.5,
        "arm_off": 1,
        "disable": 2,
        "drag_start": 1,
        "drag_on": 3,
        "drag_off": 2,
        "drift": 3,
        "still": 3,
        "fault_cmd": 3,
        "drop": 1,
        "deaf": 1,
        "listener_off": 0.6,
        "listener_on": 1,
        "stale": 0.6,
        "jog": 5,
        "goto": 2.5,
        "recover": 3,
        "clearfaults": 1,
        "wait": 0.6,
    },
    # Ruling 141(a)'s set: the disable rung (a drifting arm), its claim, write, reply, timeout
    # and close (faults on DisableRobot()), the drop at rest and the reconnect (the listener),
    # the restart (drag mode on), the view showing disabled, 1.5 s passing, Clear Stop, a latch.
    "hang": {
        "stop": 4,
        "fault": 1,
        "clear": 5,
        "drift": 3,
        "still": 3,
        "fault_cmd": 4,
        "listener_off": 2,
        "listener_on": 2,
        "deaf": 1,
        "drop": 1,
        "drag_on": 3,
        "drag_off": 3,
        "arm_off": 2,
        "wait": 2,
        "enable": 1,
        "disable": 1,
    },
}
MACRO_CHANCE: dict[str, dict[str, float]] = {
    "full": {"hang": 0.35, "give_up": 0.25, "drag_window": 0.35},
    "hang": {"hang": 0.75, "give_up": 0.1, "drag_window": 0.0},
}


@dataclass(frozen=True)
class Step:
    at_s: float
    kind: str
    arg: Any = None


@dataclass
class Plan:
    seed: int
    profile: str
    two: bool
    drag0: bool
    steps: list[Step]
    macros: list[str]
    second: bool = False  # a second robot in the same process, jogging, that Stop must not touch


def _fault_arg(rng: random.Random, profile: str) -> tuple[str, str, float]:
    hows = ["silent", "delay", "close1", "close", "ignored", "dis_close"]
    name = "disablerobot" if profile == "hang" and rng.random() < 0.8 else rng.choice(STOPS)
    return (rng.choice(hows), name, rng.uniform(0.05, 1.6))


# Single events kept inside a scenario's span (the others are taken out, so that the scenario is
# not undone by chance: a Clear Stop or an arm let go in the middle of it). In the ``hang``
# profile half the scenarios keep these perturbations of the commands' fates.
KEPT_IN_MACRO: dict[str, frozenset[str]] = {
    "full": frozenset({"enable", "enable_burst", "power_on"}),
    "hang": frozenset({"fault_cmd", "arm_off", "drop", "enable", "disable", "stop", "fault"}),
}


def _primitive(rng: random.Random, profile: str, t: float) -> Step | None:
    """One single event at `t` (None for a `wait`)."""
    weights = PROFILES[profile]
    kinds = list(weights)
    kind = rng.choices(kinds, weights=[weights[k] for k in kinds])[0]
    arg: Any = None
    if kind == "wait":
        return None
    if kind == "fault_cmd":
        arg = _fault_arg(rng, profile)
    elif kind == "deaf":
        arg = rng.uniform(0.3, 3.0)
    elif kind == "stale":
        arg = rng.uniform(0.15, 0.6)
    elif kind == "jog":
        arg = (rng.randint(1, 3), rng.choice((-1, 1)), rng.uniform(0.15, 0.7))
    elif kind == "goto":
        arg = rng.uniform(0.3, 1.0)
    elif kind == "enable_burst":
        arg = rng.uniform(0.2, 0.5)
    return Step(round(t, 3), kind, arg)


def _hang_macro(rng: random.Random, t0: float) -> list[Step]:
    """Ruling 141(a)'s sequence with its times drawn: the operator's Stop (or a fault latch) on a
    drifting arm whose `DisableRobot()` the fake closes once (or never answers), the listener
    closed before the disable rung, the arm let go after it, drag mode on (a restart), off
    again, and the listener opened again before or after that."""
    first = "close1" if rng.random() < 0.65 else "silent"
    fault = rng.random() < 0.25
    latch = t0 + 0.05
    rung = 1.0 if fault else 2.5  # the disable rung's time from the latch (motion.md 12)
    t_off = latch + rng.uniform(0.3, 0.9)
    t_still = latch + rung + rng.uniform(0.15, 0.8)
    t_on = t_still + rng.uniform(0.15, 0.6)
    # Drag mode on long enough for the restart's disable rung (2.5 s) in most runs.
    held = rng.uniform(2.7, 4.0) if rng.random() < 0.65 else rng.uniform(0.3, 2.4)
    t_drag_off = t_on + held
    if rng.random() < 0.7:  # the listener back after drag mode is off: the drop at rest
        t_listen = t_drag_off + rng.uniform(0.2, 1.5)
    else:  # or before: the reconnect while the sequence is in progress
        t_listen = max(t_on + 0.1, t_drag_off - rng.uniform(0.1, 1.2))
    return [
        Step(round(t0, 3), "macro_prep"),
        Step(round(t0 + 0.01, 3), "fault_cmd", (first, "disablerobot", 0.0)),
        Step(round(t0 + 0.01, 3), "fault_cmd", ("ignored", "resetrobot", 0.0)),
        Step(round(t0 + 0.01, 3), "drift"),
        Step(round(latch, 3), "fault" if fault else "stop"),
        Step(round(t_off, 3), "listener_off_main" if rng.random() < 0.85 else "deaf_long"),
        Step(round(t_still, 3), "still"),
        Step(round(t_on, 3), "drag_on"),
        Step(round(t_drag_off, 3), "drag_off"),
        Step(round(t_listen, 3), "listener_on"),
    ]


def _give_up_macro(rng: random.Random, t0: float) -> list[Step]:
    """Drag mode switched on at rest under one latch four times (ruling 134(b): three restarts,
    then the give-up)."""
    steps = [Step(round(t0, 3), "macro_prep"), Step(round(t0 + 0.05, 3), "stop")]
    t = t0 + rng.uniform(0.4, 0.7)
    for _ in range(4):
        steps.append(Step(round(t, 3), "drag_on"))
        steps.append(Step(round(t + rng.uniform(0.1, 0.35), 3), "drag_off"))
        t += rng.uniform(0.5, 0.8)
    return steps


def _drag_window_macro(rng: random.Random, t0: float) -> list[Step]:
    """Rulings 135(i), 137(b), 141(c) and 127(b): Stop in drag mode of ours whose `StopDrag()`
    is answered late (or never: a reply timeout), and carried out or ignored; drag mode switched
    off by hand (the sequence at rest) and on again while that `StopDrag()` is still open, so
    that a restart is due and waits for its end; Clear Stop (every 2 ms) or Enable (every 5 ms)
    pressed from then until just after that end, across the moment the answer comes and the
    restart has not yet been made."""
    late = rng.random() < 0.6
    hold = rng.uniform(0.6, 1.5) if late else 2.0  # the reply timeout of StopDrag()
    t_stop = t0 + 0.35
    t_off = t_stop + rng.uniform(0.05, 0.15)
    t_on = t_off + rng.uniform(0.1, 0.3)
    t_burst = t_on + 0.03
    burst = "clear_burst" if rng.random() < 0.6 else "enable_burst"
    steps = [
        Step(round(t0, 3), "macro_prep"),
        Step(round(t0 + 0.02, 3), "drag_start"),
        Step(round(t0 + 0.3, 3), "fault_cmd", ("delay" if late else "silent", "stopdrag", hold)),
    ]
    if rng.random() < 0.5:
        steps.append(Step(round(t0 + 0.3, 3), "fault_cmd", ("ignored", "stopdrag", 0.0)))
    steps += [
        Step(round(t_stop, 3), "stop"),
        Step(round(t_off, 3), "drag_off"),
        Step(round(t_on, 3), "drag_on"),
        Step(round(t_burst, 3), burst, round(t_stop + hold + 0.15 - t_burst, 3)),
        Step(round(t_stop + hold + 0.5, 3), "drag_off"),
    ]
    return steps


def draw_plan(seed: int, profile: str) -> Plan:
    """The events of one run, from `seed` alone (the same plan on every machine).

    Single events every 0.03 to 0.5 s (a `wait` leaves 1.5 s with none) over 4 to 5.5 s
    (``full``) or 3 to 4 s (``hang``); then, by chance, the scenarios, one after the other at
    random times. A scenario starts with ``macro_prep`` (everything healed and the arm enabled,
    as an operator would leave it); `run_plan` shifts the rest of the plan by any lateness, so
    the scenario's steps keep their spacing however long that took."""
    rng = random.Random(f"{profile}:{seed}")
    two = rng.random() < 0.5
    drag0 = profile == "full" and rng.random() < 0.35
    end_s = rng.uniform(4.0, 5.5) if profile == "full" else rng.uniform(3.0, 4.0)
    primitives: list[Step] = []
    t = 0.0
    while t < end_s:
        t += rng.uniform(0.03, 0.5)
        step = _primitive(rng, profile, t)
        if step is None:
            t += 1.5
        else:
            primitives.append(step)
    macros: list[str] = []
    macro_steps: list[Step] = []
    spans: list[tuple[float, float]] = []
    t_macro = rng.uniform(0.0, 1.5)
    scenarios = (("hang", _hang_macro), ("give_up", _give_up_macro))
    for name, make in scenarios:
        if rng.random() < MACRO_CHANCE[profile][name]:
            made = make(rng, t_macro)
            end = max(s.at_s for s in made) + 0.3
            macros.append(name)
            macro_steps += made
            spans.append((t_macro - 0.1, end))
            t_macro = end + rng.uniform(0.2, 1.0)
    # Drawn from a generator of its own, so that adding it left the other draws as they were.
    rng_window = random.Random(f"{profile}:{seed}:drag_window")
    if rng_window.random() < MACRO_CHANCE[profile]["drag_window"]:
        made = _drag_window_macro(rng_window, t_macro)
        macros.append("drag_window")
        macro_steps += made
        spans.append((t_macro - 0.1, max(s.at_s for s in made) + 0.3))
    kept = (
        KEPT_IN_MACRO[profile]
        if profile == "hang" and rng.random() < 0.5
        else (KEPT_IN_MACRO["full"])
    )
    steps = macro_steps + [
        s for s in primitives if s.kind in kept or not any(a <= s.at_s <= b for a, b in spans)
    ]
    steps.sort(key=lambda s: s.at_s)
    second = False
    if profile == "full":
        # T7.8: the events of the reviews of Phases 2 and 3 that the script did not reach. Drawn
        # from a generator of their own and placed after the last step of the plan, so that every
        # other draw, and every step of a plan that draws none of them, is as it was.
        extra, second = _extra_macros(seed, profile, max((s.at_s for s in steps), default=0.0))
        steps += extra
        macros += [name for name in ("op_pending", "idle_fire", "shutdown") if _has(extra, name)]
        if second:
            macros.append("second_robot")
    return Plan(seed, profile, two, drag0, steps, macros, second)


EXTRA_CHANCE = {"op_pending": 0.30, "idle_fire": 0.20, "shutdown": 0.15, "second": 0.30}
_OP_COMMAND = {"enable": "enablerobot", "power_on": "poweron", "clear_error": "clearerror"}


def _has(steps: list[Step], macro: str) -> bool:
    return any(s.kind == f"{macro}_mark" for s in steps)


def _extra_macros(seed: int, profile: str, t_last: float) -> tuple[list[Step], bool]:
    """The new scenarios (M7 8.3): an operation pending when the latch comes (``enable``,
    ``power_on``, ``clear_error``; rulings 1, 2, 11, 13), the idle timer's disable firing during a
    sequence (ruling 26), the shutdown beginning during a sequence (rulings 101, 129(a)), and a
    second robot jogging in the same process (`Plan.second`)."""
    rng = random.Random(f"{profile}:{seed}:extra")
    steps: list[Step] = []
    t = t_last + rng.uniform(0.4, 1.0)
    if rng.random() < EXTRA_CHANCE["op_pending"]:
        op = rng.choice(tuple(_OP_COMMAND))
        hold = rng.uniform(0.5, 1.5)  # the operation's command is slow to answer
        latch_at = t + 0.05 + rng.uniform(0.05, 0.35)
        steps += [
            Step(round(t, 3), "op_pending_mark"),
            Step(round(t, 3), "macro_prep"),
            Step(round(t + 0.01, 3), "fault_cmd", ("delay", _OP_COMMAND[op], hold)),
            Step(round(t + 0.02, 3), "op_prep", op),
            Step(round(t + 0.05, 3), "op_start", op),
            Step(round(latch_at, 3), "stop" if rng.random() < 0.7 else "fault"),
            Step(round(t + 0.6 + hold, 3), "fault_cmd_clear"),
        ]
        t += 1.0 + hold + rng.uniform(0.2, 0.8)
    if rng.random() < EXTRA_CHANCE["idle_fire"]:
        steps += [
            Step(round(t, 3), "idle_fire_mark"),
            Step(round(t, 3), "macro_prep"),
            Step(round(t + 0.02, 3), "drift"),
            Step(round(t + 0.1, 3), "stop"),
            Step(round(t + rng.uniform(0.3, 1.2), 3), "idle_fire"),
        ]
        t += 2.0 + rng.uniform(0.2, 0.8)
    if rng.random() < EXTRA_CHANCE["shutdown"]:
        steps += [
            Step(round(t, 3), "shutdown_mark"),
            Step(round(t, 3), "macro_prep"),
            Step(round(t + 0.02, 3), "drift"),
            Step(round(t + 0.1, 3), "stop"),
            Step(round(t + rng.uniform(0.2, 1.5), 3), "shutdown"),
        ]
        t += 3.0
    second = rng.random() < EXTRA_CHANCE["second"]
    if second:  # the second robot jogs from the start of the plan to its end
        steps.append(Step(0.05, "second_jog"))
    return steps, second


# -- the record ------------------------------------------------------------------------------------


def _name(command: str) -> str:
    return command.split("(", 1)[0].strip().lower()


@dataclass
class Record:
    log: list[dict[str, Any]] = field(default_factory=list)
    fake_drag_on_ns: list[int] = field(default_factory=list)

    def add(self, **entry: Any) -> None:
        entry.setdefault("t", time.perf_counter_ns())
        self.log.append(entry)  # list.append is atomic; the order is the order of the calls

    def of(self, ev: str) -> list[dict[str, Any]]:
        return [e for e in self.log if e["ev"] == ev]


def install(rig: DragRig, record: Record) -> None:
    """Recording wrappers on this core instance: they call the product's own methods and note
    what they did (see the module's docstring)."""
    core = rig.core
    orig_claim = core._register_claim_locked
    orig_end = core._end_stop_exchange_locked
    orig_queue = core._queue_stop_job_locked
    orig_drop = core._drop_stop_job_locked
    orig_admit = core._admit_locked
    sequencer = core._stop_sequencer
    orig_restart = sequencer.restart

    def claim(job: Any, channel: Any, now_ns: int) -> Any:
        result = orig_claim(job, channel, now_ns)
        record.add(
            ev="claim",
            cmd=_name(job.command),
            latch=job.stop_latch,
            seq=job.stop_seq,
            writes=job.stop_writes,
            ch=channel,
            cur=core._stop_latches,
            latched=core._control.stop.latched,
        )
        return result

    def end(claim_: Any, ended: str | None) -> None:
        job = claim_.job
        record.add(
            ev="end",
            cmd=_name(job.command),
            latch=job.stop_latch,
            seq=job.stop_seq,
            writes=job.stop_writes,
            ch=claim_.channel,
            ended=ended,
        )
        orig_end(claim_, ended)

    def queue(command: str) -> Any:
        result = orig_queue(command)
        record.add(
            ev="queue",
            cmd=_name(command),
            latch=core._stop_latches,
            put=None if result is None else result[0],
            seq=None if result is None else result[1],
            phase=core._stop_sequencer.status.phase,
        )
        return result

    def drop(job: Any, channel: Any) -> None:
        record.add(
            ev="drop",
            cmd=_name(job.command),
            latch=job.stop_latch,
            seq=job.stop_seq,
            writes=job.stop_writes,
            phase=core._stop_sequencer.status.phase,
        )
        orig_drop(job, channel)

    def restart(now_ns: int) -> Any:
        result = orig_restart(now_ns)
        record.add(ev="restart", latch=core._stop_latches)
        return result

    def admit(command: Any, now_ns: int) -> Any:
        kind = command.kind
        facts: dict[str, Any] | None = None
        if kind in (
            CommandKind.CLEAR_STOP,
            CommandKind.ENABLE,
            CommandKind.POWER_ON,
            CommandKind.JOG_START,
            CommandKind.RUN_PLAN,
            CommandKind.STOP,
            CommandKind.DISABLE,
        ):
            view = core._view
            fake = rig.fake.snapshot()
            dus = core._drag_under_stop
            facts = {
                "kind": kind.value,
                "cur": core._stop_latches,
                "latched": core._control.stop.latched,
                "phase": getattr(core._control.stop.phase, "value", None),
                "claims": [(_name(c.job.command), c.job.stop_latch) for c in core._stop_claims],
                "owed": core._reset_owed_locked(),
                # the guard has just read it (and ended it if it had ended)
                "outstanding": core._disable_outstanding is not None
                and core._disable_outstanding.latch == core._stop_latches,
                "restart_due": core._drag_restart_due_locked(now_ns),
                "view_drag": None if view is None else view.packet.drag_status,
                "view_en": None if view is None else view.packet.enable_status,
                "fresh": core._fresh_locked(view, now_ns),
                "given_up": bool(dus and dus.given_up and dus.latch == core._stop_latches),
                "fake_drag": fake.dragging,
                "fake_en": fake.enabled,
            }
        admission = orig_admit(command, now_ns)
        if facts is not None:
            record.add(ev="admit", accepted=bool(admission.accepted), **facts)
        return admission

    core._register_claim_locked = claim  # type: ignore[method-assign]
    core._end_stop_exchange_locked = end  # type: ignore[method-assign]
    core._queue_stop_job_locked = queue  # type: ignore[method-assign]
    core._drop_stop_job_locked = drop  # type: ignore[method-assign]
    core._admit_locked = admit  # type: ignore[method-assign]
    sequencer.restart = restart  # type: ignore[method-assign]


# -- one run -------------------------------------------------------------------------------------


@dataclass
class Run:
    plan: Plan
    rig: DragRig
    record: Record
    t_start_ns: int
    timeline: list[tuple[Any, ...]]
    motions: list[tuple[str, int, str]]  # (kind, admitted at, motion id)
    second: DragRig | None = None
    shutdown_ns: int | None = None
    t_heal_ns: int = 0
    t_ready_ns: int | None = None
    t_accepted_ns: int | None = None
    heal_codes: dict[str, int] = field(default_factory=dict)
    heal_detail: dict[str, Any] = field(default_factory=dict)
    # Check 9 (BOARD.md ruling 167(a)): (which robot, time, latched, `power` available), read from
    # each robot's snapshot after every step and at the end of the run.
    latch_views: list[tuple[str, float, bool, bool]] = field(default_factory=list)

    def look(self) -> None:
        """Note what each robot's snapshot shows of its Stop latch now, and its `power`."""
        for which, rig in (("first", self.rig), ("second", self.second)):
            if rig is None:
                continue
            power = any(
                s.capability.value == "power" and s.available
                for s in rig.core.capability_statuses()
            )
            latched = bool(rig.snap().control.stop.latched)
            self.latch_views.append((which, self.s(time.perf_counter_ns()), latched, power))

    def s(self, t_ns: int) -> float:
        return round((t_ns - self.t_start_ns) / 1e9, 3)


def _carry_out(run: Run, step: Step, pending: dict[str, Any]) -> Any:
    rig = run.rig
    f = rig.fake.faults
    kind, arg = step.kind, step.arg
    if kind == "stop":
        return rig.stop()
    if kind == "fault":
        return server_stop(rig)
    if kind == "clear":
        return rig.submit(CommandKind.CLEAR_STOP)
    if kind == "enable":
        return rig.submit(CommandKind.ENABLE, confirmation_ok=True)
    if kind == "clear_burst":
        codes_c: Counter[str] = Counter()
        end_ns = time.perf_counter_ns() + int(arg * 1e9)
        while time.perf_counter_ns() < end_ns:
            codes_c[str(rig.submit(CommandKind.CLEAR_STOP).code)] += 1
            time.sleep(0.002)
        return dict(codes_c)
    if kind == "enable_burst":
        codes: Counter[str] = Counter()
        end_ns = time.perf_counter_ns() + int(arg * 1e9)
        n = 0
        while time.perf_counter_ns() < end_ns:
            k = CommandKind.POWER_ON if n % 4 == 3 else CommandKind.ENABLE
            r = rig.submit(k, confirmation_ok=True)
            codes[f"{k.value}:{r.code}"] += 1
            n += 1
            time.sleep(0.005)
        return dict(codes)
    if kind == "power_on":
        return rig.submit(CommandKind.POWER_ON)
    if kind == "power_off":
        rig.fake.set_power(powered=False, enabled=False)
        return None
    if kind == "arm_off":
        snap = rig.fake.snapshot()
        rig.fake.set_power(powered=snap.powered, enabled=False)
        return None
    if kind == "disable":
        return rig.submit(CommandKind.DISABLE)
    if kind == "drag_start":
        return rig.drag_start()
    if kind == "drag_on":
        rig.fake.set_dragging(True)
        run.record.fake_drag_on_ns.append(time.perf_counter_ns())
        return None
    if kind == "drag_off":
        rig.fake.set_dragging(False)
        return None
    if kind == "drift":
        rig.hand(DRIFT)
        return None
    if kind == "still":
        rig.let_go()
        return None
    if kind == "fault_cmd":
        how, name, x = arg
        if how == "silent":
            f.silent_commands = f.silent_commands | {name}
        elif how == "delay":
            f.reply_delay_by_command = {**f.reply_delay_by_command, name: x}
        elif how == "close1":
            f.close_on_commands = frozenset({name})
            f.close_on_commands_count = 1
        elif how == "close":
            f.close_on_commands = frozenset({name})
            f.close_on_commands_count = None
        elif how == "ignored":
            if name == "stopdrag":
                f.stop_drag_ignored = True
            elif name == "resetrobot":
                f.reset_ignored = True
            else:
                f.disable_ignored = True
        else:
            f.disable_closes_connection = True
        return None
    if kind == "fault_cmd_clear":
        f.silent_commands = frozenset()
        f.reply_delay_by_command = {}
        f.close_on_commands = frozenset()
        f.stop_drag_ignored = False
        return None
    if kind == "drop":
        rig.fake.drop_connections("dashboard")
        return None
    if kind in ("deaf", "deaf_long"):
        rig.fake.set_listening("dashboard", False)
        rig.fake.drop_connections("dashboard")
        if kind == "deaf":
            pending["deaf_until"] = time.perf_counter_ns() + int(arg * 1e9)
        return None
    if kind in ("listener_off", "listener_off_main"):
        rig.fake.set_listening("dashboard", False)
        pending.pop("deaf_until", None)
        if kind == "listener_off_main" and run.plan.two:
            # With the reserved connection, the main one is closed too, so that the disable
            # rung's command meets two connections down once the reserved one closes on it.
            mains = {
                r.connection_id
                for r in rig.fake.received()
                if r.port == "dashboard" and r.name == "geterrorid"
            }
            for conn in mains:
                rig.fake.drop_connection("dashboard", conn)
        return None
    if kind == "listener_on":
        rig.fake.set_listening("dashboard", True)
        pending.pop("deaf_until", None)
        return None
    if kind == "stale":
        f.feedback_pause_s = arg
        return None
    if kind == "clearfaults":
        f.reset()
        return None
    if kind == "macro_prep":
        return _macro_prep(rig, pending)
    if kind == "jog":
        joint, direction, hold = arg
        _ready_to_move(rig)
        motion_id, result = rig.jog(joint, direction)
        if result.accepted:
            run.motions.append(("jog", time.perf_counter_ns(), motion_id))
            pending.setdefault("releases", []).append(
                (time.perf_counter_ns() + int(hold * 1e9), motion_id)
            )
        return result
    if kind == "goto":
        return _goto(run, arg, pending)
    if kind == "recover":
        return _recover(rig)
    if kind == "op_prep":
        if arg == "power_on":  # the arm is powered off, so that Power on is admissible
            rig.fake.set_power(powered=False, enabled=False)
        elif arg == "clear_error":  # an alarm, so that Clear errors is admissible
            rig.fake.set_alarms(controller=(1,))
        return None
    if kind == "op_start":
        command = {
            "enable": CommandKind.ENABLE,
            "power_on": CommandKind.POWER_ON,
            "clear_error": CommandKind.CLEAR_ERROR,
        }[arg]
        return rig.submit(command, confirmation_ok=True) if arg == "enable" else rig.submit(command)
    if kind == "idle_fire":
        rig.attendance.hold(time.perf_counter_ns() - int(10_000 * 1e9))
        return None
    if kind == "shutdown":
        run.shutdown_ns = time.perf_counter_ns()
        rig.core.refuse_commands_for_shutdown()
        return None
    if kind == "second_jog":
        assert run.second is not None
        _ready_to_move(run.second)
        motion_id, result = run.second.jog(1, 1)
        return (result.accepted, result.code, motion_id)
    if kind.endswith("_mark"):
        return None
    raise AssertionError(f"unknown event {kind}")


def _goto(run: Run, hold_s: float, pending: dict[str, Any]) -> Any:
    rig = run.rig
    _ready_to_move(rig)
    params = dict(pending["goto_params"])
    params["plan_id"] = secrets.token_urlsafe(24)
    result = rig.submit(CommandKind.PLAN_GOTO, **params)
    if not result.accepted:
        return ("plan", result.code)
    deadline = time.perf_counter() + 1.0
    status = None
    while time.perf_counter() < deadline:
        plan = rig.core.plan(params["plan_id"])
        status = None if plan is None else plan.get("status")
        if status in ("ready", "refused", "void"):
            break
        time.sleep(0.005)
    if status != "ready":
        return ("plan", status)
    motion_id, started = rig.run_plan(params["plan_id"])
    if started.accepted:
        rig.heartbeats.append(Heartbeats(rig, motion_id).start())
        run.motions.append(("goto", time.perf_counter_ns(), motion_id))
        pending.setdefault("releases", []).append(
            (time.perf_counter_ns() + int(hold_s * 1e9), motion_id)
        )
    return ("run", started.accepted, started.code)


def _recover(rig: DragRig) -> Any:
    """What an operator does to move again, each step only where it applies and none waited
    for long: Clear Stop, Clear errors, acknowledge external control, Power on, Enable."""
    out: list[Any] = []

    def idle() -> bool:
        return rig.snap().control.operation is None

    if rig.snap().control.stop.latched:
        out.append(("clear", rig.submit(CommandKind.CLEAR_STOP).code))
        _wait(idle, 0.3)
    if rig.snap().state is RobotState.ERROR:
        out.append(("clear_error", rig.submit(CommandKind.CLEAR_ERROR).code))
        _wait(idle, 0.5)
    if rig.snap().control.external_latched:
        out.append(("ack", rig.submit(CommandKind.ACKNOWLEDGE_EXTERNAL).code))
    if rig.snap().state is RobotState.POWERED_OFF:
        out.append(("power_on", rig.submit(CommandKind.POWER_ON).code))
        _wait(lambda: rig.snap().state is not RobotState.POWERING_ON and idle(), 2.0)
    if not rig.snap().control.session_enabled:
        out.append(("enable", rig.submit(CommandKind.ENABLE, confirmation_ok=True).code))
        _wait(idle, 1.0)
    return out


def _ready_to_move(rig: DragRig) -> None:
    """An operator about to jog or go to a point: lets go of the arm, ends drag mode (from
    outside, as the arm's own button would), waits briefly for rest, and recovers. The faults in
    force stay."""
    rig.let_go()
    if rig.fake.snapshot().dragging:
        rig.fake.set_dragging(False)
    _wait(lambda: rig.snap().control.at_rest, 0.5)
    _recover(rig)
    _wait(lambda: rig.snap().state is RobotState.ENABLED_IDLE, 0.3)


def _macro_prep(rig: DragRig, pending: dict[str, Any]) -> Any:
    """Before a scenario: every fault off, the listener open, drag mode off, the arm still and,
    as far as an operator gets it within about 2 s, the latch clear and the arm enabled."""
    rig.fake.faults.reset()
    rig.fake.set_listening("dashboard", True)
    pending.pop("deaf_until", None)
    rig.fake.set_dragging(False)
    rig.let_go()
    for motion_id in [m for _, m in pending.get("releases", [])]:
        _release(rig, motion_id)
    pending["releases"] = []
    _wait(lambda: rig.snap().dashboard.state is LinkState.UP and rig.snap().control.at_rest, 2.0)
    out = []
    for _ in range(2):
        out = _recover(rig)
        if rig.snap().control.session_enabled and not rig.snap().control.stop.latched:
            break
    return out


def _wait(predicate: Callable[[], bool], timeout_s: float) -> bool:
    deadline = time.perf_counter() + timeout_s
    while not predicate():
        if time.perf_counter() > deadline:
            return False
        time.sleep(0.005)
    return True


def _release(rig: DragRig, motion_id: str) -> None:
    rig.release(motion_id)
    for beats in list(rig.heartbeats):
        if beats.motion_id == motion_id:
            beats.stop()
            rig.heartbeats.remove(beats)


def _service(run: Run, pending: dict[str, Any]) -> None:
    now = time.perf_counter_ns()
    deaf_until = pending.get("deaf_until")
    if deaf_until is not None and now >= deaf_until:
        run.rig.fake.set_listening("dashboard", True)
        pending.pop("deaf_until")
    releases = pending.get("releases", [])
    for item in list(releases):
        if now >= item[0]:
            releases.remove(item)
            _release(run.rig, item[1])


def run_plan(core_factory: CoreFactory, plan: Plan) -> Run:
    """Carry `plan` out on a new core and fake robot, heal, and submit Clear Stop until it is
    accepted (at most `HEAL_BOUND_S` after everything is ready). The core is stopped by the
    fixture."""
    rig = make_rig(core_factory, plan.two)
    prepare(rig, plan.two, drag=plan.drag0)
    second = None
    if plan.second:
        second = make_rig(core_factory, False)
        prepare(second, False, drag=False)
    pending: dict[str, Any] = {"goto_params": rig.plan_goto_params()}
    record = Record()
    install(rig, record)
    run = Run(plan, rig, record, time.perf_counter_ns(), [], [], second=second)
    shift_ns = 0  # the plan's lateness so far: later steps keep their spacing
    try:
        for step in plan.steps:
            target = run.t_start_ns + int(step.at_s * 1e9) + shift_ns
            while time.perf_counter_ns() < target:
                _service(run, pending)
                time.sleep(0.002)
            shift_ns += max(0, time.perf_counter_ns() - target)
            _service(run, pending)
            try:
                res = _carry_out(run, step, pending)
            except (AssertionError, ValueError) as exc:
                res = f"{type(exc).__name__}: {exc}"
            if hasattr(res, "accepted"):
                res = (res.accepted, res.code)
            run.timeline.append((run.s(time.perf_counter_ns()), step.kind, step.arg, res))
            run.look()
    finally:
        rig.stop_heartbeats()
    run.look()
    if second is not None:
        run.heal_detail["second_state"] = second.snap().state.value
        second.stop_heartbeats()
    _heal(run)
    return run


def _heal(run: Run) -> None:
    rig = run.rig
    f = rig.fake.faults
    f.reset()
    rig.fake.set_listening("dashboard", True)
    rig.fake.set_dragging(False)
    rig.let_go()
    run.t_heal_ns = time.perf_counter_ns()
    if run.shutdown_ns is not None:  # the shutdown refuses Clear Stop (ruling 129(a)): not healed
        return

    def ready() -> bool:
        snap = rig.snap()
        return (
            snap.dashboard.state is LinkState.UP
            and snap.feedback_link.state is LinkState.UP
            and snap.control.operation is None
            and (snap.control.at_rest or not rig.fake.snapshot().enabled)
        )

    if not _wait(ready, LINKS_BACK_S):
        run.heal_detail["not_ready"] = _detail(run)
        return
    run.t_ready_ns = time.perf_counter_ns()
    codes: Counter[str] = Counter()
    while time.perf_counter_ns() - run.t_ready_ns < HEAL_BOUND_S * 1e9:
        if not rig.snap().control.stop.latched:
            run.t_accepted_ns = time.perf_counter_ns()
            break
        result = rig.submit(CommandKind.CLEAR_STOP)
        if result.accepted:
            run.t_accepted_ns = time.perf_counter_ns()
            break
        codes[str(result.code)] += 1
        time.sleep(0.01)
    run.heal_codes = dict(codes)
    if run.t_accepted_ns is None:
        run.heal_detail["refused"] = _detail(run)


def _detail(run: Run) -> dict[str, Any]:
    core = run.rig.core
    snap = run.rig.snap()
    with core._state_lock:
        return {
            "phase": getattr(core._control.stop.phase, "value", None),
            "owed": core._reset_owed_locked(),
            "outstanding": str(core._disable_outstanding),
            "claims": [(c.job.command, c.job.stop_latch, c.channel) for c in core._stop_claims],
            "pending": [
                (j.command, j.stop_latch, j.stop_seq, j.stop_writes)
                for j in core._jobs.pending()
                if j.stop_latch is not None
            ],
            "drag_under_stop": str(core._drag_under_stop),
            "state": snap.state.value,
            "links": (snap.dashboard.state.value, snap.feedback_link.state.value),
            "operation": str(snap.control.operation),
        }


# -- the checks ----------------------------------------------------------------------------------


@dataclass
class Verdict:
    violations: list[str]
    counts: Counter[str]
    heal_s: float | None


def check_run(run: Run) -> Verdict:
    rig, record = run.rig, run.record
    v: list[str] = []
    counts: Counter[str] = Counter()
    received = rig.fake.received()
    stop_events = rig.stop_events(run.t_start_ns)
    # 1. claims
    for e in record.of("claim"):
        counts[f"claim {e['cmd']} on {e['ch']}"] += 1
        if e["latch"] != e["cur"] or not e["latched"]:
            v.append(f"a claim for a latch that is gone: {e}")
    # 2. writes per job, 3. first writes in order of issue
    writes: dict[tuple[Any, Any], list[dict[str, Any]]] = {}
    for e in record.of("end"):
        counts[f"end {e['cmd']} {e['ended']}"] += 1
        if e["ended"] in ("reply", "timeout", "closed"):
            writes.setdefault((e["latch"], e["seq"]), []).append(e)
    claim_t = {(e["latch"], e["seq"], e["writes"]): e["t"] for e in record.of("claim")}
    firsts: dict[Any, list[tuple[int, int, str]]] = {}
    for (latch, seq), ends in writes.items():
        if len(ends) > 2:
            v.append(f"job {(latch, seq)} written {len(ends)} times: {ends}")
        if len(ends) >= 2 and ends[0]["ended"] != "closed":
            v.append(f"job {(latch, seq)} written again after {ends[0]['ended']}: {ends}")
        t_claim = claim_t.get((latch, seq, 0), ends[0]["t"])
        firsts.setdefault(latch, []).append((t_claim, seq, ends[0]["cmd"]))
    for latch, items in firsts.items():
        items.sort()
        seqs = [seq for _, seq, _ in items]
        if seqs != sorted(seqs):
            v.append(f"latch {latch}: first writes out of the order of issue {items}")
    # 4. the reserved connection
    v += reserved_violations(received, run.plan.two)
    # 5. the fence
    servo = [r.time_ns for r in received if r.port == "motion" and r.name == "servoj"]
    streams = sorted(
        e["t"]
        for e in record.of("admit")
        if e["kind"] in ("jog_start", "run_plan") and e["accepted"]
    )
    for r in received:
        if r.port == "dashboard" and r.name == "resetrobot" and r.time_ns >= run.t_start_ns:
            before = [s for s in servo if s <= r.time_ns]
            if before and (r.time_ns - before[-1]) / 1e6 < FENCE_MIN_MS:
                v.append(f"ResetRobot() {(r.time_ns - before[-1]) / 1e6:.1f} ms after a ServoJ")
            nxt = [s for s in streams if s > r.time_ns]
            limit = nxt[0] if nxt else float("inf")
            after = [s for s in servo if r.time_ns < s < limit]
            if after:
                v.append(f"{len(after)} ServoJ after the ResetRobot() at {run.s(r.time_ns)}")
            if before and nxt:
                counts["resets between streams"] += 1
    # 6. Clear Stop admitted
    for e in record.of("admit"):
        if e["kind"] != "clear_stop" or not e["accepted"]:
            continue
        counts["clear_stop accepted"] += 1
        if any(latch == e["cur"] for _, latch in e["claims"]):
            v.append(f"Clear Stop with a claim of the latch: {e}")
        if e["owed"]:
            v.append(f"Clear Stop with the reset owed: {e}")
        if e["outstanding"]:
            v.append(f"Clear Stop with the DisableRobot() outstanding: {e}")
        if e["fresh"] and e["view_drag"] == 1 and e["view_en"] == 1 and not e["given_up"]:
            v.append(f"Clear Stop with the fresh view showing drag mode on: {e}")
        if e["fake_drag"] and e["fake_en"] and not e["given_up"]:
            on = [t for t in record.fake_drag_on_ns if t <= e["t"]]
            since_ms = (e["t"] - on[-1]) / 1e6 if on else float("inf")
            if since_ms > DRAG_SEEN_MS:
                v.append(f"Clear Stop with the fake arm enabled and in drag mode: {e}")
    # 7. Enable and Power on
    latches = [e.t_ns for e in stop_events if e.data.get("what") == "latched"]
    for name, kind in (
        ("enablerobot", "enable"),
        ("poweron", "power_on"),
        ("clearerror", "clear_error"),  # T7.8: no earlier plan drew one, so no old verdict moves
    ):
        admitted = [e for e in record.of("admit") if e["kind"] == kind and e["accepted"]]
        for e in admitted:
            counts[f"{kind} accepted{' under the latch' if e['latched'] else ''}"] += 1
            if e["latched"] and (
                e["phase"] != StopPhase.AT_REST.value or e["outstanding"] or e["restart_due"]
            ):
                v.append(f"{kind} admitted while the Stop sequence was in progress: {e}")
        for r in received:
            if r.port != "dashboard" or r.name != name or r.time_ns < run.t_start_ns:
                continue
            counts[f"{name} arrived"] += 1
            before = [e for e in admitted if e["t"] < r.time_ns]
            if not before:
                # The core sends ClearError() itself too (the Stop sequence, the alarm refresh);
                # only the operator's Clear errors needs an admission before it (T7.8).
                if name != "clearerror":
                    v.append(f"{name} at {run.s(r.time_ns)} with no admission before it")
                continue
            t_adm = before[-1]["t"]
            between = [t for t in latches if t_adm < t < r.time_ns - ARRIVAL_TOL_NS]
            if between:
                v.append(
                    f"{name} at {run.s(r.time_ns)} admitted at {run.s(t_adm)}, "
                    f"a latch at {run.s(between[0])} in between"
                )
    # 7b. T7.8: the new scenarios
    if run.shutdown_ns is not None:
        for e in record.of("admit"):
            if (
                e["accepted"]
                and e["t"] > run.shutdown_ns
                and e["kind"] not in ("stop", "motion_stop")
            ):
                v.append(f"{e['kind']} admitted after the shutdown began: {e}")
        counts["shutdown began"] += 1
    if run.second is not None:
        bad = [
            r.name
            for r in run.second.fake.received()
            if r.port == "dashboard"
            and r.name in ("resetrobot", "disablerobot", "stopdrag")
            and r.time_ns >= run.t_start_ns
        ]
        if bad:
            v.append(f"the second robot was sent {bad} by a Stop of the first")
        state = run.heal_detail.get("second_state")
        if state in ("stop_latched", "error", "disabled"):
            v.append(f"the second robot is {state} after the first one's Stop")
        counts["second robot jogged"] += 1
    # 9. a latched Stop implies `power` available (ruling 167(a)), on both robots
    for which, at_s, latched, power in run.latch_views:
        if latched and not power:
            v.append(f"the {which} robot latched at {at_s} s without `power` available")
    counts["latch views"] += len(run.latch_views)
    # 8. the heal
    heal_s = None
    if run.shutdown_ns is not None and run.t_accepted_ns is None:
        counts["shutdown: Clear Stop not healed"] += 1
    elif run.t_accepted_ns is None:
        v.append(
            f"Clear Stop not accepted within {HEAL_BOUND_S} s of everything healed: "
            f"{run.heal_codes} {run.heal_detail}"
        )
    elif run.t_ready_ns is not None:
        heal_s = (run.t_accepted_ns - run.t_ready_ns) / 1e9
    _count_reached(run, counts, stop_events)
    return Verdict(v, counts, heal_s)


def _count_reached(run: Run, counts: Counter[str], stop_events: list[Any]) -> None:
    record = run.record
    for e in stop_events:
        what, phase = e.data.get("what"), e.data.get("phase")
        counts[f"stop {what}{'' if what in ('latched', 'cleared') else ' ' + str(phase)}"] += 1
    for e in record.of("queue"):
        counts[f"queued {e['cmd']}"] += 1
        if e["put"] == "merged":
            counts[f"merged {e['cmd']}"] += 1
    for e in record.of("drop"):
        counts[f"dropped {e['cmd']} (writes {e['writes']})"] += 1
    counts["restart"] += len(record.of("restart"))
    counts["give-up"] += len(run.rig.notices("drag_on_under_stop", run.t_start_ns))
    ran = 0
    servo = [r.time_ns for r in run.rig.fake.received() if r.port == "motion"]
    for kind, t_adm, _ in run.motions:
        if any(t_adm - 50_000_000 < s < t_adm + 500_000_000 for s in servo):
            counts[f"{kind} ran"] += 1
            ran += 1
    counts["motions ran"] += ran
    # The hang's precondition (ruling 141(a)): a DisableRobot() closed on its first write, then a
    # restart of its latch while it is still queued; and the restart's disable merging into it.
    for e in record.of("end"):
        if e["cmd"] != "disablerobot" or e["ended"] != "closed" or e["writes"] != 0:
            continue
        key = (e["latch"], e["seq"])
        gone = [
            x["t"]
            for x in record.log
            if x["ev"] in ("claim", "drop")
            and (x.get("latch"), x.get("seq")) == key
            and x["t"] > e["t"]
        ]
        gone_t = min(gone) if gone else float("inf")
        restarts = [
            r["t"] for r in record.of("restart") if r["latch"] == e["latch"] and e["t"] < r["t"]
        ]
        if any(t < gone_t for t in restarts):
            counts["hang precondition (closed, then a restart while queued)"] += 1
            merged = [
                q
                for q in record.of("queue")
                if q["cmd"] == "disablerobot"
                and q["put"] == "merged"
                and q["seq"] == e["seq"]
                and e["t"] < q["t"] < gone_t
            ]
            if merged:
                counts["hang sequence (the restart's disable merged into it)"] += 1
    if run.t_ready_ns is not None and run.t_accepted_ns is not None:
        counts["healed"] += 1


def describe(run: Run, verdict: Verdict) -> str:
    """The whole timeline of a run, for a failure message."""
    t0 = run.t_start_ns
    record = [{**e, "t": run.s(e["t"])} for e in run.record.log]
    arrivals = [
        (run.s(r.time_ns), r.name, r.connection_id)
        for r in run.rig.fake.received()
        if r.port == "dashboard" and r.time_ns >= t0 and r.name not in ("robotmode", "geterrorid")
    ]
    events = [
        (run.s(e.t_ns), e.data.get("what"), e.data.get("phase")) for e in run.rig.stop_events(t0)
    ]
    body = {
        "seed": run.plan.seed,
        "profile": run.plan.profile,
        "two": run.plan.two,
        "drag0": run.plan.drag0,
        "macros": run.plan.macros,
        "violations": verdict.violations,
        "plan": [(s.at_s, s.kind, s.arg) for s in run.plan.steps],
        "timeline": run.timeline,
        "stop_events": events,
        "arrivals": arrivals,
        "record": record,
        "heal": {"codes": run.heal_codes, "detail": run.heal_detail, "heal_s": verdict.heal_s},
    }
    return json.dumps(body, default=str, indent=1)


def summary(run: Run, verdict: Verdict) -> dict[str, Any]:
    return {
        "seed": run.plan.seed,
        "profile": run.plan.profile,
        "two": run.plan.two,
        "macros": run.plan.macros,
        "violations": verdict.violations,
        "heal_s": verdict.heal_s,
        "counts": dict(verdict.counts),
    }


def run_and_check(core_factory: CoreFactory, seed: int, profile: str) -> Verdict:
    """One seed: run, check, write its summary where `STOP_RANDOM_OUT` names (if set), and fail
    with the whole timeline on any violation."""
    run = run_plan(core_factory, draw_plan(seed, profile))
    verdict = check_run(run)
    out = os.environ.get("STOP_RANDOM_OUT")
    if out:
        folder = Path(out)
        folder.mkdir(parents=True, exist_ok=True)
        (folder / f"{profile}-{seed}.json").write_text(
            json.dumps(summary(run, verdict), default=str), encoding="utf-8"
        )
    assert not verdict.violations, describe(run, verdict)
    return verdict
