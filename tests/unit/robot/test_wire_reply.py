"""parse_reply against protocol.md section 3.2."""

import pytest

from backend.robot.errors import MalformedReply
from backend.robot.wire import Reply, parse_reply

VERIFIED = [
    ("0,{4},RobotMode()", 0, "4", "RobotMode()"),
    ("0,{[[],[],[],[],[],[],[]]},GetErrorID()", 0, "[[],[],[],[],[],[],[]]", "GetErrorID()"),
    (
        "0,{106.075073,2.879166,68.326088,16.651398,-96.545937,78.707039},GetAngle()",
        0,
        "106.075073,2.879166,68.326088,16.651398,-96.545937,78.707039",
        "GetAngle()",
    ),
    (
        "0,{209.441025,-304.900299,382.443146,-172.807114,0.721561,117.323051},GetPose()",
        0,
        "209.441025,-304.900299,382.443146,-172.807114,0.721561,117.323051",
        "GetPose()",
    ),
]


@pytest.mark.parametrize(("frame", "error_id", "body", "echo"), VERIFIED)
def test_verified_replies(frame: str, error_id: int, body: str, echo: str) -> None:
    assert parse_reply(frame) == Reply(error_id=error_id, body=body, echo=echo, frame=frame)


def test_echo_containing_braces_is_kept_whole() -> None:
    echo = "InverseSolution(1,2,3,4,5,6,0,0,1,{1,2,3,4,5,6})"
    reply = parse_reply("0,{1.000000,2.000000,3.000000,4.000000,5.000000,6.000000}," + echo)
    assert reply.echo == echo
    assert reply.body == "1.000000,2.000000,3.000000,4.000000,5.000000,6.000000"


def test_nested_braces_in_body_use_depth_counting() -> None:
    reply = parse_reply("0,{{1,2},{3}},X()")
    assert reply.body == "{1,2},{3}"
    assert reply.echo == "X()"


def test_whitespace_around_every_element_is_ignored() -> None:
    reply = parse_reply("  \t0 ,\n{  4  } , RobotMode()  \r\n")
    assert (reply.error_id, reply.body, reply.echo) == (0, "4", "RobotMode()")


def test_missing_echo_gives_empty_string() -> None:
    reply = parse_reply("-2,{not tcp mode or system is starting}")
    assert reply.error_id == -2
    assert reply.body == "not tcp mode or system is starting"
    assert reply.echo == ""


def test_empty_body_and_negative_error_ids() -> None:
    reply = parse_reply("-30002,{},Foo(1,x)")
    assert (reply.error_id, reply.body, reply.echo) == (-30002, "", "Foo(1,x)")


def test_frame_attribute_is_the_input_unchanged() -> None:
    frame = "  0,{4},RobotMode()  "
    assert parse_reply(frame).frame == frame


MALFORMED = [
    "",
    "   ",
    "hello",
    "0",
    "0,",
    "0,4,RobotMode()",
    "0 {4},RobotMode()",
    ",{4},RobotMode()",
    "-,{4},RobotMode()",
    "x,{4},RobotMode()",
    "0,{4",
    "0,{{4},RobotMode()",
    "0,{4}RobotMode()",
    "0,{4} RobotMode()",
    "0,[4],RobotMode()",
]


@pytest.mark.parametrize("frame", MALFORMED)
def test_malformed_shapes_raise_malformed_reply(frame: str) -> None:
    with pytest.raises(MalformedReply) as info:
        parse_reply(frame)
    assert isinstance(info.value.text, str)


def test_frame_longer_than_the_limit_is_malformed() -> None:
    with pytest.raises(MalformedReply):
        parse_reply("0,{" + "1" * 70000 + "},A()")
