"""The 1440-byte feedback packet of port 30004 (protocol.md section 6).

Layout table, validity test, decoder, byte-stream resynchroniser, and bit helpers.
"""

import struct
from dataclasses import dataclass
from typing import Any, Final, Literal

from backend.robot.errors import FeedbackFormatError

__all__ = [
    "LAYOUT",
    "NOMINAL_PERIOD_MS",
    "PACKET_SIZE",
    "STRUCT_FORMAT",
    "TEST_VALUE",
    "TEST_VALUE_BYTES",
    "TEST_VALUE_OFFSET",
    "FeedbackPacket",
    "FieldSpec",
    "Resynchroniser",
    "brake_bit",
    "decode",
    "digital_bit",
    "is_valid",
]

PACKET_SIZE: Final[int] = 1440
TEST_VALUE: Final[int] = 0x0123456789ABCDEF
TEST_VALUE_OFFSET: Final[int] = 48
TEST_VALUE_BYTES: Final[bytes] = bytes.fromhex("efcdab8967452301")
NOMINAL_PERIOD_MS: Final[int] = 8
STRUCT_FORMAT: Final[str] = (
    "<H6xQQQQ8xQ8xd8xddd8x8x24x24x24x6d6d6d6d6d6d6d6d6d6d6d6d6d6d6d6d6d4b"
    "BBBBBBBBBBBBBBBBBBBBBBBBBB82x6ddddd6d6dd6d4d4d24x"
)

_MESSAGE_SIZE: Final[struct.Struct] = struct.Struct("<H")
# Resynchroniser constants (protocol.md 6.5): the pattern search starts at 49, and a buffer with
# no pattern keeps its last 55 bytes so a pattern split across chunks is not lost.
_SEARCH_FROM: Final[int] = TEST_VALUE_OFFSET + 1
_KEEP_TAIL: Final[int] = 55

Kind = Literal["uint16", "uint64", "float64", "int8", "uint8", "pad"]

Float4 = tuple[float, float, float, float]
Float6 = tuple[float, float, float, float, float, float]
Int4 = tuple[int, int, int, int]


@dataclass(frozen=True, slots=True)
class FieldSpec:
    """One row of the packet layout (protocol.md section 6.2)."""

    name: str  # FeedbackPacket attribute, or "reserved_NNNN" for padding
    offset: int  # bytes from the start of the packet
    size: int  # bytes
    kind: Kind
    count: int  # number of values; for padding, the number of bytes
    guide_name: str
    sdk_name: str | None  # field name in the vendor SDK's MyType


_F = FieldSpec

