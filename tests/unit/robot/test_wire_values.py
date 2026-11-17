"""split_values, parse_numbers, parse_integer and parse_terminal485."""

import pytest

from backend.robot.errors import MalformedReply
from backend.robot.wire import (
    Terminal485,
    parse_integer,
    parse_numbers,
    parse_terminal485,
    split_values,
)


@pytest.mark.parametrize(
    ("body", "expected"),
    [
        ("", ()),
        ("4", ("4",)),
        ("1,2,3", ("1", "2", "3")),
        (" 1 , 2 ,3 ", ("1", "2", "3")),
        ("[1,2],[3]", ("[1,2]", "[3]")),
        ("{1,2},3", ("{1,2}", "3")),
        ("[[],[]],{a,b}", ("[[],[]]", "{a,b}")),
        ("115200, N, 1", ("115200", "N", "1")),
    ],
)
def test_split_values_splits_only_at_depth_zero(body: str, expected: tuple[str, ...]) -> None:
    assert split_values(body) == expected


def test_parse_numbers() -> None:
    assert parse_numbers("1.5, -2.5,3", 3) == (1.5, -2.5, 3.0)
    assert parse_numbers("0.000000", 1) == (0.0,)


@pytest.mark.parametrize("body", ["", "1,2", "1,2,3,4", "a,b,c", "1,,3", "nan,1,2", "1,inf,2"])
def test_parse_numbers_rejects_bad_counts_and_values(body: str) -> None:
    with pytest.raises(MalformedReply):
        parse_numbers(body, 3)


@pytest.mark.parametrize("body", ["-inf,1,2", "Infinity,1,2", "NaN,1,2", "1e999,1,2"])
def test_parse_numbers_rejects_non_finite(body: str) -> None:
    with pytest.raises(MalformedReply):
        parse_numbers(body, 3)


def test_parse_integer() -> None:
    assert parse_integer("4") == 4
    assert parse_integer(" -3 ") == -3
    assert parse_integer("0") == 0


@pytest.mark.parametrize("body", ["", "4.0", "1,2", "abc", "0x10", "--1", "4 5"])
def test_parse_integer_rejects(body: str) -> None:
    with pytest.raises(MalformedReply):
        parse_integer(body)


def test_parse_terminal485_with_and_without_spaces() -> None:
    expected = Terminal485(baud_rate=115200, parity="N", stop_bits=1)
    assert parse_terminal485("115200,N,1") == expected
    assert parse_terminal485("115200, N, 1") == expected
    assert parse_terminal485(" 9600 ,E, 2 ") == Terminal485(9600, "E", 2)


@pytest.mark.parametrize("body", ["", "115200,N", "115200,N,1,0", "fast,N,1", "115200,N,one"])
def test_parse_terminal485_rejects(body: str) -> None:
    with pytest.raises(MalformedReply):
        parse_terminal485(body)
