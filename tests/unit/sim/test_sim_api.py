"""T1.2b criterion 1: the public API is exactly that of fake-robot.md section 2."""

import dataclasses
import inspect

import backend.sim as sim
from backend.sim import (
    EchoStyle,
    FakeRobot,
    FakeRobotConfig,
    FakeRobotSnapshot,
    Faults,
    IkFailureMode,
    MultiClientPolicy,
    ReceivedCommand,
    TcpModeFault,
)
from backend.sim.kinematics import EulerConvention


def test_exported_names() -> None:
    assert set(sim.__all__) == {
        "EchoStyle",
        "FakeRobot",
        "FakeRobotConfig",
        "FakeRobotSnapshot",
        "Faults",
        "FeedbackSample",
        "IkFailureMode",
        "MultiClientPolicy",
        "PortName",
        "ReceivedCommand",
        "ServoJReply",
        "TcpModeFault",
    }
    for name in sim.__all__:
        assert hasattr(sim, name)


def test_enum_members_and_values() -> None:
    assert {m.name: m.value for m in TcpModeFault} == {
        "NONE": "none",
        "CLOSE_ON_CONNECT": "close_on_connect",
        "ERROR_REPLY": "error_reply",
        "ERROR_REPLY_BARE": "error_reply_bare",
    }
    assert {m.name: m.value for m in MultiClientPolicy} == {
        "ALLOW": "allow",
        "CLOSE_NEW": "close_new",
        "DROP_OLD": "drop_old",
    }
    assert {m.name: m.value for m in EchoStyle} == {"EXACT": "exact", "NORMALISED": "normalised"}
    assert {m.name: m.value for m in IkFailureMode} == {
        "ERROR_ONLY": "error_only",
        "ERROR_AND_ALARM": "error_and_alarm",
    }


def test_config_fields_and_defaults() -> None:
    fields = {f.name: f for f in dataclasses.fields(FakeRobotConfig)}
    assert list(fields) == [
        "host",
        "dashboard_port",
        "motion_port",
        "feedback_port",
        "robot_type",
        "feedback_period_s",
        "urdf_path",
        "euler_convention",
        "initial_joints_deg",
        "initial_powered",
        "initial_enabled",
        "studio_speed_ratio",
        "quaternion_populated",
        "clock_start_ms",
        "time_scale",
        "joint_limits_deg",
        "servo_speed_limit_deg_s",
        "gripper_open_at_1000",
        "gripper_init_direction",
        "gripper_slave_id",
        "gripper_initialised",
    ]
    config = FakeRobotConfig()
    assert (config.host, config.dashboard_port, config.motion_port, config.feedback_port) == (
        "127.0.0.1",
        0,
        0,
        0,
    )
    assert config.robot_type == 3
    assert config.feedback_period_s == 0.008
    assert config.urdf_path is None
    assert config.euler_convention is EulerConvention.XYZ_FIXED
    assert config.initial_joints_deg == (
        106.075073,
        2.879166,
        68.326088,
        16.651398,
        -96.545937,
        78.707039,
    )
    assert (config.initial_powered, config.initial_enabled) == (True, False)
    assert config.studio_speed_ratio == 50.0
    assert config.quaternion_populated is True
    assert config.clock_start_ms is None
    assert config.time_scale == 1.0
    assert config.__dataclass_params__.frozen  # type: ignore[attr-defined]


def test_record_fields() -> None:
    assert [f.name for f in dataclasses.fields(ReceivedCommand)] == [
        "port",
        "connection_id",
        "text",
        "name",
        "time_ns",
    ]
    assert [f.name for f in dataclasses.fields(FakeRobotSnapshot)] == [
        "joints_deg",
        "joint_speeds_deg_s",
        "tool_pose",
        "robot_mode",
        "powered",
        "enabled",
        "dragging",
        "queue_running",
        "paused",
        "controller_alarms",
        "servo_alarms",
        "speed_ratio",
        "digital_inputs",
        "digital_outputs",
        "user_index",
        "tool_index",
        "payload",
        "connections_open",
        "connections_total",
        "packets_sent_total",
        "feedback_silences",
        "unmodelled_commands",
        "servo_target_deg",
        "servoj_total",
        "last_servoj_ns",
        "servoj_accepted_total",
        "servoj_ignored_total",
        "last_servoj_outcome",
        "modbus_masters",
        "gripper_opening_permille",
        "gripper_initialised",
        "gripper_state",
        "gripper_force",
        "gripper_reference",
        "gripper_object_permille",
        "gripper_writes_total",
        "gripper_forbidden_writes",
    ]
    assert ReceivedCommand.__dataclass_params__.frozen  # type: ignore[attr-defined]
    assert FakeRobotSnapshot.__dataclass_params__.frozen  # type: ignore[attr-defined]


