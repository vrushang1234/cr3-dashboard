"""Clear Stop after an interrupted command, with the fake robot's feedback delivered late (T7.16g,
BOARD.md ruling 179).

The scene of ruling 179(a): a packet's content is older than its receipt, so a packet the robot
sampled before an interrupted command took effect, and received just after that command's reply,
must not settle the command's end (ruling 179(b): a view settles a command's end only if the
robot sent it after that end). The fake robot's `feedback_delay_s` (fake-robot.md 6) delivers
every packet a set time after it was sampled, in order, with the content and the controller
timestamp of the sampling moment: a feedback latency. Its `feedback_samples()` says when each
packet's state was read and when it was released, so a test can tell, for the view the core held
when Clear Stop was accepted, whether the robot sent it before or after the command's end.

Public interfaces only: `RobotCore.submit` and `snapshot` through the rigs of `tests/dragutil.py`,
the fake robot's `received()`, `snapshot()`, `feedback_samples()` and its faults.
"""

from __future__ import annotations

import threading
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any

from backend.core.snapshot import FeedbackView
from backend.core.state_machine import CommandKind, RobotState
from backend.sim import FakeRobot, FakeRobotConfig, FeedbackSample
from tests.conftest import CoreFactory
from tests.dragutil import DragRig, drag_rig
from tests.stopcarryutil import sleep_until_ns
from tests.support import wait_until

POLL_S = 0.002  # Clear Stop every 2 ms from the latch, as in test_clear_stop_window.py
HELD_S = 0.5  # the reply (and the effect) of the command in flight at the latch, held by the fake
NO_DRAG_AFTER_S = 1.5  # "never in drag mode without a latch", watched after Clear Stop


@dataclass(frozen=True)
class Seen:
    """The core's newest view at one moment (None: none yet)."""

    seq: int
    timestamp_ms: int
    t_rx_ns: int
    drag_status: int
    enable_status: int

    @staticmethod
    def of(view: FeedbackView | None) -> Seen | None:
        if view is None:
            return None
        packet = view.packet
        return Seen(
            view.packet_seq,
            packet.timestamp_ms,
            view.t_rx_ns,
            packet.drag_status,
            packet.enable_status,
        )


@dataclass(frozen=True)
class Try:
    """One Clear Stop: the core's newest view just before and just after the submit, and for an
    accepted one the fake's own drag mode and enable read at once after it returned."""

    t_ns: int
    done_ns: int
    accepted: bool
    code: str | None
    before: Seen | None
    after: Seen | None
    fake_dragging: bool | None = None
    fake_enabled: bool | None = None


@dataclass
class Polled:
    start_ns: int
    tries: list[Try] = field(default_factory=list)

    @property
    def accepted(self) -> Try | None:
        return next((t for t in self.tries if t.accepted), None)

    def codes(self) -> set[str | None]:
        return {t.code for t in self.tries if not t.accepted}

    def show(self, ref_ns: int) -> str:
        """The answers as runs of one code: (code, first ms, last ms, count) from `ref_ns`."""
        runs: list[list[Any]] = []
        for t in self.tries:
            code = "accepted" if t.accepted else t.code
            at = ms(t.t_ns, ref_ns)
            if runs and runs[-1][0] == code:
                runs[-1][2] = at
                runs[-1][3] += 1
            else:
                runs.append([code, at, at, 1])
        return str([tuple(r) for r in runs])


