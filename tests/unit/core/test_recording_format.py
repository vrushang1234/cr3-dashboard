"""core.md 10.1: `format_row` for a packet with literal values; the 56 columns."""

from __future__ import annotations

import pytest

from backend.core.recording import CSV_COLUMNS, format_row
from backend.core.snapshot import FeedbackView
from backend.robot.feedback import decode
from tests.support import distinct_values, pack_packet, unpack_packet

J = ("j1", "j2", "j3", "j4", "j5", "j6")
EXPECTED_NAMES = (
    ["packet_seq", "host_time_s", "controller_time_ms", "lag_ms", "robot_mode"]
    + [f"q_actual_deg_{j}" for j in J]
    + [f"q_target_deg_{j}" for j in J]
    + [f"qd_actual_deg_s_{j}" for j in J]
    + [f"i_actual_{j}" for j in J]
    + [f"m_actual_{j}" for j in J]
    + ["tcp_x_mm", "tcp_y_mm", "tcp_z_mm", "tcp_rx_deg", "tcp_ry_deg", "tcp_rz_deg"]
    + [f"temperature_c_{j}" for j in J]
    + ["speed_scaling_percent"]
    + ["enable_status", "error_status", "drag_status", "running_status", "run_queued_cmd"]
    + ["brake_status", "digital_inputs", "digital_outputs"]
)


def row_of(view: FeedbackView, first_rx_ns: int) -> list[str]:
    text = format_row(view, first_rx_ns)
    assert "\r" not in text
    return text.rstrip("\n").split(",")


def test_there_are_56_columns_in_the_order_of_10_1() -> None:
    assert len(CSV_COLUMNS) == 56
    assert [name for name, _ in CSV_COLUMNS] == EXPECTED_NAMES
    assert all(isinstance(unit, str) and unit for _, unit in CSV_COLUMNS)
    units = dict(CSV_COLUMNS)
    assert units["q_actual_deg_j3"] == "deg"
    assert units["qd_actual_deg_s_j1"] == "deg/s"
    assert units["i_actual_j2"] == "unspecified"
    assert units["m_actual_j6"] == "unspecified"
    assert units["tcp_x_mm"] == "mm"
    assert units["tcp_rz_deg"] == "deg"
    assert units["host_time_s"] == "s"


def literal_view() -> tuple[FeedbackView, dict[str, object]]:
    values = distinct_values()
    values["timestamp_ms"] = 123_456_789
    values["q_actual_deg"] = (1.23456, -2.5, 3.00006, 4.0, -5.123449, 6.9999)
    values["tool_vector_actual"] = (100.12345, -200.5, 300.0, 10.00004, -20.5, 179.99996)
    values["motor_temperatures"] = (30.126, 31.0, 32.504, 33.0, 34.5, 35.999)
    values["speed_scaling"] = 42.26
    values["digital_inputs"] = 0xFF
    values["digital_outputs"] = 0x8000000000000001
    raw = pack_packet(values)  # type: ignore[arg-type]
    view = FeedbackView(
        packet=decode(raw),
        packet_seq=17,
        connection=2,
        t_rx_ns=5_000_000_000 + 1_234_567_890,
        lag_ms=3.14159,
        controller_dt_ms=8,
    )
    return view, unpack_packet(raw)  # type: ignore[return-value]


def test_every_value_is_formatted_as_specified() -> None:
    view, packet = literal_view()
    fields = row_of(view, 5_000_000_000)
    assert len(fields) == 56

    def f4(values: object) -> list[str]:
        return [f"{v:.4f}" for v in values]  # type: ignore[attr-defined]

    expected = (
        ["17", "1.234568", "123456789", "3.1", str(packet["robot_mode"])]
        + f4(packet["q_actual_deg"])
        + f4(packet["q_target_deg"])
        + f4(packet["qd_actual_deg_s"])
        + f4(packet["i_actual"])
        + f4(packet["m_actual"])
        + f4(packet["tool_vector_actual"])
        + [f"{v:.2f}" for v in packet["motor_temperatures"]]  # type: ignore[attr-defined]
        + [f"{packet['speed_scaling']:.1f}"]
        + [
            str(packet[k])
            for k in (
                "enable_status",
                "error_status",
                "drag_status",
                "running_status",
                "run_queued_cmd",
            )
        ]
        + [str(packet["brake_status"])]
        + ["00000000000000ff", "8000000000000001"]
    )
    assert fields == expected


def test_literal_examples_of_each_format() -> None:
    view, _ = literal_view()
    fields = row_of(view, 5_000_000_000)
    assert fields[0] == "17"
    assert fields[1] == "1.234568"  # .6f seconds since the first row
    assert fields[2] == "123456789"
    assert fields[3] == "3.1"
    assert fields[5:11][:3] == ["1.2346", "-2.5000", "3.0001"]  # .4f, rounded
    assert fields[35:41][:3] == ["100.1235", "-200.5000", "300.0000"]
    assert fields[41:47][:3] == ["30.13", "31.00", "32.50"]
    assert fields[47] == "42.3"
    assert fields[-2:] == ["00000000000000ff", "8000000000000001"]


def test_first_row_has_time_zero_and_hex_masks_are_sixteen_lower_case_digits() -> None:
    view, _ = literal_view()
    fields = row_of(view, view.t_rx_ns)
    assert fields[1] == "0.000000"
    for mask in fields[-2:]:
        assert len(mask) == 16
        assert mask == mask.lower()
        assert int(mask, 16) >= 0


@pytest.mark.parametrize(
    ("delta_ns", "expected"),
    [(0, "0.000000"), (8_000_000, "0.008000"), (10_000_000_000, "10.000000")],
)
def test_host_time_is_seconds_since_the_first_row(delta_ns: int, expected: str) -> None:
    view, _ = literal_view()
    assert row_of(view, view.t_rx_ns - delta_ns)[1] == expected


def test_a_row_is_ascii_with_no_quoting() -> None:
    view, _ = literal_view()
    text = format_row(view, 0)
    text.encode("ascii")
    assert '"' not in text
    assert text.count("\n") <= 1
