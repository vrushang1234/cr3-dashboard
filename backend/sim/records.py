"""Public records of the fake robot: configuration, recorded commands and the state snapshot."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Literal

from backend.sim.kinematics import EulerConvention

__all__ = [
    "FakeRobotConfig",
    "FakeRobotSnapshot",
    "FeedbackSample",
    "PortName",
    "ReceivedCommand",
]

PortName = Literal["dashboard", "motion", "feedback"]


@dataclass(frozen=True)
class FakeRobotConfig:
    """Everything fixed at construction (fake-robot.md section 2)."""

    host: str = "127.0.0.1"
    dashboard_port: int = 0
    motion_port: int = 0
    feedback_port: int = 0
    robot_type: int = 3
    feedback_period_s: float = 0.008
    urdf_path: Path | None = None  # None: third_party/dobot/ros-6axis/cr3_robot.urdf
    euler_convention: EulerConvention = EulerConvention.XYZ_FIXED
    initial_joints_deg: tuple[float, float, float, float, float, float] = (
        106.075073,
        2.879166,
        68.326088,
        16.651398,
        -96.545937,
        78.707039,
    )
    initial_powered: bool = True
    initial_enabled: bool = False
    studio_speed_ratio: float = 50.0  # the global speed ratio "set in DobotStudio Pro"
    quaternion_populated: bool = True  # False: both quaternion fields are all zeros
    clock_start_ms: int | None = None  # None: the host's Unix time in ms at start()
    time_scale: float = 1.0  # slow operations take (real duration / time_scale)
    # The controller's soft limits for the ServoJ follower: six (lower, upper) pairs, or None for
    # the URDF limits.
    joint_limits_deg: tuple[tuple[float, float], ...] | None = None
    servo_speed_limit_deg_s: float = 180.0  # ServoJ overspeed: alarm 48 + (joint - 1)
    # The gripper (fake-robot.md 9.3). The jaws' physical opening runs from 0 (closed) to 1000
    # (open); the position registers hold it, or 1000 minus it when `gripper_open_at_1000` is false.
    gripper_open_at_1000: bool = True
    gripper_init_direction: int = 0  # register 769: 0 initialises toward open, 1 toward closed
    gripper_slave_id: int = 1  # the Modbus slave id the gripper answers to
    gripper_initialised: bool = False  # its state at start


@dataclass(frozen=True)
class FeedbackSample:
    """One feedback tick as the fake robot sampled and released it (`FakeRobot.feedback_samples`).

    The packet of tick `tick` carries `timestamp_ms` and the state read at `sampled_ns`; it was
    released for writing to every open feedback connection at `released_ns` (None: not yet, it
    is still held by `feedback_delay_s` or `feedback_pause_s`). Times are the fake robot's own
    `time.perf_counter_ns()`, as in `ReceivedCommand.time_ns`. With `feedback_repeat` the bytes
    written are a copy of an older packet; the sample still describes the tick's own reading."""

    tick: int  # 0, 1, 2 ... since start()
    timestamp_ms: int  # the controller timestamp the tick computed
    sampled_ns: int  # when the state was read, under the state lock
    released_ns: int | None  # when the packet was handed to the connections
    dragging: bool  # the state at `sampled_ns`, as the packet's flags show it
    enabled: bool
    powered: bool
    alarm: bool  # any controller or servo alarm (`error_status` 1)


@dataclass(frozen=True)
class ReceivedCommand:
    """One command as the fake robot received it."""

    port: Literal["dashboard", "motion"]
    connection_id: int  # 1, 2, 3 ... in order of acceptance, per port
    text: str  # one command exactly as received, surrounding whitespace removed
    name: str  # text before the first '(', lower-cased
    time_ns: int  # time.perf_counter_ns() when the command was complete


@dataclass(frozen=True)
class FakeRobotSnapshot:
    """A consistent copy of the fake robot's state."""

    joints_deg: tuple[float, float, float, float, float, float]
    joint_speeds_deg_s: tuple[float, float, float, float, float, float]
    tool_pose: tuple[float, float, float, float, float, float]  # what feedback reports
    robot_mode: int
    powered: bool
    enabled: bool
    dragging: bool
    queue_running: bool
    paused: bool
    controller_alarms: tuple[int, ...]
    servo_alarms: tuple[
        tuple[int, ...],
        tuple[int, ...],
        tuple[int, ...],
        tuple[int, ...],
        tuple[int, ...],
        tuple[int, ...],
    ]
    speed_ratio: float
    digital_inputs: int
    digital_outputs: int
    user_index: int
    tool_index: int
    payload: tuple[float, float, float, float]  # load_kg, center_x_mm, center_y_mm, center_z_mm
    connections_open: Mapping[str, int]  # keys "dashboard", "motion", "feedback"
    connections_total: Mapping[str, int]  # accepted since start(), including closed ones
    packets_sent_total: int
    # Every silence of at least 0.1 s on a feedback connection, newest last, at most 64, as
    # (connection number as in `connections_total`, seconds, writes made on the connection before
    # it, "write" | "close"). A silence runs from the accept (or the previous write) to the write
    # that ended it, or to the close of the connection by the fake robot; all by the fake
    # robot's own perf_counter.
    feedback_silences: tuple[tuple[int, float, int, str], ...]
    unmodelled_commands: tuple[str, ...]
    # ServoJ follower (M5). `servo_target_deg` is the target the follower is chasing (None when
    # there is none). `servoj_total` counts every ServoJ received on the motion port (accepted,
    # ignored, malformed or answered with an error), `last_servoj_ns` is the perf_counter_ns of the
    # newest (the `time_ns` of its `received()` record; None before the first), and
    # `servoj_accepted_total` / `servoj_ignored_total` count what the follower did with the ones
    # that took effect (an ignored command, an overspeed alarm, a rejected one or a fault-answered
    # one is not accepted). `last_servoj_outcome` is "accepted", "ignored", "overspeed",
    # "rejected" (error reply of the argument rules), "fault_error" (servoj_error_after) or ""
    # before the first. A delayed command (`follower_delay_s`) is counted in `servoj_total` when it
    # arrives and in the others when it takes effect.
    servo_target_deg: tuple[float, float, float, float, float, float] | None = None
    servoj_total: int = 0
    last_servoj_ns: int | None = None
    servoj_accepted_total: int = 0
    servoj_ignored_total: int = 0
    last_servoj_outcome: str = ""
    # Phase 4 (fake-robot.md 9.2): which of the five Modbus master slots are allocated, by index.
    # They belong to the controller and outlive every connection.
    modbus_masters: tuple[bool, bool, bool, bool, bool] = (False, False, False, False, False)
    # Phase 4 (fake-robot.md 9.3): the gripper. `gripper_opening_permille` is the jaws' physical
    # opening (0 closed .. 1000 open); `gripper_state` is register 513 (0 moving or initialising,
    # 1 at the reference, 2 caught, 3 dropped); `gripper_initialised` is register 512 (false while
    # initialising); `gripper_reference` is register 259 as last written.
    gripper_opening_permille: int = 0
    gripper_initialised: bool = False
    gripper_state: int = 1
    gripper_force: int = 50
    gripper_reference: int = 0
    gripper_object_permille: int | None = None
    gripper_writes_total: int = 0  # SetHoldRegs that reached the gripper
    gripper_forbidden_writes: int = 0  # register writes other than 256 (with 1), 257 and 259