class Poller:
    """A thread that submits Clear Stop every `period_s` (paced to absolute `perf_counter`
    deadlines) from its construction until one is accepted or `timeout_s` has passed. The fake's
    drag mode is read in the same thread at once after an accepted submit, so that "accepted
    while the arm is in drag mode" is judged at the acceptance and not later."""

    def __init__(self, rig: DragRig, timeout_s: float, period_s: float = POLL_S) -> None:
        self._rig = rig
        self._period_ns = int(period_s * 1e9)
        self._timeout_s = timeout_s
        self.polled = Polled(time.perf_counter_ns())
        self._deadline_ns = self.polled.start_ns + int(timeout_s * 1e9)
        self._halt = threading.Event()
        self.error: BaseException | None = None
        self._thread = threading.Thread(target=self._run, name="test-clear-stop", daemon=True)
        self._thread.start()

    def __enter__(self) -> Poller:
        return self

    def __exit__(self, *_: object) -> None:
        self._halt.set()
        self._thread.join(5.0)

    def _run(self) -> None:
        try:
            next_ns = self.polled.start_ns
            while not self._halt.is_set() and time.perf_counter_ns() < self._deadline_ns:
                before = Seen.of(self._rig.snap().feedback)
                t_ns = time.perf_counter_ns()
                result = self._rig.submit(CommandKind.CLEAR_STOP)
                done_ns = time.perf_counter_ns()
                if result.accepted:
                    fake = self._rig.fake.snapshot()
                    after = Seen.of(self._rig.snap().feedback)
                    self.polled.tries.append(
                        Try(t_ns, done_ns, True, None, before, after, fake.dragging, fake.enabled)
                    )
                    return
                after = Seen.of(self._rig.snap().feedback)
                self.polled.tries.append(Try(t_ns, done_ns, False, result.code, before, after))
                next_ns += self._period_ns
                sleep_until_ns(next_ns)
        except BaseException as exc:  # noqa: BLE001 - raised again in the test's thread
            self.error = exc

    def result(self) -> Polled:
        """Once the thread has ended: what it saw (an accepted try or not)."""
        self._thread.join(self._timeout_s + 2.0)
        if self.error is not None:
            raise self.error
        assert not self._thread.is_alive(), "the Clear Stop poller did not end"
        return self.polled


def ms(t_ns: int, ref_ns: int) -> float:
    return round((t_ns - ref_ns) / 1e6, 2)


def drag(
    core_factory: CoreFactory,
    *,
    reserved: bool = False,
    fake_config: FakeRobotConfig | None = None,
    enable: bool = True,
    fake: FakeRobot | None = None,
) -> DragRig:
    """A drag rig (enabled unless `enable` is false); with `reserved`, the reserved Stop
    connection up and polled (as `test_clear_stop_window.py` builds it). `fake`: a fake robot
    already started, for a fault that must be in place before the core connects."""
    extra = {"reserve_stop_connection": True} if reserved else None
    kwargs: dict[str, Any] = {} if fake_config is None else {"fake_config": fake_config}
    if fake is not None:
        kwargs["fake"] = fake
    rig = drag_rig(core_factory, robot_extra=extra, enable=enable, **kwargs)
    if reserved:
        wait_until(
            lambda: rig.fake.snapshot().connections_open["dashboard"] >= 2,
            6.0,
            "the reserved Stop connection",
        )

        def polled() -> bool:
            main = {r.connection_id for r in rig.dashboard_named("geterrorid")}
            return bool({r.connection_id for r in rig.dashboard_named("robotmode")} - main)

        wait_until(polled, 4.0, "a poll on the reserved connection")
    return rig


# Before a delay is set mid-stream the core has received at least this many packets at the
# true offset (0.4 s of feedback), so that the tracker's 30 s window holds the true offset and
# the delay reads as lag (core.md 4.3).
MID_STREAM_PACKETS = 50


@dataclass(frozen=True)
class Delay:
    """A feedback delay of the fake robot: every packet `delay_s` after it was sampled, plus a
    draw from 0 to `jitter_s` (`feedback_delay_s`, `feedback_jitter_s`), order kept."""

    name: str
    delay_s: float
    jitter_s: float = 0.0

    @property
    def most_s(self) -> float:
        return self.delay_s + self.jitter_s


def set_latency(rig: DragRig, latency_s: float, jitter_s: float = 0.0) -> None:
    """MID-STREAM: once the core has received `MID_STREAM_PACKETS` packets at the true offset,
    deliver every feedback packet `latency_s` (plus a draw from 0 to `jitter_s`) after it was
    sampled, and wait until the core has a view of a packet sampled after the change (the
    stream's own gap at the change is over). The delay then reads as lag."""

    def received() -> bool:
        view = rig.snap().feedback
        return view is not None and view.packet_seq >= MID_STREAM_PACKETS

    wait_until(received, 3.0, f"{MID_STREAM_PACKETS} packets at the true offset")
    rig.fake.faults.feedback_delay_s = latency_s
    rig.fake.faults.feedback_jitter_s = jitter_s
    set_ns = time.perf_counter_ns()

    def caught_up() -> bool:
        view = rig.snap().feedback
        if view is None:
            return False
        sample = sample_of(rig, view.packet.timestamp_ms)
        return sample is not None and sample.sampled_ns > set_ns

    wait_until(caught_up, 2.0, "a view sampled after the latency was set")


