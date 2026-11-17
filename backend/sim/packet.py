"""The fake robot's own copy of the 1440-byte feedback layout (protocol.md section 6.2).

This table is written from the specification and shares nothing with the client's table.
"""

from __future__ import annotations

import struct
from collections.abc import Mapping, Sequence

__all__ = ["FIELDS", "PACKET_SIZE", "TEST_VALUE", "build_packet"]

PACKET_SIZE = 1440
TEST_VALUE = 0x0123456789ABCDEF

# (name, offset, struct code, count). Every other byte is zero padding.
FIELDS: tuple[tuple[str, int, str, int], ...] = (
    ("message_size", 0, "H", 1),
    ("digital_inputs", 8, "Q", 1),
    ("digital_outputs", 16, "Q", 1),
    ("robot_mode", 24, "Q", 1),
    ("timestamp_ms", 32, "Q", 1),
    ("test_value", 48, "Q", 1),
    ("speed_scaling", 64, "d", 1),
    ("v_main", 80, "d", 1),
    ("v_robot", 88, "d", 1),
    ("i_robot", 96, "d", 1),
    ("q_target_deg", 192, "d", 6),
    ("qd_target_deg_s", 240, "d", 6),
    ("qdd_target_deg_s2", 288, "d", 6),
    ("i_target", 336, "d", 6),
    ("m_target", 384, "d", 6),
    ("q_actual_deg", 432, "d", 6),
    ("qd_actual_deg_s", 480, "d", 6),
    ("i_actual", 528, "d", 6),
    ("tcp_sensor_force", 576, "d", 6),
    ("tool_vector_actual", 624, "d", 6),
    ("tcp_speed_actual", 672, "d", 6),
    ("tcp_force_estimated", 720, "d", 6),
    ("tool_vector_target", 768, "d", 6),
    ("tcp_speed_target", 816, "d", 6),
    ("motor_temperatures", 864, "d", 6),
    ("joint_modes", 912, "d", 6),
    ("v_actual", 960, "d", 6),
    ("hand_type", 1008, "b", 4),
    ("user_index", 1012, "B", 1),
    ("tool_index", 1013, "B", 1),
    ("run_queued_cmd", 1014, "B", 1),
    ("pause_cmd_flag", 1015, "B", 1),
    ("velocity_ratio", 1016, "B", 1),
    ("acceleration_ratio", 1017, "B", 1),
    ("jerk_ratio", 1018, "B", 1),
    ("xyz_velocity_ratio", 1019, "B", 1),
    ("r_velocity_ratio", 1020, "B", 1),
    ("xyz_acceleration_ratio", 1021, "B", 1),
    ("r_acceleration_ratio", 1022, "B", 1),
    ("xyz_jerk_ratio", 1023, "B", 1),
    ("r_jerk_ratio", 1024, "B", 1),
    ("brake_status", 1025, "B", 1),
    ("enable_status", 1026, "B", 1),
    ("drag_status", 1027, "B", 1),
    ("running_status", 1028, "B", 1),
    ("error_status", 1029, "B", 1),
    ("jog_status", 1030, "B", 1),
    ("robot_type", 1031, "B", 1),
    ("drag_button_signal", 1032, "B", 1),
    ("enable_button_signal", 1033, "B", 1),
    ("record_button_signal", 1034, "B", 1),
    ("reappear_button_signal", 1035, "B", 1),
    ("jaw_button_signal", 1036, "B", 1),
    ("six_force_online", 1037, "B", 1),
    ("m_actual", 1120, "d", 6),
    ("load_kg", 1168, "d", 1),
    ("center_x_mm", 1176, "d", 1),
    ("center_y_mm", 1184, "d", 1),
    ("center_z_mm", 1192, "d", 1),
    ("user_frame", 1200, "d", 6),
    ("tool_frame", 1248, "d", 6),
    ("trace_index", 1296, "d", 1),
    ("six_force_value", 1304, "d", 6),
    ("target_quaternion", 1352, "d", 4),
    ("actual_quaternion", 1384, "d", 4),
)

_STRUCTS: dict[tuple[str, int], struct.Struct] = {
    (code, count): struct.Struct(f"<{count}{code}") for _, _, code, count in FIELDS
}

Value = float | int | Sequence[float | int]


def build_packet(values: Mapping[str, Value]) -> bytes:
    """Build one packet. Fields absent from `values` are zero; padding is always zero.

    `message_size` and `test_value` are filled in here and need not be supplied.
    """
    buf = bytearray(PACKET_SIZE)
    merged: dict[str, Value] = {"message_size": PACKET_SIZE, "test_value": TEST_VALUE}
    merged.update(values)
    for name, offset, code, count in FIELDS:
        if name not in merged:
            continue
        value = merged[name]
        packer = _STRUCTS[(code, count)]
        if count == 1:
            if isinstance(value, Sequence):
                raise ValueError(f"{name} takes one value")
            packer.pack_into(buf, offset, value)
        else:
            if not isinstance(value, Sequence) or len(value) != count:
                raise ValueError(f"{name} takes {count} values")
            packer.pack_into(buf, offset, *value)
    return bytes(buf)
