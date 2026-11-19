"""Public records of the fake robot: configuration, recorded commands and the state snapshot."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Literal

from backend.sim.kinematics import EulerConvention

__all__ = ["FakeRobotConfig", "FakeRobotSnapshot", "PortName", "ReceivedCommand"]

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