def sample_of(rig: DragRig, timestamp_ms: int) -> FeedbackSample | None:
    """The fake's record of the tick whose packet carried `timestamp_ms` (the newest such)."""
    found = [s for s in rig.fake.feedback_samples() if s.timestamp_ms == timestamp_ms]
    return found[-1] if found else None


def fake_drag_on(rig: DragRig) -> bool:
    snap = rig.fake.snapshot()
    return snap.dragging and snap.enabled


def drag_without_latch(rig: DragRig, seconds: float = NO_DRAG_AFTER_S) -> int | None:
    """Watch for `seconds`: the first time (perf_counter_ns) the fake robot was in drag mode with
    the arm enabled while the core's latch was clear; None if never."""
    deadline_ns = time.perf_counter_ns() + int(seconds * 1e9)
    while time.perf_counter_ns() < deadline_ns:
        if fake_drag_on(rig) and not rig.snap().control.stop.latched:
            return time.perf_counter_ns()
        time.sleep(0.005)
    return None


@dataclass(frozen=True)
class Case:
    """What one interrupted-command run saw, in ms from the latch unless said otherwise."""

    command: str
    latency_ms: float
    polled: Polled
    latched_ns: int
    sent_ns: int  # the interrupted command's arrival at the fake
    ended_ns: int  # its held reply written (arrival + HELD_S)
    accepted: Try | None
    held: Seen | None  # the view the core held at the acceptance (the one before the submit)
    held_sample: FeedbackSample | None  # the fake's record of that view's packet
    after_sample: FeedbackSample | None  # and of the newest view just after the acceptance
    effect_ns: int | None  # the first sample after the arrival that shows the command's effect
    drag_free_ns: int | None  # drag mode with no latch seen at (None: never)
    commands: list[tuple[str, int, float]]

    @property
    def accepted_after_end_ms(self) -> float | None:
        return None if self.accepted is None else ms(self.accepted.done_ns, self.ended_ns)

    @property
    def accepted_while_dragging(self) -> bool:
        a = self.accepted
        return a is not None and bool(a.fake_dragging) and bool(a.fake_enabled)

    def settling_sample(self) -> FeedbackSample | None:
        """The fake's record of the view the core decided on: it lies between the newest view
        just before the accepted submit and the newest just after it. When they are one view
        that is it; otherwise the later one (a packet that came in between may rightly have
        settled it)."""
        a = self.accepted
        if a is None:
            return None
        if a.before is not None and a.after is not None and a.after.seq == a.before.seq:
            return self.held_sample
        return self.after_sample

    def settled_by_a_view_sent_after_the_end(self) -> bool | None:
        """Ruling 179(b): the view that let Clear Stop through (`settling_sample`) was sent, that
        is sampled by the fake, after the command's end. `ended_ns` (arrival + `HELD_S`) is never
        later than the real end but may be earlier by the fake's own lateness in waking from its
        hold (measured up to 0.15 ms); a sample taken before the first sample that shows the
        command's effect was taken before the effect, and so before the end, whatever its time.
        None: nothing was accepted."""
        sample = self.settling_sample()
        if self.accepted is None or sample is None:
            return None
        if sample.sampled_ns <= self.ended_ns:
            return False
        return self.effect_ns is None or sample.sampled_ns >= self.effect_ns

    @property
    def held_sampled_before_end(self) -> bool | None:
        s = self.held_sample
        return None if s is None else s.sampled_ns < self.ended_ns

    def describe(self) -> dict[str, Any]:
        """Everything a failure message or the measurement needs, times in ms from the latch."""
        a, h, s = self.accepted, self.held, self.held_sample
        ref = self.latched_ns
        return {
            "command": self.command,
            "latency_ms": self.latency_ms,
            "answers": self.polled.show(ref),
            "sent_ms": ms(self.sent_ns, ref),
            "ended_ms": ms(self.ended_ns, ref),
            "effect_sampled_ms": None if self.effect_ns is None else ms(self.effect_ns, ref),
            "accepted_ms": None if a is None else ms(a.done_ns, ref),
            "accepted_after_end_ms": self.accepted_after_end_ms,
            "fake_drag_at_accept": None if a is None else (a.fake_dragging, a.fake_enabled),
            "held_view": None
            if h is None
            else {
                "seq": h.seq,
                "drag_status": h.drag_status,
                "enable_status": h.enable_status,
                "rx_ms": ms(h.t_rx_ns, ref),
                "sampled_ms": None if s is None else ms(s.sampled_ns, ref),
                "released_ms": None
                if s is None or s.released_ns is None
                else ms(s.released_ns, ref),
            },
            "view_after_submit_seq": None if a is None or a.after is None else a.after.seq,
            "settling_sampled_ms": None
            if (ss := self.settling_sample()) is None
            else ms(ss.sampled_ns, ref),
            "drag_without_latch_ms": None
            if self.drag_free_ns is None
            else ms(self.drag_free_ns, ref),
            "commands": self.commands,
        }


