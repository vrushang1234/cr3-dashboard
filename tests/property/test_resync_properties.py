"""Hypothesis properties of the Resynchroniser (protocol.md section 6.5)."""

from itertools import pairwise

from hypothesis import given, settings
from hypothesis import strategies as st

from backend.robot.feedback import Resynchroniser, is_valid
from tests.support import PACKET_SIZE, TEST_VALUE_BYTES, pack_packet

STAMPS = st.integers(min_value=0, max_value=2**48)
PACKET_LISTS = st.lists(STAMPS, min_size=1, max_size=6).map(
    lambda stamps: [pack_packet({"timestamp_ms": s, "digital_inputs": s * 3}) for s in stamps]
)
CUTS = st.lists(st.integers(min_value=0, max_value=10_000), max_size=12)


def chunked(stream: bytes, cuts: list[int]) -> list[bytes]:
    points = sorted({c % (len(stream) + 1) for c in cuts} | {0, len(stream)})
    return [stream[a:b] for a, b in pairwise(points)]


def run(chunks: list[bytes]) -> tuple[Resynchroniser, list[bytes]]:
    sync = Resynchroniser()
    out: list[bytes] = []
    for chunk in chunks:
        out.extend(sync.feed(chunk))
    return sync, out


@settings(derandomize=True, max_examples=200)
@given(PACKET_LISTS, CUTS)
def test_any_chunking_of_a_valid_stream_gives_the_same_packets(
    packets: list[bytes], cuts: list[int]
) -> None:
    stream = b"".join(packets)
    sync, out = run(chunked(stream, cuts))
    assert out == packets
    assert sync.packets_emitted == len(packets)
    assert sync.bytes_discarded_before_first_packet == 0
    assert sync.bytes_discarded_later == 0
    assert sync.resync_events == 0
    assert sync.buffered == 0


@settings(derandomize=True, max_examples=250)
@given(
    PACKET_LISTS,
    st.binary(max_size=3000).filter(lambda junk: TEST_VALUE_BYTES not in junk),
    CUTS,
)
def test_after_junk_without_a_header_every_packet_is_emitted(
    packets: list[bytes], junk: bytes, cuts: list[int]
) -> None:
    stream = junk + b"".join(packets)
    sync, out = run(chunked(stream, cuts))
    assert out == packets
    assert all(is_valid(p) and len(p) == PACKET_SIZE for p in out)
    assert sync.bytes_discarded_before_first_packet == len(junk)
    assert sync.bytes_discarded_later == 0


@settings(derandomize=True, max_examples=250)
@given(
    st.lists(
        st.one_of(
            st.binary(max_size=200),
            st.just(TEST_VALUE_BYTES),
            PACKET_LISTS.map(lambda ps: ps[0]),
            PACKET_LISTS.map(lambda ps: ps[0][: PACKET_SIZE // 2]),
            PACKET_LISTS.map(lambda ps: ps[0][1:]),
        ),
        max_size=12,
    ),
    CUTS,
)
def test_never_emits_an_invalid_packet_and_every_byte_is_accounted_for(
    pieces: list[bytes], cuts: list[int]
) -> None:
    stream = b"".join(pieces)
    sync, out = run(chunked(stream, cuts))
    assert all(is_valid(p) and len(p) == PACKET_SIZE for p in out)
    assert sync.bytes_received == len(stream)
    assert sync.packets_emitted == len(out)
    assert (
        sync.packets_emitted * PACKET_SIZE
        + sync.bytes_discarded_before_first_packet
        + sync.bytes_discarded_later
        + sync.buffered
        == len(stream)
    )
    assert sync.buffered < PACKET_SIZE


@settings(derandomize=True, max_examples=150)
@given(PACKET_LISTS, st.binary(max_size=500), CUTS)
def test_emitted_packets_do_not_depend_on_chunking_even_for_arbitrary_streams(
    packets: list[bytes], junk: bytes, cuts: list[int]
) -> None:
    stream = packets[0] + junk + b"".join(packets)
    _, whole = run([stream])
    _, pieces = run(chunked(stream, cuts))
    assert pieces == whole  # "identical however the stream is split into chunks"
