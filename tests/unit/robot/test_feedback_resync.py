"""Resynchroniser against protocol.md section 6.5."""

import random
import struct
import time

import pytest

from backend.robot.feedback import Resynchroniser
from tests.support import PACKET_SIZE, TEST_VALUE_BYTES, pack_packet


def packets(count: int, start: int = 0) -> list[bytes]:
    return [pack_packet({"timestamp_ms": start + i}) for i in range(count)]


def feed_in_chunks(stream: bytes, sizes: list[int]) -> tuple[Resynchroniser, list[bytes]]:
    sync = Resynchroniser()
    out: list[bytes] = []
    position = 0
    index = 0
    while position < len(stream):
        size = sizes[index % len(sizes)]
        out.extend(sync.feed(stream[position : position + size]))
        position += size
        index += 1
    return sync, out


def test_aligned_stream_and_counters() -> None:
    stream_packets = packets(10)
    sync = Resynchroniser()
    out = sync.feed(b"".join(stream_packets))
    assert out == stream_packets
    assert all(len(p) == PACKET_SIZE and isinstance(p, bytes) for p in out)
    assert sync.packets_emitted == 10
    assert sync.bytes_received == 10 * PACKET_SIZE
    assert sync.bytes_discarded_before_first_packet == 0
    assert sync.bytes_discarded_later == 0
    assert sync.resync_events == 0
    assert sync.buffered == 0


def test_partial_packets_wait_for_more_bytes() -> None:
    sync = Resynchroniser()
    data = packets(1)[0]
    assert sync.feed(data[:700]) == []
    assert sync.buffered == 700
    assert sync.feed(data[700:]) == [data]
    assert sync.buffered == 0


@pytest.mark.parametrize("size", [1, 2, 7, 47, 48, 49, 1439, 1440, 1441, 4000])
def test_any_chunk_size_gives_the_same_packets(size: int) -> None:
    stream_packets = packets(6)
    sync, out = feed_in_chunks(b"".join(stream_packets), [size])
    assert out == stream_packets
    assert sync.bytes_discarded_before_first_packet == 0
    assert sync.bytes_discarded_later == 0


def test_mixed_chunk_sizes() -> None:
    stream_packets = packets(8)
    _, out = feed_in_chunks(b"".join(stream_packets), [13, 1440, 1, 2999, 50])
    assert out == stream_packets


@pytest.mark.parametrize("junk_len", [1, 47, 48, 55, 56, 1439, 1447])
def test_junk_prefix_in_one_chunk(junk_len: int) -> None:
    stream_packets = packets(5)
    sync = Resynchroniser()
    out = sync.feed(b"\x55" * junk_len + b"".join(stream_packets))
    assert out == stream_packets
    assert sync.bytes_discarded_before_first_packet == junk_len
    assert sync.bytes_discarded_later == 0
    assert sync.resync_events == 1
    assert sync.buffered == 0


@pytest.mark.parametrize("junk_len", [1, 47, 48, 55, 56, 1439, 1447])
@pytest.mark.parametrize("size", [1, 5, 100, 1440])
def test_junk_prefix_with_any_chunking_recovers(junk_len: int, size: int) -> None:
    stream_packets = packets(5)
    sync, out = feed_in_chunks(b"\x55" * junk_len + b"".join(stream_packets), [size])
    assert out == stream_packets
    assert sync.bytes_discarded_before_first_packet == junk_len
    assert sync.bytes_discarded_later == 0


def test_corrupt_packet_in_the_middle_is_skipped() -> None:
    stream_packets = packets(10)
    corrupt = bytearray(stream_packets[4])
    struct.pack_into("<Q", corrupt, 48, 0)
    stream = b"".join(stream_packets[:4]) + bytes(corrupt) + b"".join(stream_packets[5:])
    sync = Resynchroniser()
    out = sync.feed(stream)
    assert out == stream_packets[:4] + stream_packets[5:]
    assert sync.bytes_discarded_before_first_packet == 0
    assert sync.bytes_discarded_later == PACKET_SIZE
    assert sync.resync_events == 1


def test_wrong_size_field_packet_is_skipped() -> None:
    stream_packets = packets(6)
    bad = bytearray(stream_packets[2])
    struct.pack_into("<H", bad, 0, 1441)
    stream = b"".join(stream_packets[:2]) + bytes(bad) + b"".join(stream_packets[3:])
    sync, out = feed_in_chunks(stream, [333])
    assert out == stream_packets[:2] + stream_packets[3:]
    assert sync.bytes_discarded_later == PACKET_SIZE


def test_false_header_with_the_test_value_and_a_wrong_size_is_not_emitted() -> None:
    # A 1440-byte block that carries the test value at offset 48 but whose size field is wrong:
    # it is not a packet, and the valid packets after it must all still be found.
    fake = bytearray(PACKET_SIZE)
    struct.pack_into("<H", fake, 0, 999)
    fake[48:56] = TEST_VALUE_BYTES
    stream_packets = packets(4)
    stream = bytes(fake) + b"".join(stream_packets)
    sync = Resynchroniser()
    out = sync.feed(stream)
    assert out == stream_packets
    assert sync.bytes_discarded_before_first_packet == PACKET_SIZE


def test_test_value_bytes_inside_junk_cost_a_round_not_a_wrong_packet() -> None:
    rng = random.Random(1)
    junk = bytearray(rng.randbytes(300))
    junk[200:208] = TEST_VALUE_BYTES  # a false pattern: its "header" starts at junk offset 152
    stream_packets = packets(5)
    sync, out = feed_in_chunks(bytes(junk) + b"".join(stream_packets), [97])
    assert out == stream_packets
    assert sync.bytes_discarded_before_first_packet == 300


def test_pattern_split_across_chunks_is_not_lost() -> None:
    stream_packets = packets(3)
    junk = b"\x11" * 2000
    stream = junk + b"".join(stream_packets)
    cut = len(junk) + 48 + 3  # inside the first pattern
    sync = Resynchroniser()
    out = sync.feed(stream[:cut])
    out += sync.feed(stream[cut:])
    assert out == stream_packets


def test_buffer_never_holds_more_than_it_needs_while_searching() -> None:
    sync = Resynchroniser()
    sync.feed(b"\x22" * 5000)
    assert sync.buffered <= 55
    assert sync.bytes_discarded_before_first_packet >= 5000 - 55


def test_a_corrupt_start_is_counted_before_the_first_packet_only() -> None:
    stream_packets = packets(4)
    sync = Resynchroniser()
    sync.feed(b"\x33" * 10 + stream_packets[0])
    sync.feed(b"\x33" * 20 + b"".join(stream_packets[1:]))
    assert sync.bytes_discarded_before_first_packet == 10
    assert sync.bytes_discarded_later == 20


def test_accepts_bytearray_and_memoryview() -> None:
    data = packets(2)
    sync = Resynchroniser()
    assert sync.feed(bytearray(data[0])) == [data[0]]
    assert sync.feed(memoryview(data[1])) == [data[1]]


def test_aligned_stream_throughput_is_at_least_5_mb_per_second() -> None:
    stream = b"".join(packets(2000))
    chunks = [stream[i : i + 65536] for i in range(0, len(stream), 65536)]
    sync = Resynchroniser()
    start = time.perf_counter()
    for chunk in chunks:
        sync.feed(chunk)
    elapsed = time.perf_counter() - start
    assert sync.packets_emitted == 2000
    assert len(stream) / elapsed >= 5_000_000