def commands(rig: DragRig, after_ns: int) -> list[tuple[str, int, float]]:
    """Every dashboard command but the periodic queries, with its connection, ms from `after_ns`."""
    return [
        (r.name, r.connection_id, ms(r.time_ns, after_ns))
        for r in rig.dashboard_received(after_ns)
        if r.name not in ("geterrorid", "robotmode")
    ]


def _effect_ns(
    rig: DragRig, after_ns: int, ended_ns: int, shows: Callable[[FeedbackSample], bool] | None
) -> int | None:
    """The first sample after `after_ns` that `shows` the effect, once the record holds samples
    from at least 20 ms after `ended_ns`; None without `shows`."""
    if shows is None:
        return None
    wait_until(
        lambda: any(s.sampled_ns > ended_ns + 20_000_000 for s in rig.fake.feedback_samples()),
        2.0,
        "a sample after the end",
    )
    for sample in rig.fake.feedback_samples():
        if sample.sampled_ns > after_ns and shows(sample):
            return sample.sampled_ns
    return None


def interrupted_case(
    rig: DragRig,
    kind: CommandKind,
    command: str,
    latency_ms: float,
    shows_effect: Callable[[FeedbackSample], bool] | None,
    timeout_s: float,
    *,
    watch_drag: bool = True,
) -> Case:
    """`kind`'s command written and its reply (and its effect) held `HELD_S` by the fake; Stop
    pressed; Clear Stop every 2 ms from the latch until accepted or `timeout_s`. The rig is at
    rest with the latency already set. `shows_effect` tells from a sample that the command has
    taken effect, for a command the fake carries out at once before its reply (`effect_of`)."""
    rig.fake.faults.reply_delay_by_command = {command: HELD_S}
    t0 = time.perf_counter_ns()
    assert rig.submit(kind, confirmation_ok=True).accepted
    sent = rig.wait_dashboard(command, t0)
    rig.fake.faults.reply_delay_by_command = {}  # that one only
    assert rig.stop().accepted
    with Poller(rig, timeout_s) as poller:
        polled = poller.result()
    accepted = polled.accepted
    held = accepted.before if accepted is not None else None
    after = accepted.after if accepted is not None else None
    held_sample = None if held is None else sample_of(rig, held.timestamp_ms)
    after_sample = None if after is None else sample_of(rig, after.timestamp_ms)
    free_ns = drag_without_latch(rig) if watch_drag else None
    latched = rig.wait_stop_event("latched", t0)
    return Case(
        command=command,
        latency_ms=latency_ms,
        polled=polled,
        latched_ns=latched.t_ns,
        sent_ns=sent.time_ns,
        ended_ns=sent.time_ns + int(HELD_S * 1e9),
        accepted=accepted,
        held=held,
        held_sample=held_sample,
        after_sample=after_sample,
        effect_ns=_effect_ns(rig, sent.time_ns, sent.time_ns + int(HELD_S * 1e9), shows_effect),
        drag_free_ns=free_ns,
        commands=commands(rig, latched.t_ns),
    )


