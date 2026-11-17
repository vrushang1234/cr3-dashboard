"""Hypothesis properties of backend.robot.wire (derandomized by the profile in conftest)."""

import math
import re

from hypothesis import given, settings
from hypothesis import strategies as st

from backend.robot import wire
from backend.robot.errors import MalformedReply

ANY_TEXT = st.text(max_size=300)
# Text that looks like replies: heavy on the characters the parser cares about.
REPLYISH = st.text(alphabet="0123456789-+.,{}[]() ;eEnNaAiIfF\t\r\nxRobotMode", max_size=120)
TEXTS = st.one_of(ANY_TEXT, REPLYISH)

FLOATS = st.floats(min_value=-1e6, max_value=1e6, allow_nan=False, allow_infinity=False)
ECHO = st.text(
    alphabet=st.characters(blacklist_categories=("Cs",), blacklist_characters=";"), max_size=60
).filter(lambda s: s == s.strip())


def returns_or_malformed(function, *args) -> None:
    caught: MalformedReply | None = None
    try:
        function(*args)
    except MalformedReply as error:
        caught = error
    if caught is not None:
        assert isinstance(caught.text, str)


@settings(derandomize=True, max_examples=400)
@given(TEXTS)
def test_every_parser_returns_or_raises_malformed_reply(text: str) -> None:
    returns_or_malformed(wire.parse_reply, text)
    returns_or_malformed(wire.parse_integer, text)
    returns_or_malformed(wire.parse_error_ids, text)
    returns_or_malformed(wire.parse_terminal485, text)
    for count in (0, 1, 3, 6):
        returns_or_malformed(wire.parse_numbers, text, count)


@settings(derandomize=True, max_examples=300)
@given(TEXTS, TEXTS)
def test_echo_classification_and_tcp_mode_detection_never_raise(sent: str, echo: str) -> None:
    assert isinstance(wire.classify_echo(sent, echo), wire.EchoClass)
    assert isinstance(wire.mentions_not_tcp_mode(sent), bool)
    returns_or_malformed(wire.split_values, sent)  # unbalanced brackets are not splittable


@settings(derandomize=True, max_examples=400)
@given(st.integers(min_value=-(2**40), max_value=2**40), st.lists(FLOATS, max_size=8), ECHO)
def test_a_built_reply_parses_back_to_its_parts(
    error_id: int, values: list[float], echo: str
) -> None:
    body = ",".join(wire.format_number(v) for v in values)
    frame = f"{error_id},{{{body}}},{echo}"
    reply = wire.parse_reply(frame)
    assert reply.error_id == error_id
    assert reply.body == body
    assert reply.echo == echo
    assert reply.frame == frame
    parsed = wire.parse_numbers(reply.body, len(values)) if values else ()
    assert len(parsed) == len(values)
    for got, want in zip(parsed, values, strict=True):
        assert abs(got - want) <= 5.1e-7


@settings(derandomize=True, max_examples=200)
@given(st.integers(min_value=-(2**40), max_value=2**40), ECHO)
def test_a_reply_without_a_body_value_or_echo_parses(error_id: int, echo: str) -> None:
    assert wire.parse_reply(f"{error_id},{{}}").echo == ""
    assert wire.parse_reply(f" {error_id} , {{ }} , {echo} ").echo == echo


@settings(derandomize=True, max_examples=300)
@given(
    st.lists(st.lists(st.integers(-(10**6), 10**6), max_size=5), min_size=7, max_size=7),
    st.booleans(),
)
def test_error_id_lists_round_trip(lists: list[list[int]], spaces: bool) -> None:
    sep = ", " if spaces else ","
    body = "[" + sep.join("[" + sep.join(str(i) for i in inner) + "]" for inner in lists) + "]"
    parsed = wire.parse_error_ids(body)
    assert list(parsed.controller) == lists[0]
    assert [list(s) for s in parsed.servo] == lists[1:]
    assert parsed.is_empty == (not any(lists))


@settings(derandomize=True, max_examples=500)
@given(st.floats(allow_nan=False, allow_infinity=False, min_value=-1e6, max_value=1e6))
def test_format_number_round_trip_and_shape(value: float) -> None:
    text = wire.format_number(value)
    assert re.fullmatch(r"-?\d+\.\d{6}", text)
    assert text != "-0.000000"
    assert "e" not in text.lower()
    assert abs(float(text) - value) <= 5.1e-7


@settings(derandomize=True, max_examples=200)
@given(st.floats(allow_nan=False, allow_infinity=False))
def test_format_number_never_uses_an_exponent_for_any_finite_float(value: float) -> None:
    text = wire.format_number(value)
    assert re.fullmatch(r"-?\d+\.\d{6}", text)
    assert math.isfinite(float(text))


@settings(derandomize=True, max_examples=100)
@given(st.integers(min_value=-(10**12), max_value=10**12))
def test_integers_round_trip_through_format_int_and_parse_integer(value: int) -> None:
    assert wire.parse_integer(wire.format_int(value)) == value
