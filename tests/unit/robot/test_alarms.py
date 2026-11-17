"""AlarmTable against the shipped vendor tables and against small tables written here."""

import json
from pathlib import Path

import pytest

from backend.robot.alarms import DEFAULT_TABLE_DIR, AlarmInfo, AlarmTable
from backend.robot.errors import AlarmTableError
from backend.robot.wire import ErrorIds

REPO_ROOT = Path(__file__).resolve().parents[3]
SHIPPED = REPO_ROOT / "third_party" / "dobot" / "python-sdk-v3"


def clean(text: str) -> str:
    return " ".join(text.split())


def raw(name: str) -> list[dict]:
    return json.loads((SHIPPED / name).read_text(encoding="utf-8"))


@pytest.fixture(scope="module")
def table() -> AlarmTable:
    return AlarmTable.load()


def test_default_directory_is_the_shipped_one() -> None:
    assert Path(DEFAULT_TABLE_DIR).resolve() == SHIPPED.resolve()


def test_counts(table: AlarmTable) -> None:
    assert table.controller_count == 569
    assert table.servo_count == 88


def test_controller_alarm_17(table: AlarmTable) -> None:
    info = table.controller(17)
    assert info == AlarmInfo(
        alarm_id=17,
        source="controller",
        known=True,
        level=5,
        description="Inverse kinematics error with no solution",
        cause="",
        solution="Reselect the movement points",
    )


def test_joint_limit_alarms(table: AlarmTable) -> None:
    assert table.controller(64).description == "Positive limit alarm of Joint1"
    assert table.controller(75).description == "Negative limit alarm of Joint6"
    for joint in range(1, 7):
        assert table.controller(64 + 2 * (joint - 1)).description.startswith(
            f"Positive limit alarm of Joint{joint}"
        )
        assert table.controller(65 + 2 * (joint - 1)).description.startswith(
            f"Negative limit alarm of Joint{joint}"
        )


def test_duplicate_ids_keep_the_first_entry(table: AlarmTable) -> None:
    entries = [e for e in raw("alarm_controller.json") if e["id"] in (42688, 42689, 42690)]
    assert len(entries) == 6  # each appears twice in the shipped file
    for alarm_id in (42688, 42689, 42690):
        first = next(e for e in entries if e["id"] == alarm_id)
        info = table.controller(alarm_id)
        assert info.known
        assert info.description == clean(first["en"]["description"])


def test_collision_ids_are_synthetic(table: AlarmTable) -> None:
    assert table.controller(-2) == AlarmInfo(
        alarm_id=-2,
        source="controller",
        known=True,
        level=None,
        description="Collision detected",
        cause="",
        solution="",
    )
    assert table.controller(-3).description == "SafeSkin collision detected"
    assert table.controller(-3).known
    assert table.controller(-3).level is None


@pytest.mark.parametrize("alarm_id", [999999, -99, -1000])
def test_unknown_id_is_described_not_raised(table: AlarmTable, alarm_id: int) -> None:
    for source, info in (
        ("controller", table.controller(alarm_id)),
        ("servo", table.servo(alarm_id)),
    ):
        assert info.alarm_id == alarm_id
        assert info.source == source
        assert info.known is False
        assert info.level is None
        assert info.description == f"unknown alarm {alarm_id}"
        assert info.cause == ""
        assert info.solution == ""


def test_servo_and_controller_tables_are_separate_namespaces(table: AlarmTable) -> None:
    controller = table.controller(17)
    servo = table.servo(17)
    assert controller.source == "controller"
    assert servo.source == "servo"
    assert controller.description == "Inverse kinematics error with no solution"
    assert servo.description == "Homing error"


def test_text_is_whitespace_normalised(table: AlarmTable) -> None:
    for entry in raw("alarm_servo.json"):
        info = table.servo(entry["id"])
        assert info.description == clean(entry["en"]["description"])
        assert info.solution == clean(entry["en"]["solution"])
        assert info.level == entry["level"]


def test_describe_orders_controller_then_joints(table: AlarmTable) -> None:
    ids = ErrorIds(controller=(17, -2), servo=((), (), (99999,), (), (), (2,)))
    described = table.describe(ids)
    assert [(d.info.source, d.info.alarm_id, d.joint) for d in described] == [
        ("controller", 17, None),
        ("controller", -2, None),
        ("servo", 99999, 3),
        ("servo", 2, 6),
    ]
    assert described[0].summary() == "controller 17: Inverse kinematics error with no solution"
    assert described[1].summary() == "controller -2: Collision detected"
    assert described[3].summary() == (
        f"joint 6 servo 2: {clean(raw('alarm_servo.json')[0]['en']['description'])}"
    )
    assert described[2].summary() == "joint 3 servo 99999: unknown alarm 99999"


def test_describe_empty(table: AlarmTable) -> None:
    assert table.describe(ErrorIds(controller=(), servo=((),) * 6)) == ()


def write_tables(directory: Path, controller: object, servo: object) -> None:
    (directory / "alarm_controller.json").write_text(json.dumps(controller), encoding="utf-8")
    (directory / "alarm_servo.json").write_text(json.dumps(servo), encoding="utf-8")


def entry(alarm_id: int, description: str, level: int = 0) -> dict:
    return {
        "id": alarm_id,
        "level": level,
        "en": {"description": description, "cause": " a\n b ", "solution": "  s  "},
        "zh_CN": {"description": "x", "cause": "", "solution": ""},
    }


def test_small_table_normalises_and_first_duplicate_wins(tmp_path: Path) -> None:
    write_tables(
        tmp_path,
        [entry(1, "  first \t one\n"), entry(1, "second"), entry(2, "other", level=5)],
        [entry(1, "servo one")],
    )
    small = AlarmTable.load(tmp_path)
    assert small.controller_count == 2
    assert small.servo_count == 1
    assert small.controller(1).description == "first one"
    assert small.controller(1).cause == "a b"
    assert small.controller(1).solution == "s"
    assert small.controller(2).level == 5
    assert small.servo(1).description == "servo one"


def test_missing_directory_raises(tmp_path: Path) -> None:
    with pytest.raises(AlarmTableError):
        AlarmTable.load(tmp_path / "does-not-exist")


def test_missing_file_raises(tmp_path: Path) -> None:
    (tmp_path / "alarm_controller.json").write_text("[]", encoding="utf-8")
    with pytest.raises(AlarmTableError):
        AlarmTable.load(tmp_path)


@pytest.mark.parametrize(
    "bad",
    [
        "not json",
        "{}",
        "[1, 2]",
        '[{"id": "x", "en": {"description": "d", "cause": "", "solution": ""}}]',
        '[{"id": 1}]',
        '[{"id": 1, "en": []}]',
    ],
)
def test_bad_table_contents_raise(tmp_path: Path, bad: str) -> None:
    (tmp_path / "alarm_controller.json").write_text(bad, encoding="utf-8")
    (tmp_path / "alarm_servo.json").write_text("[]", encoding="utf-8")
    with pytest.raises(AlarmTableError):
        AlarmTable.load(tmp_path)
