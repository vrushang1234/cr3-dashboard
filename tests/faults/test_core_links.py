"""T2.7 criteria 5 to 7: every link reason of core.md 4.2 by its fault, with recovery."""

from __future__ import annotations

import threading
import time
from collections.abc import Callable, Iterator
from contextlib import contextmanager

import pytest

from backend.core.snapshot import LinkState, RobotSnapshot, link_message
from backend.core.state_machine import RobotState
from backend.sim import FakeRobot, FakeRobotConfig, TcpModeFault
from tests.conftest import CoreFactory, CoreRig
from tests.support import wait_until

# Windows reports a connection to a closed port as a timeout after about 2 s (CLAUDE.md).
REFUSED = ("refused", "timeout")


def snap(rig: CoreRig) -> RobotSnapshot:
    return rig.core.snapshot()


def wait_state(rig: CoreRig, state: RobotState, timeout_s: float = 3.0) -> None:
    wait_until(lambda: snap(rig).state is state, timeout_s, f"state {state.value}")


def up(rig: CoreRig, timeout_s: float = 3.0) -> None:
    wait_until(
        lambda: (
            snap(rig).dashboard.state is LinkState.UP
            and snap(rig).feedback_link.state is LinkState.UP
        ),
        timeout_s,
        "both links up",
    )


@contextmanager
def reasons_seen(rig: CoreRig) -> Iterator[Callable[[], set[tuple[str, str | None]]]]:
    """Every (link, reason) pair the snapshot shows while the block runs (fast polling)."""
    stop = threading.Event()
    seen: set[tuple[str, str | None]] = set()

    def poll() -> None:
        while not stop.is_set():
            s = snap(rig)
            for name, link in (("dashboard", s.dashboard), ("feedback", s.feedback_link)):
                if link.state is not LinkState.UP:
                    seen.add((name, link.reason))
            time.sleep(0.001)

    thread = threading.Thread(target=poll, daemon=True)
    thread.start()
    try:
        yield lambda: set(seen)
    finally:
        stop.set()
        thread.join(timeout=3)


def test_before_the_first_attempt_the_reason_is_starting(core_factory: CoreFactory) -> None:
    rig = core_factory(start=False)
    s = snap(rig)
    assert s.state is RobotState.DISCONNECTED
    assert s.dashboard.reason == "starting"
    assert s.feedback_link.reason == "starting"
    assert s.message == "Connecting to the robot."
    assert s.motion_link.state is LinkState.OFF
    assert s.motion_link.reason == "not_needed"
    assert link_message("not_needed", host="h", port=1) == ""


@pytest.mark.parametrize("port", ["dashboard", "feedback"])
def test_a_closed_port_is_refused_and_recovers(core_factory: CoreFactory, port: str) -> None:
    rig = core_factory(start=False)
    rig.fake.set_listening(port, False)  # type: ignore[arg-type]
    rig.core.start()
    link = lambda: snap(rig).dashboard if port == "dashboard" else snap(rig).feedback_link  # noqa: E731
    wait_until(lambda: link().reason in REFUSED, 8.0, "a refusal")
    other = (
        (lambda: snap(rig).feedback_link) if port == "dashboard" else (lambda: snap(rig).dashboard)
    )
    wait_until(lambda: other().state is LinkState.UP, 8.0, "the other link up")
    s = snap(rig)
    assert s.state is RobotState.DISCONNECTED
    assert s.reason == link().reason
    number = rig.fake.dashboard_port if port == "dashboard" else rig.fake.feedback_port
    if link().reason == "refused":
        assert s.message == link_message("refused", host="127.0.0.1", port=number)
    rig.fake.set_listening(port, True)  # type: ignore[arg-type]
    wait_state(rig, RobotState.DISABLED, 8.0)
    assert snap(rig).dashboard.reason is None
    assert snap(rig).feedback_link.reason is None


def test_retry_delays_are_0_2_0_5_1_2_2_seconds(core_factory: CoreFactory) -> None:
    """The back-off is the wait between the end of one failed attempt and the next attempt.

    On Windows a connect to a closed port takes about 2 s to fail, so attempts are far apart in
    wall-clock time. The test therefore measures, for each failed attempt, the time from the
    moment the failure was published to the published `next_attempt_ns` (both on the
    `perf_counter_ns` clock), which is independent of how long the connect itself took.
    """
    rig = core_factory(start=False)
    rig.fake.set_listening("dashboard", False)
    first_seen: dict[int, tuple[int, int]] = {}
    stop = threading.Event()

    def poll() -> None:
        while not stop.is_set():
            link = snap(rig).dashboard
            seen_ns = time.perf_counter_ns()
            if link.next_attempt_ns is not None and link.attempts not in first_seen:
                first_seen[link.attempts] = (seen_ns, link.next_attempt_ns)
            time.sleep(0.001)

    thread = threading.Thread(target=poll, daemon=True)
    thread.start()
    rig.core.start()
    try:
        # six failures take up to 6 x 2 s of connecting plus 5.7 s of waiting on Windows
        wait_until(
            lambda: len(first_seen) >= 6,
            40.0,
            "six failed attempts",
        )
    finally:
        stop.set()
        thread.join(timeout=3)
    waits = [(nxt - seen) / 1e9 for _, (seen, nxt) in sorted(first_seen.items())][:5]
    for got, want in zip(waits, (0.2, 0.5, 1.0, 2.0, 2.0), strict=True):
        # `seen` is when the poll first saw the failure, at most a few ms after it happened
        assert want - 0.15 <= got <= want + 0.05, waits
    assert snap(rig).dashboard.next_attempt_ns is not None