LAYOUT: Final[tuple[FieldSpec, ...]] = (
    _F("message_size", 0, 2, "uint16", 1, "MessageSize", "len"),
    _F("reserved_0002", 2, 6, "pad", 6, "N/A (reserved, 3 x unsigned short)", "len"),
    _F("digital_inputs", 8, 8, "uint64", 1, "DigitalInputs", "digital_input_bits"),
    _F("digital_outputs", 16, 8, "uint64", 1, "DigitalOutputs", "digital_output_bits"),
    _F("robot_mode", 24, 8, "uint64", 1, "RobotMode", "robot_mode"),
    _F("timestamp_ms", 32, 8, "uint64", 1, "TimeStamp", "time_stamp"),
    _F("reserved_0040", 40, 8, "pad", 8, "N/A (reserved)", "time_stamp_reserve_bit"),
    _F("test_value", 48, 8, "uint64", 1, "TestValue", "test_value"),
    _F("reserved_0056", 56, 8, "pad", 8, "N/A (reserved)", "test_value_keep_bit"),
    _F("speed_scaling", 64, 8, "float64", 1, "SpeedScaling", "speed_scaling"),
    _F(
        "reserved_0072",
        72,
        8,
        "pad",
        8,
        "(row lost at a page break in the guide)",
        "linear_momentum_norm",
    ),
    _F("v_main", 80, 8, "float64", 1, "VMain", "v_main"),
    _F("v_robot", 88, 8, "float64", 1, "VRobot", "v_robot"),
    _F("i_robot", 96, 8, "float64", 1, "IRobot", "i_robot"),
    _F("reserved_0104", 104, 8, "pad", 8, "N/A (reserved)", "i_robot_keep_bit1"),
    _F("reserved_0112", 112, 8, "pad", 8, "N/A (reserved)", "i_robot_keep_bit2"),
    _F(
        "reserved_0120",
        120,
        24,
        "pad",
        24,
        "N/A (reserved, 3 doubles)",
        "tool_accelerometer_values",
    ),
    _F("reserved_0144", 144, 24, "pad", 24, "N/A (reserved, 3 doubles)", "elbow_position"),
    _F("reserved_0168", 168, 24, "pad", 24, "N/A (reserved, 3 doubles)", "elbow_velocity"),
    _F("q_target_deg", 192, 48, "float64", 6, "QTarget", "q_target"),
    _F("qd_target_deg_s", 240, 48, "float64", 6, "QDTarget", "qd_target"),
    _F("qdd_target_deg_s2", 288, 48, "float64", 6, "QDDTarget", "qdd_target"),
    _F("i_target", 336, 48, "float64", 6, "ITarget", "i_target"),
    _F("m_target", 384, 48, "float64", 6, "MTarget", "m_target"),
    _F("q_actual_deg", 432, 48, "float64", 6, "QActual", "q_actual"),
    _F("qd_actual_deg_s", 480, 48, "float64", 6, "QDActual", "qd_actual"),
    _F("i_actual", 528, 48, "float64", 6, "IActual", "i_actual"),
    _F("tcp_sensor_force", 576, 48, "float64", 6, "ActualTCPForce", "actual_TCP_force"),
    _F("tool_vector_actual", 624, 48, "float64", 6, "ToolVectorActual", "tool_vector_actual"),
    _F("tcp_speed_actual", 672, 48, "float64", 6, "TCPSpeedActual", "TCP_speed_actual"),
    _F("tcp_force_estimated", 720, 48, "float64", 6, "TCPForce", "TCP_force"),
    _F("tool_vector_target", 768, 48, "float64", 6, "ToolVectorTarget", "Tool_vector_target"),
    _F("tcp_speed_target", 816, 48, "float64", 6, "TCPSpeedTarget", "TCP_speed_target"),
    _F("motor_temperatures", 864, 48, "float64", 6, "MotorTemperatures", "motor_temperatures"),
    _F("joint_modes", 912, 48, "float64", 6, "JointModes", "joint_modes"),
    _F("v_actual", 960, 48, "float64", 6, "VActual", "v_actual"),
    _F("hand_type", 1008, 4, "int8", 4, "HandType", "hand_type"),
    _F("user_index", 1012, 1, "uint8", 1, "User", "user"),
    _F("tool_index", 1013, 1, "uint8", 1, "Tool", "tool"),
    _F("run_queued_cmd", 1014, 1, "uint8", 1, "RunQueuedCmd", "run_queued_cmd"),
    _F("pause_cmd_flag", 1015, 1, "uint8", 1, "PauseCmdFlag", "pause_cmd_flag"),
    _F("velocity_ratio", 1016, 1, "uint8", 1, "VelocityRatio", "velocity_ratio"),
    _F("acceleration_ratio", 1017, 1, "uint8", 1, "AccelerationRatio", "acceleration_ratio"),
    _F("jerk_ratio", 1018, 1, "uint8", 1, "JerkRatio", "jerk_ratio"),
    _F("xyz_velocity_ratio", 1019, 1, "uint8", 1, "XYZVelocityRatio", "xyz_velocity_ratio"),
    _F("r_velocity_ratio", 1020, 1, "uint8", 1, "RVelocityRatio", "r_velocity_ratio"),
    _F(
        "xyz_acceleration_ratio",
        1021,
        1,
        "uint8",
        1,
        "XYZAccelerationRatio",
        "xyz_acceleration_ratio",
    ),
    _F(
        "r_acceleration_ratio",
        1022,
        1,
        "uint8",
        1,
        '(name lost at a page break; described as "Cartesian posture acceleration ratio")',
        "r_acceleration_ratio",
    ),
    _F("xyz_jerk_ratio", 1023, 1, "uint8", 1, "XYZJerkRatio", "xyz_jerk_ratio"),
    _F("r_jerk_ratio", 1024, 1, "uint8", 1, "RJerkRatio", "r_jerk_ratio"),
    _F("brake_status", 1025, 1, "uint8", 1, "BrakeStatus", "brake_status"),
    _F("enable_status", 1026, 1, "uint8", 1, "EnableStatus", "enable_status"),
    _F("drag_status", 1027, 1, "uint8", 1, "DragStatus", "drag_status"),
    _F("running_status", 1028, 1, "uint8", 1, "RunningStatus", "running_status"),
    _F("error_status", 1029, 1, "uint8", 1, "ErrorStatus", "error_status"),
    _F("jog_status", 1030, 1, "uint8", 1, "JogStatusCR", "jog_status"),
    _F("robot_type", 1031, 1, "uint8", 1, "RobotType", "robot_type"),
    _F("drag_button_signal", 1032, 1, "uint8", 1, "DragButtonSignal", "drag_button_signal"),
    _F("enable_button_signal", 1033, 1, "uint8", 1, "EnableButtonSignal", "enable_button_signal"),
    _F("record_button_signal", 1034, 1, "uint8", 1, "RecordButtonSignal", "record_button_signal"),
    _F(
        "reappear_button_signal",
        1035,
        1,
        "uint8",
        1,
        "ReappearButtonSignal",
        "reappear_button_signal",
    ),
    _F("jaw_button_signal", 1036, 1, "uint8", 1, "JawButtonSignal", "jaw_button_signal"),
    _F("six_force_online", 1037, 1, "uint8", 1, "SixForceOnline", "six_force_online"),
    _F("reserved_1038", 1038, 82, "pad", 82, "N/A (reserved)", "reserve2"),
    _F("m_actual", 1120, 48, "float64", 6, "MActual[6]", "m_actual"),
    _F("load_kg", 1168, 8, "float64", 1, "Load", "load"),
    _F("center_x_mm", 1176, 8, "float64", 1, "CenterX", "center_x"),
    _F("center_y_mm", 1184, 8, "float64", 1, "CenterY", "center_y"),
    _F("center_z_mm", 1192, 8, "float64", 1, "CenterZ", "center_z"),
    _F("user_frame", 1200, 48, "float64", 6, "User[6]", "user[6]"),
    _F("tool_frame", 1248, 48, "float64", 6, "Tool[6]", "tool[6]"),
    _F("trace_index", 1296, 8, "float64", 1, "TraceIndex", "trace_index"),
    _F("six_force_value", 1304, 48, "float64", 6, "SixForceValue[6]", "six_force_value"),
    _F("target_quaternion", 1352, 32, "float64", 4, "TargetQuaternion[4]", "target_quaternion"),
    _F("actual_quaternion", 1384, 32, "float64", 4, "ActualQuaternion[4]", "actual_quaternion"),
    _F("reserved_1416", 1416, 24, "pad", 24, "N/A (reserved)", "reserve3"),
)

