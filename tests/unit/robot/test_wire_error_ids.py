"""parse_error_ids against protocol.md section 9.1."""

import pytest

from backend.robot.errors import MalformedReply
from backend.robot.wire import parse_error_ids

EMPTY = "[[],[],[],[],[],[],[]]"


def test_verified_empty_reply() -> None:
    ids = parse_error_ids(EMPTY)
    assert ids.controller == ()
    assert ids.servo == ((), (), (), (), (), ())
    assert ids.is_empty


def test_several_ids_on_several_joints() -> None:
    ids = parse_error_ids("[[17,64],[],[10],[],[],[1,2,3],[]]")
    assert ids.controller == (17, 64)
    assert ids.servo == ((), (10,), (), (), (1, 2, 3), ())
    assert not ids.is_empty


def test_negative_ids() -> None:
    ids = parse_error_ids("[[-2,-3],[],[],[],[],[],[]]")
    assert ids.controller == (-2, -3)


def test_only_servo_alarm_is_not_empty() -> None:
    assert not parse_error_ids("[[],[],[],[],[],[],[5]]").is_empty


def test_spaces_anywhere_are_ignored() -> None:
    ids = parse_error_ids("[ [1, 2] , [] , [3] , [] , [] , [] , [] ]")
    assert ids.controller == (1, 2)
    assert ids.servo[1] == (3,)
    assert parse_error_ids("[[], [], [], [], [], [], []]").is_empty


@pytest.mark.parametrize(
    "body",
    [
        "",
        "[]",
        "[[],[],[]]",
        "[[],[],[],[],[],[],[],[]]",
        "[[a],[],[],[],[],[],[]]",
        "[[1.5],[],[],[],[],[],[]]",
        "[[1,],[],[],[],[],[],[]]",
        "[[1],[],[],[],[],[],[]",
        "[1,2,3,4,5,6,7]",
        "[[[1]],[],[],[],[],[],[]]",
        "0",
    ],
)
def test_malformed_bodies_raise(body: str) -> None:
    with pytest.raises(MalformedReply):
        parse_error_ids(body)
