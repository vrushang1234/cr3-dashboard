"""T6.18 A1, T6.1 acceptance 3 to 5: the gripper's register rules and conversions (gripper.md 1, 6).

The expectations are written from the specification's tables, not from the product's code.
"""

from __future__ import annotations

import ast
import itertools
import math
import sys
from pathlib import Path

import pytest

from backend.robot import dh_ag145
from backend.robot.dh_ag145 import (
    GRASP_NAMES,
    READABLE,
    WRITABLE,
    GripperStatus,
    check_read,
    check_write,
    decode_status,
    direction_finding,
    opening_to_register,
    register_to_opening,
)

# What the specification allows (gripper.md 6; M6 section 3).
_READ_ADDRESSES = frozenset({256, 257, 259, 512, 513, 514, 769})
_ALLOWED_WRITES: dict[int, range] = {256: range(1, 2), 257: range(20, 101), 259: range(1001)}
_ADDRESS_RANGE = range(1100)  # covers every register named in gripper.md 6 (up to 1040)

_BAD_NUMBERS: list[object] = [True, False, 1.0, 0.5, math.nan, math.inf, "1", None]


# -- the constants --------------------------------------------------------------------------------


def test_c3_the_register_constants() -> None:
    assert dh_ag145.REG_INITIALISE == 256
    assert dh_ag145.REG_FORCE == 257
    assert dh_ag145.REG_POSITION == 259
    assert dh_ag145.REG_INIT_STATE == 512
    assert dh_ag145.REG_GRIP_STATE == 513
    assert dh_ag145.REG_ACTUAL_POSITION == 514
    assert dh_ag145.REG_INIT_DIRECTION == 769
    assert _READ_ADDRESSES == READABLE
    assert {k: (v.start, v.stop, v.step) for k, v in WRITABLE.items()} == {
        256: (1, 2, 1),
        257: (20, 101, 1),
        259: (0, 1001, 1),
    }
    assert GRASP_NAMES == ("moving", "at_target", "holding", "dropped")


# -- c3: check_write ------------------------------------------------------------------------------


def test_c3_check_write_passes_exactly_the_specified_pairs() -> None:
    passed: set[tuple[int, int]] = set()
    for address in _ADDRESS_RANGE:
        values = range(-5, 1105) if address in _ALLOWED_WRITES else range(-5, 330)
        for value in values:
            try:
                check_write(address, value)
            except ValueError:
                continue
            passed.add((address, value))
    expected = {(a, v) for a, r in _ALLOWED_WRITES.items() for v in r}
    assert passed == expected


def test_c3_register_256_takes_only_one_every_value_0_to_255() -> None:
    results = {}
    for value in range(256):
        try:
            check_write(256, value)
        except ValueError:
            results[value] = False
        else:
            results[value] = True
    assert [v for v, ok in results.items() if ok] == [1]
    assert results[165] is False  # 0xA5: full initialise, never written


@pytest.mark.parametrize("address", [768, 770, 771, 772, 773, 769, 1024, 1026, 1029, 1040])
@pytest.mark.parametrize("value", [0, 1, 165, 500, 1000, 65535])
def test_c3_named_registers_are_never_written(address: int, value: int) -> None:
    with pytest.raises(ValueError, match=r".*"):
        check_write(address, value)


@pytest.mark.parametrize("address", [-1, 65535, 65536, 10**9])
def test_c3_check_write_refuses_addresses_outside_the_range(address: int) -> None:
    with pytest.raises(ValueError, match=r".*"):
        check_write(address, 1)


@pytest.mark.parametrize("bad", _BAD_NUMBERS)
def test_c3_check_write_refuses_booleans_floats_and_non_numbers(bad: object) -> None:
    with pytest.raises(ValueError, match=r".*"):
        check_write(259, bad)  # type: ignore[arg-type]
    with pytest.raises(ValueError, match=r".*"):
        check_write(bad, 500)  # type: ignore[arg-type]


