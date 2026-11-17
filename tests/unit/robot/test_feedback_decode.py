"""is_valid and decode on packets built with literal offsets (tests/support.py)."""

import dataclasses
import statistics
import struct
import time

import pytest

from backend.robot import feedback
from backend.robot.errors import FeedbackFormatError
from tests.support import PACKET_FIELDS, PACKET_SIZE, distinct_values, pack_packet


def test_every_field_decodes_to_the_value_packed_at_its_offset() -> None:
    values = distinct_values()
    packet = feedback.decode(pack_packet(values))
    for name, _offset, _code, count in PACKET_FIELDS:
        got = getattr(packet, name)
        want = values[name]
        if count == 1:
            assert got == want, name
            assert type(got) is type(want), name
        else:
            assert isinstance(got, tuple), name
            assert got == tuple(want), name  # type: ignore[arg-type]
            assert len(got) == count


def test_the_record_has_exactly_the_65_decoded_fields() -> None:
    names = [f.name for f in dataclasses.fields(feedback.FeedbackPacket)]
    assert names == [name for name, *_ in PACKET_FIELDS]
    assert len(names) == 65


def test_packet_is_frozen() -> None:
    packet = feedback.decode(pack_packet())
    with pytest.raises(dataclasses.FrozenInstanceError):
        packet.robot_mode = 1  # type: ignore[misc]


def test_signedness() -> None:
    packet = feedback.decode(
        pack_packet({"hand_type": (1, -1, -1, 1), "record_button_signal": 200})
    )
    assert packet.hand_type == (1, -1, -1, 1)
    assert packet.record_button_signal == 200  # unsigned
    assert feedback.decode(pack_packet({"brake_status": 0xFF})).brake_status == 255


def test_negative_and_large_values() -> None:
    packet = feedback.decode(
        pack_packet({"q_actual_deg": (-1.5, 2, 3, 4, 5, -359.999999), "digital_outputs": 2**64 - 1})
    )
    assert packet.q_actual_deg[0] == -1.5
    assert packet.q_actual_deg[5] == -359.999999
    assert packet.digital_outputs == 2**64 - 1


def test_is_valid_accepts_bytes_bytearray_memoryview() -> None:
    data = pack_packet()
    assert feedback.is_valid(data)
    assert feedback.is_valid(bytearray(data))
    assert feedback.is_valid(memoryview(data))
    assert feedback.decode(bytearray(data)).message_size == 1440


def _with(offset: int, fmt: str, value: int) -> bytes:
    data = bytearray(pack_packet())
    struct.pack_into(fmt, data, offset, value)
    return bytes(data)


INVALID = {
    "empty": b"",
    "short": pack_packet()[:-1],
    "long": pack_packet() + b"\x00",
    "bad size": _with(0, "<H", 1441),
    "zero size": _with(0, "<H", 0),
    "bad test value": _with(48, "<Q", 0),
    "test value off by one bit": _with(48, "<Q", feedback.TEST_VALUE ^ 1),
    "all zeros": bytes(PACKET_SIZE),
}


@pytest.mark.parametrize("name", list(INVALID))
def test_invalid_packets(name: str) -> None:
    data = INVALID[name]
    assert feedback.is_valid(data) is False
    with pytest.raises(FeedbackFormatError):
        feedback.decode(data)


def test_digital_bit_numbering() -> None:
    mask = 0x0201  # first byte 0x01, second 0x02: DI1 and DI10 (the guide's example)
    on = [t for t in range(1, 65) if feedback.digital_bit(mask, t)]
    assert on == [1, 10]
    assert feedback.digital_bit(1 << 63, 64)
    assert not feedback.digital_bit(0, 1)


@pytest.mark.parametrize("terminal", [0, 65, -1])
def test_digital_bit_range(terminal: int) -> None:
    with pytest.raises(ValueError, match=r"."):
        feedback.digital_bit(0, terminal)


def test_brake_bit_numbering_bit0_is_j6() -> None:
    assert [j for j in range(1, 7) if feedback.brake_bit(0x01, j)] == [6]
    assert [j for j in range(1, 7) if feedback.brake_bit(0x20, j)] == [1]
    assert all(feedback.brake_bit(0x3F, j) for j in range(1, 7))
    assert not any(feedback.brake_bit(0xC0, j) for j in range(1, 7))


@pytest.mark.parametrize("joint", [0, 7, -1])
def test_brake_bit_range(joint: int) -> None:
    with pytest.raises(ValueError, match=r"."):
        feedback.brake_bit(0, joint)


def test_decode_median_time_is_under_100_microseconds() -> None:
    data = pack_packet(distinct_values())
    times = []
    for _ in range(2000):
        start = time.perf_counter_ns()
        feedback.decode(data)
        times.append(time.perf_counter_ns() - start)
    assert statistics.median(times) < 100_000