def parameters(function: object) -> list[tuple[str, str]]:
    return [
        (p.name, p.kind.name)
        for p in inspect.signature(function).parameters.values()  # type: ignore[arg-type]
        if p.name != "self"
    ]


def test_fake_robot_methods_and_signatures() -> None:
    assert parameters(FakeRobot.__init__) == [("config", "POSITIONAL_OR_KEYWORD")]
    for name in ("start", "stop", "snapshot", "received", "clear_received", "feedback_samples"):
        assert parameters(getattr(FakeRobot, name)) == []
    for name in ("host", "dashboard_port", "motion_port", "feedback_port", "faults"):
        assert isinstance(getattr(FakeRobot, name), property)
    assert parameters(FakeRobot.set_listening) == [
        ("port", "POSITIONAL_OR_KEYWORD"),
        ("listening", "POSITIONAL_OR_KEYWORD"),
    ]
    assert parameters(FakeRobot.drop_connections) == [("port", "POSITIONAL_OR_KEYWORD")]
    assert parameters(FakeRobot.set_joints) == [("joints_deg", "POSITIONAL_OR_KEYWORD")]
    assert parameters(FakeRobot.set_joint_speeds) == [("speeds_deg_s", "POSITIONAL_OR_KEYWORD")]
    assert parameters(FakeRobot.set_power) == [
        ("powered", "KEYWORD_ONLY"),
        ("enabled", "KEYWORD_ONLY"),
    ]
    assert parameters(FakeRobot.set_alarms) == [
        ("controller", "POSITIONAL_OR_KEYWORD"),
        ("servo", "POSITIONAL_OR_KEYWORD"),
    ]
    assert parameters(FakeRobot.set_digital_inputs) == [("mask", "POSITIONAL_OR_KEYWORD")]
    assert parameters(FakeRobot.set_digital_outputs) == [("mask", "POSITIONAL_OR_KEYWORD")]
    assert parameters(FakeRobot.define_frame) == [
        ("kind", "POSITIONAL_OR_KEYWORD"),
        ("index", "POSITIONAL_OR_KEYWORD"),
        ("pose", "POSITIONAL_OR_KEYWORD"),
    ]
    assert parameters(FakeRobot.select_frames) == [
        ("user_index", "KEYWORD_ONLY"),
        ("tool_index", "KEYWORD_ONLY"),
    ]
    assert parameters(FakeRobot.set_payload) == [
        ("load_kg", "POSITIONAL_OR_KEYWORD"),
        ("center_x_mm", "POSITIONAL_OR_KEYWORD"),
        ("center_y_mm", "POSITIONAL_OR_KEYWORD"),
        ("center_z_mm", "POSITIONAL_OR_KEYWORD"),
    ]
    assert parameters(FakeRobot.set_speed_ratio) == [("percent", "POSITIONAL_OR_KEYWORD")]
    assert callable(FakeRobot.__enter__)
    assert callable(FakeRobot.__exit__)


def test_faults_has_every_m1_attribute_and_reset() -> None:
    faults = Faults()
    for name in (
        "tcp_mode",
        "reply_delay_s",
        "reply_delay_by_command",
        "silent_commands",
        "close_on_commands",
        "raw_reply_by_command",
        "error_id_by_command",
        "echo_style",
        "reply_suffix",
        "error_id_list_spaces",
        "dashboard_multi_client",
        "ik_failure",
        "ik_fail_always",
        "ik_fail_after_calls",
        "fk_offset_mm",
        "ik_joint_offset_deg",
        "kinematics_delay_s",
        "feedback_silent",
        "feedback_stop_after_packets",
        "feedback_junk_prefix_bytes",
        "feedback_corrupt_every",
        "feedback_bad_size_every",
        "feedback_multi_client",
    ):
        assert hasattr(faults, name), name
    assert callable(faults.reset)


def test_a_fresh_robot_has_its_own_faults_object() -> None:
    a, b = FakeRobot(), FakeRobot()
    assert a.faults is not b.faults
    a.faults.reply_delay_s = 1.0
    assert b.faults.reply_delay_s == 0.0