def test_c3_check_write_boundaries() -> None:
    for address, value in [(257, 20), (257, 100), (259, 0), (259, 1000), (256, 1)]:
        check_write(address, value)
    for address, value in [(257, 19), (257, 101), (259, -1), (259, 1001), (256, 0), (256, 2)]:
        with pytest.raises(ValueError, match=r".*"):
            check_write(address, value)


# -- c3: check_read -------------------------------------------------------------------------------


def test_c3_check_read_single_registers_exhaustively() -> None:
    passed = set()
    for address in range(-3, 1100):
        try:
            check_read(address, 1)
        except ValueError:
            continue
        passed.add(address)
    assert passed == _READ_ADDRESSES


def test_c3_check_read_counts_exhaustively() -> None:
    for address, count in itertools.product(range(250, 780), range(1, 5)):
        covered = set(range(address, address + count))
        try:
            check_read(address, count)
        except ValueError:
            assert not covered <= _READ_ADDRESSES, (address, count)
        else:
            assert covered <= _READ_ADDRESSES, (address, count)


def test_c3_check_read_allows_the_three_status_registers_together() -> None:
    check_read(512, 3)
    check_read(512, 1)
    check_read(513, 2)
    with pytest.raises(ValueError, match=r".*"):
        check_read(512, 4)  # includes 515
    check_read(256, 2)  # 256 and 257 are both readable
    with pytest.raises(ValueError, match=r".*"):
        check_read(256, 4)  # includes 258, which is not


@pytest.mark.parametrize("address", [0, 255, 258, 260, 511, 515, 768, 770, 1024, 65535])
def test_c3_check_read_refuses_other_registers(address: int) -> None:
    with pytest.raises(ValueError, match=r".*"):
        check_read(address, 1)


@pytest.mark.parametrize("bad", _BAD_NUMBERS)
def test_c3_check_read_refuses_bad_types(bad: object) -> None:
    with pytest.raises(ValueError, match=r".*"):
        check_read(bad, 1)  # type: ignore[arg-type]
    with pytest.raises(ValueError, match=r".*"):
        check_read(512, bad)  # type: ignore[arg-type]


@pytest.mark.parametrize("count", [0, -1])
def test_c3_check_read_refuses_a_non_positive_count(count: int) -> None:
    with pytest.raises(ValueError, match=r".*"):
        check_read(512, count)


# -- c4: conversions ------------------------------------------------------------------------------


@pytest.mark.parametrize("open_at_1000", [True, False])
def test_c4_round_trip_over_the_whole_range(open_at_1000: bool) -> None:
    for opening in range(1001):
        register = opening_to_register(opening, open_at_1000=open_at_1000)
        assert 0 <= register <= 1000
        assert register_to_opening(register, open_at_1000=open_at_1000) == opening
    for register in range(1001):
        opening = register_to_opening(register, open_at_1000=open_at_1000)
        assert opening_to_register(opening, open_at_1000=open_at_1000) == register


def test_c4_the_direction_of_each_setting() -> None:
    assert opening_to_register(1000, open_at_1000=True) == 1000
    assert opening_to_register(0, open_at_1000=True) == 0
    assert opening_to_register(250, open_at_1000=True) == 250
    assert opening_to_register(1000, open_at_1000=False) == 0
    assert opening_to_register(0, open_at_1000=False) == 1000
    assert opening_to_register(250, open_at_1000=False) == 750
    assert register_to_opening(1000, open_at_1000=True) == 1000
    assert register_to_opening(1000, open_at_1000=False) == 0
    assert register_to_opening(0, open_at_1000=False) == 1000
    assert register_to_opening(750, open_at_1000=False) == 250


_OUT_OF_RANGE: list[object] = [-1, 1001, 65535, 10**9, True, False, 1.0, 500.5, math.nan, None, "5"]


@pytest.mark.parametrize("open_at_1000", [True, False])
@pytest.mark.parametrize("bad", _OUT_OF_RANGE)
def test_c4_conversions_refuse_out_of_range_values(bad: object, open_at_1000: bool) -> None:
    with pytest.raises(ValueError, match=r".*"):
        opening_to_register(bad, open_at_1000=open_at_1000)  # type: ignore[arg-type]
    with pytest.raises(ValueError, match=r".*"):
        register_to_opening(bad, open_at_1000=open_at_1000)  # type: ignore[arg-type]