del _F


@dataclass(frozen=True, slots=True)
class FeedbackPacket:
    """One decoded feedback packet. Field names, units and order follow protocol.md 6.2."""

    message_size: int  # bytes; always 1440
    digital_inputs: int  # bit mask, terminal n is bit n-1
    digital_outputs: int  # bit mask, terminal n is bit n-1
    robot_mode: int  # protocol.md section 7
    timestamp_ms: int  # controller clock, Unix time in ms
    test_value: int  # always 0x0123456789ABCDEF
    speed_scaling: float  # global speed ratio, percent
    v_main: float  # control board voltage, V
    v_robot: float  # robot voltage, V
    i_robot: float  # robot current, A
    q_target_deg: Float6  # target joint position, deg
    qd_target_deg_s: Float6  # target joint speed, deg/s
    qdd_target_deg_s2: Float6  # target joint acceleration, deg/s^2
    i_target: Float6  # target joint current (unit not stated)
    m_target: Float6  # target joint torque (unit not stated)
    q_actual_deg: Float6  # actual joint position, deg
    qd_actual_deg_s: Float6  # actual joint speed, deg/s
    i_actual: Float6  # actual joint current (unit not stated)
    tcp_sensor_force: Float6  # TCP force from a six-axis sensor, if installed
    tool_vector_actual: Float6  # actual TCP pose: mm, mm, mm, deg, deg, deg
    tcp_speed_actual: Float6  # actual TCP speed: mm/s and deg/s
    tcp_force_estimated: Float6  # TCP force calculated from joint currents
    tool_vector_target: Float6  # target TCP pose: mm and deg
    tcp_speed_target: Float6  # target TCP speed: mm/s and deg/s
    motor_temperatures: Float6  # joint temperature (deg C assumed)
    joint_modes: Float6  # 8 = position mode, 10 = torque mode
    v_actual: Float6  # joint voltage, V
    hand_type: Int4  # arm orientation, four signed values
    user_index: int  # active user frame index
    tool_index: int  # active tool frame index
    run_queued_cmd: int  # 1 = algorithm queue running
    pause_cmd_flag: int  # 1 = algorithm queue paused
    velocity_ratio: int  # percent
    acceleration_ratio: int  # percent
    jerk_ratio: int  # percent
    xyz_velocity_ratio: int  # percent
    r_velocity_ratio: int  # percent
    xyz_acceleration_ratio: int  # percent
    r_acceleration_ratio: int  # percent
    xyz_jerk_ratio: int  # percent
    r_jerk_ratio: int  # percent
    brake_status: int  # bit mask per joint, protocol.md 6.4 (display only)
    enable_status: int  # 1 = enabled
    drag_status: int  # 1 = drag mode
    running_status: int  # 1 = running
    error_status: int  # 1 = alarm
    jog_status: int  # 1 = jogging
    robot_type: int  # protocol.md section 8
    drag_button_signal: int
    enable_button_signal: int
    record_button_signal: int
    reappear_button_signal: int
    jaw_button_signal: int
    six_force_online: int  # 1 = six-axis force sensor online
    m_actual: Float6  # actual joint torque (unit not stated)
    load_kg: float  # end load, kg
    center_x_mm: float  # load eccentric distance X, mm
    center_y_mm: float  # load eccentric distance Y, mm
    center_z_mm: float  # load eccentric distance Z, mm
    user_frame: Float6  # active user frame definition: mm and deg
    tool_frame: Float6  # active tool frame definition: mm and deg
    trace_index: float  # trajectory playback running index
    six_force_value: Float6  # raw six-axis force values
    target_quaternion: Float4  # qw, qx, qy, qz
    actual_quaternion: Float4  # qw, qx, qy, qz


