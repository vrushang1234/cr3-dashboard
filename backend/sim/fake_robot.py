"""The public `FakeRobot` class (fake-robot.md section 2)."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Literal

from backend.sim.faults import Faults
from backend.sim.kinematics import ArmModel, Pose
from backend.sim.records import (
    FakeRobotConfig,
    FakeRobotSnapshot,
    FeedbackSample,
    PortName,
    ReceivedCommand,
)
from backend.sim.server import RobotServer
from backend.sim.state import RobotState

__all__ = ["FakeRobot"]

_DEFAULT_URDF = Path(__file__).resolve().parents[2] / "third_party/dobot/ros-6axis/cr3_robot.urdf"


class FakeRobot:
    """A fake CR3 controller listening on three localhost TCP ports."""

    def __init__(self, config: FakeRobotConfig | None = None) -> None:
        self._config = config if config is not None else FakeRobotConfig()
        urdf = self._config.urdf_path if self._config.urdf_path is not None else _DEFAULT_URDF
        self._model = ArmModel.from_urdf(urdf, convention=self._config.euler_convention)
        self._faults = Faults()
        self._state = RobotState(
            joints_deg=self._config.initial_joints_deg,
            limits_deg=self._model.joint_limits_deg,
            powered=self._config.initial_powered,
            enabled=self._config.initial_enabled,
            speed_ratio=self._config.studio_speed_ratio,
            soft_limits_deg=self._config.joint_limits_deg,
        )
        self._server = RobotServer(self._config, self._state, self._model, self._faults)

    # -- lifecycle -----------------------------------------------------------------------------

    def start(self) -> None:
        """Open the three ports; returns once all of them are listening."""
        self._server.start()

    def stop(self) -> None:
        """Close every socket and join every thread. Idempotent."""
        self._server.stop()

    def __enter__(self) -> FakeRobot:
        self.start()
        return self

    def __exit__(self, *exc_info: object) -> None:
        self.stop()

    # -- addresses -----------------------------------------------------------------------------

    @property
    def host(self) -> str:
        return self._config.host

    @property
    def dashboard_port(self) -> int:
        return self._server.port_of("dashboard")

    @property
    def motion_port(self) -> int:
        return self._server.port_of("motion")

    @property
    def feedback_port(self) -> int:
        return self._server.port_of("feedback")

    @property
    def faults(self) -> Faults:
        return self._faults

    # -- observation ---------------------------------------------------------------------------

    def snapshot(self) -> FakeRobotSnapshot:
        """A consistent copy of the state."""
        state = self._state
        # Looks at every socket for a closed peer: system calls, so before the state lock, which
        # the tick thread needs every 8 ms.
        connections_open = self._server.connections_open()
        gripper = self._server.gripper.view()  # its own lock; also taken before the state lock
        with state.lock:
            state.settle()
            joints = state.joints_deg
            tool = state.tool_frames[state.tool_index]
            user = state.user_frames[state.user_index]
            servoj_total, last_servoj_ns, accepted, ignored, outcome = self._server.servo_stats()
            return FakeRobotSnapshot(
                joints_deg=joints,
                joint_speeds_deg_s=state.speeds_deg_s,
                tool_pose=self._model.fk(joints, tool=tool, user=user).as_tuple(),
                robot_mode=state.mode(drag_reported=not self._faults.drag_mode_not_reported),
                powered=state.powered,
                enabled=state.enabled,
                dragging=state.dragging,
                queue_running=state.queue_running,
                paused=state.paused,
                controller_alarms=state.controller_alarms,
                servo_alarms=state.servo_alarms,  # type: ignore[arg-type]
                speed_ratio=state.speed_ratio,
                digital_inputs=state.digital_inputs,
                digital_outputs=state.digital_outputs,
                user_index=state.user_index,
                tool_index=state.tool_index,
                payload=state.payload,
                connections_open=connections_open,
                connections_total=self._server.connections_total(),
                packets_sent_total=self._server.packets_sent_total(),
                feedback_silences=self._server.feedback_silences(),
                unmodelled_commands=self._server.unmodelled(),
                servo_target_deg=state.servo_target_deg,
                servoj_total=servoj_total,
                last_servoj_ns=last_servoj_ns,
                servoj_accepted_total=accepted,
                servoj_ignored_total=ignored,
                last_servoj_outcome=outcome,
                modbus_masters=tuple(  # type: ignore[arg-type]
                    held is not None for held in state.modbus_slaves
                ),
                gripper_opening_permille=gripper.opening_permille,
                gripper_initialised=gripper.initialised,
                gripper_state=gripper.state,
                gripper_force=gripper.force,
                gripper_reference=gripper.reference,
                gripper_object_permille=gripper.object_permille,
                gripper_writes_total=gripper.writes_total,
                gripper_forbidden_writes=gripper.forbidden_writes,
            )

    def received(self) -> tuple[ReceivedCommand, ...]:
        """Every command since start() or clear_received()."""
        return self._server.received()

    def feedback_samples(self) -> tuple[FeedbackSample, ...]:
        """The newest feedback ticks (at most 1024), oldest first: when each packet's state was
        read and when it was released to the connections (`FeedbackSample`)."""
        return self._server.feedback_samples()

    def clear_received(self) -> None:
        self._server.clear_received()

    # -- connections ---------------------------------------------------------------------------

    def set_listening(self, port: PortName, listening: bool) -> None:
        """False: new connections are refused. True: listen again on the same port number."""
        self._server.set_listening(port, listening)

    def drop_connections(self, port: PortName) -> None:
        """Close every open connection on `port`."""
        self._server.drop_connections(port)

    def drop_connection(self, port: PortName, connection_id: int) -> None:
        """Close only the connection of `port` numbered `connection_id` (as in `received()`).

        A test aid beyond fake-robot.md section 2 (in-process only, no control-API operation).
        """
        self._server.drop_connections(port, connection_id)

    def send_unsolicited(self, port: Literal["dashboard", "motion"], data: bytes) -> int:
        """Write `data` as it is, unasked, to every open connection on `port` (a stray or
        malformed reply); returns how many connections it reached.

        A test aid beyond fake-robot.md section 2 (in-process only, no control-API operation).
        """
        return self._server.send_unsolicited(port, data)

    # -- state ---------------------------------------------------------------------------------

    def set_joints(self, joints_deg: Sequence[float]) -> None:
        """Place the arm instantly; values outside the URDF limits raise ValueError."""
        self._state.set_joints(joints_deg)

    def set_joint_speeds(self, speeds_deg_s: Sequence[float]) -> None:
        """Make the joints drift at constant speeds until a limit stops them."""
        self._state.set_joint_speeds(speeds_deg_s)

    def set_power(self, *, powered: bool, enabled: bool) -> None:
        self._state.set_power(powered=powered, enabled=enabled)

    def set_alarms(
        self,
        controller: Sequence[int] = (),
        servo: Mapping[int, Sequence[int]] | None = None,
    ) -> None:
        """Replace both alarm lists; servo maps a joint number 1-6 to its ids."""
        self._state.set_alarms(controller, servo)

    def set_digital_inputs(self, mask: int) -> None:
        self._state.set_digital_inputs(mask)

    def set_digital_outputs(self, mask: int) -> None:
        self._state.set_digital_outputs(mask)

    def define_frame(self, kind: Literal["user", "tool"], index: int, pose: Pose) -> None:
        """Define user or tool frame `index` (1-9); index 0 may not be redefined."""
        self._state.define_frame(kind, index, pose)

    def select_frames(self, *, user_index: int, tool_index: int) -> None:
        self._state.select_frames(user_index=user_index, tool_index=tool_index)

    def set_payload(
        self, load_kg: float, center_x_mm: float, center_y_mm: float, center_z_mm: float
    ) -> None:
        self._state.set_payload(load_kg, center_x_mm, center_y_mm, center_z_mm)

    def set_speed_ratio(self, percent: float) -> None:
        self._state.set_speed_ratio(percent)

    def press_estop(self) -> None:
        """The physical E-stop: powered off, disabled, controller alarm 116 (which ClearError
        cannot remove until `release_estop`)."""
        self._state.press_estop()

    def release_estop(self) -> None:
        self._state.release_estop()

    def set_queue(self, *, running: bool, paused: bool) -> None:
        """Set the command queue flags directly, as if done from DobotStudio Pro."""
        self._state.set_queue(running=running, paused=paused)

    def set_demo_motion(self, enabled: bool) -> None:
        """Joints follow `initial + 5 deg * sin(2 pi t / T_j)`; False stops it."""
        self._server.set_demo_motion(enabled)

    def set_dragging(self, dragging: bool) -> None:
        """Switch drag mode on or off directly, as if done from elsewhere (the hand on the arm)."""
        self._state.set_dragging(dragging)

    def leak_modbus_masters(self, count: int) -> None:
        """Allocate `count` more Modbus masters (0 to 5, lowest free indexes first), as a
        crashed client would have left them. ValueError if more than the free slots."""
        self._state.leak_modbus_masters(count, self._config.gripper_slave_id)

    def set_gripper_object(self, width_permille: int | None) -> None:
        """An object of that width (0 to 1000 per mille) between the jaws; None removes it."""
        self._server.gripper.set_object(width_permille)

    def reset_gripper(self) -> None:
        """As after a power cycle of the gripper: not initialised, nothing held."""
        self._server.gripper.reset()