def start_drag_case(
    core_factory: CoreFactory,
    *,
    reserved: bool,
    ignored: bool,
    delay: Delay,
    fake_before_connect: FakeRobot | None = None,
) -> tuple[DragRig, Case]:
    """Ruling 179(a)'s scene under a feedback delay: `StartDrag()` held `HELD_S`, Stop, Clear
    Stop every 2 ms (`test_clear_stop_window.py`'s first test, with `feedback_delay_s`). The delay
    is set mid-stream (`set_latency`); or, with `fake_before_connect` (a fake robot made with
    `FAST`, not yet connected to), on that fake before the core connects, so that it is constant
    from the first packet (core.md 4.3's known limit)."""
    fake = fake_before_connect
    if fake is not None:
        fake.faults.feedback_delay_s = delay.delay_s
        fake.faults.feedback_jitter_s = delay.jitter_s
    rig = drag(core_factory, reserved=reserved, fake=fake)
    rig.fake.faults.stop_drag_ignored = ignored
    rig.wait_core_at_rest()
    if fake is None:
        set_latency(rig, delay.delay_s, delay.jitter_s)
    rig.wait_core_at_rest()
    case = interrupted_case(
        rig,
        CommandKind.DRAG_START,
        "startdrag",
        delay.most_s * 1e3,
        effect_of(CommandKind.DRAG_START),
        7.0,
    )
    return rig, case


@dataclass(frozen=True)
class Interrupted:
    """An operation whose command is in flight at the latch (as in `test_clear_stop_window.py`)."""

    kind: CommandKind
    command: str
    op: str
    end_state: RobotState

    def ends_as_specified(self, rig: DragRig) -> bool:
        """The arm as the command written leaves it (`test_clear_stop_window.py`)."""
        snap = rig.fake.snapshot()
        if self.kind is CommandKind.ENABLE:
            return snap.enabled
        if self.kind is CommandKind.POWER_ON:
            return snap.powered and not snap.enabled
        if self.kind is CommandKind.CLEAR_ERROR:
            return not snap.controller_alarms
        return snap.enabled and not snap.dragging


INTERRUPTED = [
    Interrupted(CommandKind.ENABLE, "enablerobot", "enable", RobotState.ENABLED_UNCLAIMED),
    Interrupted(CommandKind.POWER_ON, "poweron", "power_on", RobotState.DISABLED),
    Interrupted(CommandKind.CLEAR_ERROR, "clearerror", "clear_error", RobotState.DISABLED),
    Interrupted(CommandKind.DRAG_STOP, "stopdrag", "drag_stop", RobotState.ENABLED_IDLE),
]


def interrupted_rig(core_factory: CoreFactory, kind: CommandKind) -> DragRig:
    """The rig in the state where `kind` is allowed, with the arm at rest."""
    if kind is CommandKind.POWER_ON:
        rig = drag(
            core_factory,
            enable=False,
            fake_config=FakeRobotConfig(time_scale=20.0, initial_powered=False),
        )
        rig.wait_state(RobotState.POWERED_OFF)
    elif kind is CommandKind.CLEAR_ERROR:
        rig = drag(core_factory, enable=False)
        rig.fake.set_alarms(controller=[17])
        rig.wait_state(RobotState.ERROR)
    elif kind is CommandKind.ENABLE:
        rig = drag(core_factory, enable=False)
        rig.wait_state(RobotState.DISABLED)
    else:
        rig = drag(core_factory)
        rig.start_drag()
    rig.wait_core_at_rest()
    return rig


def effect_of(kind: CommandKind) -> Callable[[FeedbackSample], bool] | None:
    """From a sample: the interrupted command has taken effect. Only for the commands the fake
    carries out at once, before it writes the reply (fake-robot.md 8, 9.1): `StartDrag()`,
    `StopDrag()`, `ClearError()`. `EnableRobot()` and `PowerOn()` take effect over a time after
    the reply, so a sample that does not show their effect says nothing about the end: None."""
    if kind is CommandKind.DRAG_START:
        return lambda s: s.dragging
    if kind is CommandKind.DRAG_STOP:
        return lambda s: not s.dragging
    if kind is CommandKind.CLEAR_ERROR:
        return lambda s: not s.alarm
    return None


def other_case(core_factory: CoreFactory, item: Interrupted, delay: Delay) -> tuple[DragRig, Case]:
    """`item`'s command in flight at the latch, under a feedback latency of `latency_s`
    (`test_clear_stop_window.py`'s test of the other operation commands, with the latency)."""
    rig = interrupted_rig(core_factory, item.kind)
    set_latency(rig, delay.delay_s, delay.jitter_s)
    rig.wait_core_at_rest()
    case = interrupted_case(
        rig,
        item.kind,
        item.command,
        delay.most_s * 1e3,
        effect_of(item.kind),
        4.0,
        watch_drag=item.kind is CommandKind.DRAG_STOP,
    )
    return rig, case