_STRUCT: Final[struct.Struct] = struct.Struct(STRUCT_FORMAT)


def _build_slices() -> tuple[tuple[str, int, int], ...]:
    """For every decoded field: its name and its slice of the flat ``struct`` result."""
    result: list[tuple[str, int, int]] = []
    position = 0
    for spec in LAYOUT:
        if spec.kind == "pad":
            continue
        result.append((spec.name, position, spec.count))
        position += spec.count
    return tuple(result)


_SLICES: Final[tuple[tuple[str, int, int], ...]] = _build_slices()


def is_valid(data: bytes | bytearray | memoryview) -> bool:
    """True exactly when ``data`` is 1440 bytes with the right size field and test value.

    Never raises.
    """
    try:
        view = memoryview(data).cast("B")
    except TypeError, ValueError:
        return False
    if view.nbytes != PACKET_SIZE:
        return False
    if _MESSAGE_SIZE.unpack_from(view, 0)[0] != PACKET_SIZE:
        return False
    return view[TEST_VALUE_OFFSET : TEST_VALUE_OFFSET + 8] == TEST_VALUE_BYTES


def decode(data: bytes | bytearray | memoryview) -> FeedbackPacket:
    """Decode one valid 1440-byte packet. Raises ``FeedbackFormatError`` if it is not valid."""
    if not is_valid(data):
        raise FeedbackFormatError("The status packet is not a valid 1440-byte feedback packet.")
    flat = _STRUCT.unpack(data)
    values: dict[str, Any] = {}
    for name, start, count in _SLICES:
        values[name] = flat[start] if count == 1 else flat[start : start + count]
    return FeedbackPacket(**values)