def test_the_two_links_recover_independently(core_factory: CoreFactory) -> None:
    rig = core_factory()
    up(rig)
    rig.fake.set_listening("feedback", False)
    rig.fake.drop_connections("feedback")
    wait_until(lambda: snap(rig).feedback_link.state is not LinkState.UP, 3.0)
    assert snap(rig).dashboard.state is LinkState.UP  # the other link is untouched
    assert snap(rig).state is RobotState.DISCONNECTED
    rig.fake.set_listening("feedback", True)
    wait_state(rig, RobotState.DISABLED, 8.0)
    rig.fake.set_listening("dashboard", False)
    rig.fake.drop_connections("dashboard")
    wait_until(lambda: snap(rig).dashboard.state is not LinkState.UP, 4.0)
    assert snap(rig).feedback_link.state is LinkState.UP
    rig.fake.set_listening("dashboard", True)
    wait_state(rig, RobotState.DISABLED, 8.0)


def test_the_robot_closing_the_connections_is_closed_by_robot(core_factory: CoreFactory) -> None:
    rig = core_factory(alarm_refresh_s=0.5)
    up(rig)
    with reasons_seen(rig) as seen:
        rig.fake.drop_connections("dashboard")
        rig.fake.drop_connections("feedback")
        wait_until(
            lambda: (
                ("dashboard", "closed_by_robot") in seen()
                and ("feedback", "closed_by_robot") in seen()
            ),
            4.0,
        )
        up(rig, 6.0)
    assert snap(rig).state is RobotState.DISABLED


@pytest.mark.parametrize("fault", ["error_reply", "error_reply_bare", "close_on_connect"])
@pytest.mark.parametrize("when", ["at_start", "mid_session"])
def test_not_in_tcp_mode_in_every_form_and_recovery(
    core_factory: CoreFactory, fault: str, when: str
) -> None:
    mode = TcpModeFault(fault)
    rig = core_factory(start=False)
    if when == "at_start":
        rig.fake.faults.tcp_mode = mode
        rig.core.start()
    else:
        rig.core.start()
        wait_state(rig, RobotState.DISABLED)
        rig.fake.faults.tcp_mode = mode
        rig.fake.drop_connections("dashboard")
    wait_state(rig, RobotState.NOT_IN_TCP_MODE, 5.0 if when == "mid_session" else 3.0)
    s = snap(rig)
    expected = "tcp_mode_closed" if mode is TcpModeFault.CLOSE_ON_CONNECT else "tcp_mode_reply"
    assert s.dashboard.reason == expected
    assert s.message == link_message(expected, host="127.0.0.1", port=rig.fake.dashboard_port)
    assert s.message.startswith("The robot is not in TCP/IP mode")
    rig.fake.faults.tcp_mode = TcpModeFault.NONE
    started = time.perf_counter()
    wait_state(rig, RobotState.DISABLED, 3.0)
    assert time.perf_counter() - started < 3.0


def test_a_silent_robot_is_a_reply_timeout_and_recovers(core_factory: CoreFactory) -> None:
    rig = core_factory(start=False)
    rig.fake.faults.silent_commands = frozenset({"robotmode"})
    rig.core.start()
    with reasons_seen(rig) as seen:
        wait_until(lambda: ("dashboard", "reply_timeout") in seen(), 6.0, "reply_timeout")
    assert link_message("reply_timeout", host="h", port=7).startswith(
        "The robot stopped answering on port 7."
    )
    rig.fake.faults.silent_commands = frozenset()
    wait_state(rig, RobotState.DISABLED, 8.0)


@pytest.mark.parametrize(
    "raw",
    [b"garbage;", b"0,{4},WrongCommand();"],
    ids=["malformed", "echo_mismatch"],
)
def test_an_answer_that_is_not_understood_is_protocol_error(
    core_factory: CoreFactory, raw: bytes
) -> None:
    rig = core_factory(start=False)
    rig.fake.faults.raw_reply_by_command = {"robotmode": raw}
    rig.core.start()
    wait_until(lambda: snap(rig).dashboard.reason == "protocol_error", 4.0, "protocol_error")
    assert snap(rig).message == link_message(
        "protocol_error", host="127.0.0.1", port=rig.fake.dashboard_port
    )
    rig.fake.faults.raw_reply_by_command = {}
    wait_state(rig, RobotState.DISABLED, 8.0)


