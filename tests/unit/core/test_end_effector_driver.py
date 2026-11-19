"""T6.7: the pure helpers of ``DhAg145Driver`` (M6 section 7; gripper.md 3 to 8).

The driver builds the text of every exchange with the gripper and reads the replies. Every
expectation here is written from gripper.md 3, 4 and 6, protocol.md 10 and ruling 120(a): the
read set {256, 257, 259, 512, 513, 514, 769}; the write list 256 with 1, 257 with 20 to 100, 259
with 0 to 1000; the status registers keep their ranges when read, the setting registers 257 and
259 are read as any 16-bit value.
"""

from __future__ import annotations

from typing import Any

import pytest
from hypothesis import given
from hypothesis import strategies as st

from backend.core.config import EndEffectorConfig
from backend.core.drivers import DhAg145Driver, end_effector_driver
from tests.eeutil import READABLE_REGISTERS, WRITE_ALLOWED, allow_list_problem

DRIVER = DhAg145Driver()
FORBIDDEN_WRITES = [
    (256, 0),
    (256, 2),
    (256, 165),  # the full initialise: never (gripper.md 6)
    (257, 19),
    (257, 101),
    (259, -1),
    (259, 1001),
    *[(address, 1) for address in (258, 512, 513, 514, *range(768, 774), 1024, 1026)],
    *[(address, 0) for address in range(1029, 1041)],
    (0, 0),
    (65535, 1),
]


def test_the_driver_is_implemented_and_registered() -> None:
    driver = end_effector_driver("dh_ag145")
    assert driver.implemented() is True
    assert driver.name == "dh_ag145"
    described = driver.describe(EndEffectorConfig(driver="dh_ag145", name="G"))
    assert (described.opening_min_permille, described.opening_max_permille) == (0, 1000)
    assert (described.force_min_percent, described.force_max_percent) == (20, 100)


# -- the builders -------------------------------------------------------------------------------


def test_the_builders_exact_texts() -> None:
    assert DRIVER.create_master(1) == "ModbusCreate(127.0.0.1,60000,1,1)"
    assert DRIVER.create_master(247) == "ModbusCreate(127.0.0.1,60000,247,1)"
    assert DRIVER.close_master(0) == "ModbusClose(0)"
    assert DRIVER.close_master(4) == "ModbusClose(4)"
    assert DRIVER.read_registers(0, 512, 3) == "GetHoldRegs(0,512,3,U16)"
    assert DRIVER.read_registers(3, 769, 1) == "GetHoldRegs(3,769,1,U16)"
    assert DRIVER.read_registers(1, 256, 2) == "GetHoldRegs(1,256,2,U16)"  # 256 and 257
    assert DRIVER.write_register(0, 256, 1) == "SetHoldRegs(0,256,1,{1},U16)"
    assert DRIVER.write_register(2, 257, 20) == "SetHoldRegs(2,257,1,{20},U16)"
    assert DRIVER.write_register(4, 259, 1000) == "SetHoldRegs(4,259,1,{1000},U16)"


@pytest.mark.parametrize(("address", "value"), FORBIDDEN_WRITES)
def test_write_register_refuses_every_register_and_value_outside_the_list(
    address: int, value: int
) -> None:
    with pytest.raises(ValueError, match=r"."):
        DRIVER.write_register(0, address, value)


@pytest.mark.parametrize("value", [True, False, 1.0, 500.0, float("nan"), "1", None])
def test_write_register_refuses_values_that_are_not_integers(value: Any) -> None:
    for address in (256, 257, 259):
        with pytest.raises(ValueError, match=r"."):
            DRIVER.write_register(0, address, value)


@pytest.mark.parametrize(
    ("address", "count"),
    [(258, 1), (256, 4), (257, 3), (513, 3), (514, 2), (511, 2), (768, 1), (770, 1), (1024, 1),
     (0, 1), (512, 0), (512, -1), (True, 1), (512, True), (512.0, 3)],
)  # fmt: skip
def test_read_registers_refuses_every_register_outside_the_read_set(
    address: Any, count: Any
) -> None:
    with pytest.raises(ValueError, match=r"."):
        DRIVER.read_registers(0, address, count)


@pytest.mark.parametrize("index", [-1, 5, True])
def test_the_index_is_0_to_4(index: Any) -> None:
    for build in (
        lambda: DRIVER.close_master(index),
        lambda: DRIVER.read_registers(index, 512, 3),
        lambda: DRIVER.write_register(index, 259, 500),
    ):
        with pytest.raises(ValueError, match=r"."):
            build()