class Resynchroniser:
    """Cuts a feedback byte stream into valid packets (protocol.md section 6.5).

    Not thread-safe. ``feed`` returns the packets completed by each chunk, oldest first.
    """

    def __init__(self) -> None:
        """Start with an empty buffer and zero counters."""
        self._buffer = bytearray()
        self._packets_emitted = 0
        self._bytes_received = 0
        self._discarded_before_first = 0
        self._discarded_later = 0
        self._resync_events = 0

    def _discard(self, count: int) -> None:
        """Delete ``count`` bytes from the front and count them."""
        del self._buffer[:count]
        if self._packets_emitted == 0:
            self._discarded_before_first += count
        else:
            self._discarded_later += count

    def feed(self, chunk: bytes | bytearray | memoryview) -> list[bytes]:
        """Append ``chunk`` and return the valid 1440-byte packets it completed, oldest first."""
        data = memoryview(chunk).cast("B")
        self._bytes_received += data.nbytes
        buffer = self._buffer
        buffer += data
        emitted: list[bytes] = []
        while len(buffer) >= PACKET_SIZE:
            if (buffer[0] | (buffer[1] << 8)) == PACKET_SIZE and buffer[
                TEST_VALUE_OFFSET : TEST_VALUE_OFFSET + 8
            ] == TEST_VALUE_BYTES:
                emitted.append(bytes(buffer[:PACKET_SIZE]))
                del buffer[:PACKET_SIZE]
                self._packets_emitted += 1
                continue
            found = buffer.find(TEST_VALUE_BYTES, _SEARCH_FROM)
            if found < 0:
                self._discard(len(buffer) - _KEEP_TAIL)
                break
            self._discard(found - TEST_VALUE_OFFSET)
            self._resync_events += 1
        return emitted

    @property
    def packets_emitted(self) -> int:
        """Valid packets emitted so far."""
        return self._packets_emitted

    @property
    def bytes_received(self) -> int:
        """Bytes fed so far."""
        return self._bytes_received

    @property
    def bytes_discarded_before_first_packet(self) -> int:
        """Bytes deleted before the first valid packet was emitted."""
        return self._discarded_before_first

    @property
    def bytes_discarded_later(self) -> int:
        """Bytes deleted after the first valid packet was emitted."""
        return self._discarded_later

    @property
    def resync_events(self) -> int:
        """Deletions that followed a pattern match."""
        return self._resync_events

    @property
    def buffered(self) -> int:
        """Bytes held waiting for more data."""
        return len(self._buffer)


def digital_bit(mask: int, terminal: int) -> bool:
    """True if digital terminal ``terminal`` (1..64) has a signal in ``mask``."""
    if isinstance(terminal, bool) or not 1 <= terminal <= 64:
        raise ValueError(f"terminal must be from 1 to 64, got {terminal}")
    return bool((mask >> (terminal - 1)) & 1)


def brake_bit(brake_status: int, joint: int) -> bool:
    """True if the brake bit of ``joint`` (1..6) is set: bit 0 is J6, bit 5 is J1.

    A set bit is taken to mean "brake switched on", i.e. released (protocol.md 6.4; display only).
    """
    if isinstance(joint, bool) or not 1 <= joint <= 6:
        raise ValueError(f"joint must be from 1 to 6, got {joint}")
    return bool((brake_status >> (6 - joint)) & 1)