def test_a_feedback_stream_that_never_starts_stalls(core_factory: CoreFactory) -> None:
    rig = core_factory(start=False)
    rig.fake.faults.feedback_silent = True
    rig.core.start()
    wait_until(
        lambda: snap(rig).feedback_link.reason == "stream_stalled",
        4.0,
        "stalled (1.0 s for the first byte)",
    )
    assert snap(rig).state is RobotState.DISCONNECTED
    rig.fake.faults.feedback_silent = False
    wait_state(rig, RobotState.DISABLED, 8.0)


def test_a_feedback_stream_that_stops_stalls_within_a_second(core_factory: CoreFactory) -> None:
    rig = core_factory()
    up(rig)
    started = time.perf_counter()
    rig.fake.faults.feedback_silent = True
    wait_until(lambda: snap(rig).feedback_link.reason == "stream_stalled", 2.0, "stalled")
    assert time.perf_counter() - started < 1.0  # 0.25 s of silence
    rig.fake.faults.feedback_silent = False
    wait_state(rig, RobotState.DISABLED, 8.0)


def test_bytes_without_a_valid_packet_are_stream_invalid(core_factory: CoreFactory) -> None:
    rig = core_factory(start=False)
    rig.fake.faults.feedback_corrupt_every = 1
    rig.core.start()
    wait_until(lambda: snap(rig).feedback_link.reason == "stream_invalid", 5.0, "stream_invalid")
    assert snap(rig).message == link_message(
        "stream_invalid", host="127.0.0.1", port=rig.fake.feedback_port
    )
    rig.fake.faults.feedback_corrupt_every = None
    wait_state(rig, RobotState.DISABLED, 8.0)


def test_the_shutdown_reason_after_stop(core_factory: CoreFactory) -> None:
    rig = core_factory()
    up(rig)
    rig.core.stop()
    s = snap(rig)
    assert s.state is RobotState.DISCONNECTED
    assert s.dashboard.reason == "shutdown"
    assert s.feedback_link.reason == "shutdown"
    assert s.message == "The dashboard is shutting down."


def test_a_link_loss_resets_the_session_epoch_counter_stays_consistent(
    core_factory: CoreFactory,
) -> None:
    rig = core_factory()
    up(rig)
    epoch = snap(rig).control.session_epoch
    rig.fake.drop_connections("feedback")
    wait_until(lambda: snap(rig).feedback_link.state is not LinkState.UP, 3.0)
    up(rig, 8.0)
    assert (
        snap(rig).control.session_epoch >= epoch + 1
    )  # core.md 7.5: losing a link is a session reset


# -- criterion 7: robot identity and external control ---------------------------------------------


def test_a_wrong_robot_type_is_wrong_robot_and_read_only(core_factory: CoreFactory) -> None:
    rig = core_factory(fake_config=FakeRobotConfig(robot_type=5))
    wait_state(rig, RobotState.WRONG_ROBOT)
    s = snap(rig)
    assert s.message.startswith("The robot reports type 5 (")
    assert (
        s.message.endswith(
            "but the configuration says CR3. The dashboard stays read-only. Correct config.yaml and restart."  # noqa: E501
        )
        or "CR3" in s.message
    )
    assert {r.name for r in rig.fake.received()} <= {"robotmode", "geterrorid"}


@pytest.mark.parametrize(
    ("setup", "state", "reason"),
    [
        ("powered_off", RobotState.POWERED_OFF, None),
        ("enabled", RobotState.ENABLED_UNCLAIMED, None),
        ("moving", RobotState.EXTERNAL_CONTROL, "moved_elsewhere"),
        ("alarm", RobotState.ERROR, None),
    ],
)
def test_robot_modes_give_their_states_and_leave_again(
    core_factory: CoreFactory, setup: str, state: RobotState, reason: str | None
) -> None:
    rig = core_factory()
    wait_state(rig, RobotState.DISABLED)
    fake: FakeRobot = rig.fake
    if setup == "powered_off":
        fake.set_power(powered=False, enabled=False)
    elif setup == "enabled":
        fake.set_power(powered=True, enabled=True)
    elif setup == "moving":
        fake.set_power(powered=True, enabled=True)
        wait_state(rig, RobotState.ENABLED_UNCLAIMED)
        fake.set_joint_speeds((1.0, 0, 0, 0, 0, 0))
    elif setup == "alarm":
        fake.set_alarms(controller=[17])
    wait_state(rig, state, 3.0)
    assert snap(rig).reason == reason
    if setup == "moving":
        assert snap(rig).message.startswith(
            "Something other than this dashboard is controlling the robot"
        )
        fake.set_joint_speeds((0.0,) * 6)
        wait_state(rig, RobotState.ENABLED_UNCLAIMED, 3.0)
    elif setup == "alarm":
        fake.set_alarms()
        wait_state(rig, RobotState.DISABLED, 3.0)
    else:
        fake.set_power(powered=True, enabled=False)
        wait_state(rig, RobotState.DISABLED, 3.0)