@pytest.mark.parametrize("slave_id", [0, 248, True, 1.0])
def test_create_master_refuses_a_slave_id_outside_1_to_247(slave_id: Any) -> None:
    with pytest.raises(ValueError, match=r"."):
        DRIVER.create_master(slave_id)


@given(
    index=st.integers(-2, 6),
    address=st.one_of(st.integers(-5, 1100), st.sampled_from([256, 257, 259, 165, 768])),
    value=st.one_of(st.integers(-5, 70_000), st.sampled_from([0, 1, 165, 20, 100, 1000])),
)
def test_write_register_never_builds_a_text_outside_the_allow_list(
    index: int, address: int, value: int
) -> None:
    """The last line of defence (gripper.md 6, 9): whatever the caller passes, a ``SetHoldRegs``
    text exists only for 256 with 1, 257 with 20 to 100 and 259 with 0 to 1000.

    Proven by breaking the product: with ``dh_ag145.check_write(address, value)`` removed from
    ``DhAg145Driver.write_register`` this fails (hypothesis finds 256 with 165 at once).
    """
    try:
        text = DRIVER.write_register(index, address, value)
    except ValueError:
        assert not (
            0 <= index <= 4 and address in WRITE_ALLOWED and value in WRITE_ALLOWED[address]
        )
        return
    assert allow_list_problem(text) is None, text
    assert text == f"SetHoldRegs({index},{address},1,{{{value}}},U16)"


@given(index=st.integers(0, 4), address=st.integers(240, 1050), count=st.integers(-1, 5))
def test_read_registers_never_builds_a_text_outside_the_read_set(
    index: int, address: int, count: int
) -> None:
    try:
        text = DRIVER.read_registers(index, address, count)
    except ValueError:
        assert not (
            1 <= count <= 4
            and all(r in READABLE_REGISTERS for r in range(address, address + count))
        )
        return
    assert allow_list_problem(text) is None, text


# -- the reply parsers ---------------------------------------------------------------------------


@pytest.mark.parametrize(("body", "index"), [("0", 0), ("4", 4), ("2", 2)])
def test_master_index_reads_the_one_integer_0_to_4(body: str, index: int) -> None:
    assert DRIVER.master_index(body) == index


@pytest.mark.parametrize("body", ["5", "-1", "", "1,2", "x", "1.0", "{1}", "0x1", "99999999999"])
def test_master_index_refuses_any_other_body(body: str) -> None:
    """gripper.md 3 step 2: any other value is a rejected exchange."""
    assert DRIVER.master_index(body) is None


@pytest.mark.parametrize(
    ("body", "address", "count", "values"),
    [
        ("0,0,0", 512, 3, (0, 0, 0)),
        ("1,3,1000", 512, 3, (1, 3, 1000)),
        ("1,2,514", 512, 3, (1, 2, 514)),
        ("0", 256, 1, (0,)),
        ("1", 256, 1, (1,)),
        ("1", 769, 1, (1,)),
        # ruling 120(a): the setting registers are read as any 16-bit value
        ("0", 257, 1, (0,)),
        ("150", 257, 1, (150,)),
        ("65535", 257, 1, (65535,)),
        ("4000", 259, 1, (4000,)),
        ("65535", 259, 1, (65535,)),
        ("1,65535", 256, 2, (1, 65535)),
    ],
)
def test_register_values_accepts_each_value_in_its_registers_range(
    body: str, address: int, count: int, values: tuple[int, ...]
) -> None:
    assert DRIVER.register_values(body, address, count) == values


@pytest.mark.parametrize(
    ("body", "address", "count"),
    [
        ("2,1,1000", 512, 3),  # 512 is 0 or 1
        ("1,4,1000", 512, 3),  # 513 is 0 to 3
        ("1,1,1001", 512, 3),  # 514 is 0 to 1000
        ("1,1,-1", 512, 3),
        ("2", 256, 1),
        ("2", 769, 1),
        ("65536", 257, 1),  # beyond 16 bits
        ("-1", 259, 1),
        ("1,1", 512, 3),  # too few
        ("1,1,1,1", 512, 3),  # too many
        ("", 257, 1),
        ("1.5", 257, 1),  # not an integer
        ("abc", 259, 1),
        ("1,x,3", 512, 3),
        ("{1,1,1000}", 512, 3),
    ],
)
def test_register_values_refuses_a_wrong_count_a_value_out_of_range_or_not_an_integer(
    body: str, address: int, count: int
) -> None:
    assert DRIVER.register_values(body, address, count) is None


def test_register_values_refuses_a_register_outside_the_read_set() -> None:
    with pytest.raises(ValueError, match=r"."):
        DRIVER.register_values("0", 258, 1)
    with pytest.raises(ValueError, match=r"."):
        DRIVER.register_values("0,0,0,0", 513, 4)