@pytest.mark.parametrize("open_at_1000", [True, False])
def test_c4_decode_status_for_every_valid_value(open_at_1000: bool) -> None:
    for init, grip in itertools.product((0, 1), range(4)):
        for position in range(1001):
            status = decode_status([init, grip, position], open_at_1000=open_at_1000)
            assert isinstance(status, GripperStatus)
            assert status.initialised is (init == 1)
            assert status.grasp == GRASP_NAMES[grip]
            assert status.register_position == position
            assert status.opening_permille == (position if open_at_1000 else 1000 - position)


def test_c4_decode_status_accepts_a_tuple() -> None:
    assert decode_status((1, 2, 1000), open_at_1000=True) == GripperStatus(
        initialised=True, grasp="holding", opening_permille=1000, register_position=1000
    )


@pytest.mark.parametrize(
    "values",
    [
        [2, 0, 0],
        [-1, 0, 0],
        [65535, 0, 0],
        [0, 4, 0],
        [0, -1, 0],
        [0, 65535, 0],
        [0, 0, 1001],
        [0, 0, -1],
        [0, 0, 65535],
        [True, 0, 0],
        [0, True, 0],
        [0, 0, True],
        [0.0, 0, 0],
        [0, 0.0, 0],
        [0, 0, 0.0],
        [0, 0],
        [0, 0, 0, 0],
        [],
    ],
)
@pytest.mark.parametrize("open_at_1000", [True, False])
def test_c4_decode_status_refuses_beyond_its_range(
    values: list[object], open_at_1000: bool
) -> None:
    with pytest.raises(ValueError, match=r".*"):
        decode_status(values, open_at_1000=open_at_1000)  # type: ignore[arg-type]


@pytest.mark.parametrize(
    ("position", "finding"),
    [
        (0, "open_at_0"),
        (50, "open_at_0"),
        (51, "no_end"),
        (500, "no_end"),
        (949, "no_end"),
        (950, "open_at_1000"),
        (1000, "open_at_1000"),
    ],
)
def test_c4_direction_finding_at_its_boundaries(position: int, finding: str) -> None:
    assert direction_finding(position) == finding


def test_c4_direction_finding_end_band_parameter() -> None:
    assert direction_finding(100, end_band=100) == "open_at_0"
    assert direction_finding(101, end_band=100) == "no_end"
    assert direction_finding(900, end_band=100) == "open_at_1000"
    assert direction_finding(899, end_band=100) == "no_end"


@pytest.mark.parametrize("bad", [-1, 1001, True, 1.0, math.nan, None])
def test_c4_direction_finding_refuses_bad_positions(bad: object) -> None:
    with pytest.raises(ValueError, match=r".*"):
        direction_finding(bad)  # type: ignore[arg-type]


# -- c5: layering ---------------------------------------------------------------------------------


def test_c5_the_new_module_imports_only_the_standard_library() -> None:
    path = Path(dh_ag145.__file__)
    tree = ast.parse(path.read_text(encoding="utf-8"))
    names: list[str] = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            names += [alias.name for alias in node.names]
        elif isinstance(node, ast.ImportFrom):
            assert node.level == 0, "no relative imports"
            assert node.module is not None
            names.append(node.module)
    assert names
    for name in names:
        assert name.split(".")[0] in sys.stdlib_module_names, name


def test_c5_backend_robot_still_imports_only_the_standard_library() -> None:
    standard = sys.stdlib_module_names
    for path in Path("backend/robot").glob("*.py"):
        tree = ast.parse(path.read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            names: list[str] = []
            if isinstance(node, ast.Import):
                names = [alias.name for alias in node.names]
            elif isinstance(node, ast.ImportFrom) and node.module and node.level == 0:
                names = [node.module]
            for name in names:
                root = name.split(".")[0]
                assert root in standard or name.startswith("backend.robot"), (path.name, name)
