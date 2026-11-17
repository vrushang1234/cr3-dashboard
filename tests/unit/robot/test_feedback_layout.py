"""LAYOUT against protocol.md section 6.2 and against the vendor SDK's MyType (read as text)."""

import re
import struct
from pathlib import Path

from backend.robot import feedback

REPO_ROOT = Path(__file__).resolve().parents[3]
PROTOCOL_MD = REPO_ROOT / "docs" / "architecture" / "protocol.md"
SDK_FILE = REPO_ROOT / "third_party" / "dobot" / "python-sdk-v3" / "dobot_api.py"

_ROW = re.compile(r"\| (\d+) \| (\d+) \| (\w+) \| (\d+) \| (.+?) \| (.*?) \| (.*?) \| ")
_SDK_SIZES = {"int64": 8, "uint64": 8, "float64": 8, "byte": 1}


def sdk_name(cell: str) -> str:
    """The first backticked word of the SDK column (notes may follow it)."""
    match = re.match(r"`?([\w\[\]]+)`?", cell)
    return match.group(1) if match else ""


def spec_rows() -> list[tuple[int, int, str, int, str, str]]:
    rows = []
    for line in PROTOCOL_MD.read_text(encoding="utf-8").splitlines():
        match = _ROW.match(line)
        if match:
            offset, size, kind, count, field, _guide, sdk = match.groups()
            rows.append(
                (int(offset), int(size), kind, int(count), field.strip("*`"), sdk_name(sdk))
            )
    return rows


def sdk_fields() -> list[tuple[str, int, int]]:
    """(name, offset, size) of every MyType field, packed in order, skipping comment lines."""
    text = SDK_FILE.read_text(encoding="utf-8")
    lines = text[text.index("MyType = np.dtype([") :].splitlines()
    kept: list[str] = []
    for line in lines:
        if line.strip().startswith("#"):
            continue
        kept.append(line)
        if line.rstrip().endswith("])"):
            break
    block = "\n".join(kept)
    pattern = re.compile(r"\(\s*'([\w\[\]]+)'\s*,\s*np\.(\w+)\s*,?\s*(?:\((\d+),\))?\s*\)")
    fields = []
    offset = 0
    for name, kind, shape in pattern.findall(block):
        size = _SDK_SIZES[kind] * (int(shape) if shape else 1)
        fields.append((name, offset, size))
        offset += size
    return fields


def test_the_spec_table_has_76_rows_and_layout_has_the_same() -> None:
    assert len(spec_rows()) == 76
    assert len(feedback.LAYOUT) == 76


def test_layout_equals_the_specification_row_for_row() -> None:
    actual = [
        (r.offset, r.size, r.kind, r.count, r.name, r.sdk_name or "") for r in feedback.LAYOUT
    ]
    assert actual == spec_rows()


def test_layout_is_contiguous_from_0_to_1440() -> None:
    position = 0
    for row in feedback.LAYOUT:
        assert row.offset == position, row.name
        assert row.size > 0
        position += row.size
    assert position == 1440


def test_decoded_field_count() -> None:
    assert sum(1 for r in feedback.LAYOUT if r.kind != "pad") == 65


def test_constants() -> None:
    assert feedback.PACKET_SIZE == 1440
    assert feedback.TEST_VALUE == 0x0123456789ABCDEF
    assert feedback.TEST_VALUE_OFFSET == 48
    assert bytes.fromhex("efcdab8967452301") == feedback.TEST_VALUE_BYTES
    assert feedback.NOMINAL_PERIOD_MS == 8
    assert struct.pack("<Q", feedback.TEST_VALUE) == feedback.TEST_VALUE_BYTES


def test_struct_format_is_the_documented_one_and_1440_bytes() -> None:
    documented = re.search(r"^<H6xQQQQ8x\S+$", PROTOCOL_MD.read_text(encoding="utf-8"), re.M)
    assert documented is not None
    assert documented.group(0) == feedback.STRUCT_FORMAT
    assert struct.calcsize(feedback.STRUCT_FORMAT) == 1440


def test_len_rows_carry_the_sdk_name_len() -> None:
    by_name = {r.name: r for r in feedback.LAYOUT}
    assert by_name["message_size"].sdk_name == "len"
    assert by_name["reserved_0002"].sdk_name == "len"


def test_every_sdk_field_matches_the_layout_rows_that_carry_its_name() -> None:
    fields = sdk_fields()
    assert len(fields) >= 75
    for name, offset, size in fields:
        rows = [r for r in feedback.LAYOUT if r.sdk_name == name]
        assert rows, f"no LAYOUT row carries the SDK name {name}"
        assert min(r.offset for r in rows) == offset, name
        assert sum(r.size for r in rows) == size, name


def test_sdk_parse_found_the_whole_dtype() -> None:
    fields = sdk_fields()
    names = [n for n, _, _ in fields]
    assert names[0] == "len"
    assert "dummy" not in names  # the commented-out line is skipped
    assert {n: o for n, o, _ in fields}["test_value"] == 48
    assert fields[-1][1] + fields[-1][2] <= 1440
