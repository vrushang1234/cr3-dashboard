"""T2.1 criteria 5 and 6: atomic writes, backups, versions and corruption (core.md 9)."""

from __future__ import annotations

import json
import os
import re
from pathlib import Path
from typing import Any

import pytest

from backend.core.errors import StorageError
from backend.core.storage import backup_file, read_versioned, write_atomic, write_versioned

REAL_REPLACE = os.replace


# -- write_atomic ---------------------------------------------------------------------------------


def test_write_atomic_creates_and_replaces(tmp_path: Path) -> None:
    path = tmp_path / "a.bin"
    write_atomic(path, b"one")
    assert path.read_bytes() == b"one"
    write_atomic(path, b"two")
    assert path.read_bytes() == b"two"
    assert sorted(p.name for p in tmp_path.iterdir()) == ["a.bin"]  # no temporary file is left


def test_a_failed_replace_leaves_the_old_content_and_no_partial_file(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = tmp_path / "a.bin"
    write_atomic(path, b"old")

    def broken(src: Any, dst: Any) -> None:  # noqa: ARG001
        raise OSError("disk on fire")

    monkeypatch.setattr(os, "replace", broken)
    with pytest.raises((StorageError, OSError)):
        write_atomic(path, b"new" * 100000)
    monkeypatch.undo()
    assert path.read_bytes() == b"old"
    assert not [p for p in tmp_path.iterdir() if p.name == "a.bin" and p.stat().st_size != 3]


def test_a_failed_first_write_leaves_no_file_under_the_final_name(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = tmp_path / "fresh.bin"

    def broken(src: Any, dst: Any) -> None:  # noqa: ARG001
        raise OSError("no")

    monkeypatch.setattr(os, "replace", broken)
    with pytest.raises((StorageError, OSError)):
        write_atomic(path, b"data")
    assert not path.exists()


def test_a_failure_before_the_replace_leaves_the_old_content(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = tmp_path / "a.bin"
    write_atomic(path, b"old")

    def broken(fd: int) -> None:  # noqa: ARG001
        raise OSError("fsync failed")

    monkeypatch.setattr(os, "fsync", broken)
    with pytest.raises((StorageError, OSError)):
        write_atomic(path, b"new")
    monkeypatch.undo()
    assert path.read_bytes() == b"old"


def test_permission_error_from_replace_is_retried_five_times(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = tmp_path / "a.bin"
    calls: list[int] = []

    def flaky(src: Any, dst: Any) -> None:
        calls.append(1)
        if len(calls) <= 5:
            raise PermissionError("held by another program")
        REAL_REPLACE(src, dst)

    monkeypatch.setattr(os, "replace", flaky)
    write_atomic(path, b"finally")
    assert path.read_bytes() == b"finally"
    assert len(calls) == 6  # one attempt plus five retries


def test_permission_error_that_never_clears_is_a_storage_error(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = tmp_path / "a.bin"
    write_atomic(path, b"old")
    calls: list[int] = []

    def stuck(src: Any, dst: Any) -> None:  # noqa: ARG001
        calls.append(1)
        raise PermissionError("held")

    monkeypatch.setattr(os, "replace", stuck)
    with pytest.raises(StorageError) as info:
        write_atomic(path, b"new")
    assert info.value.path == path
    assert len(calls) == 6
    monkeypatch.undo()
    assert path.read_bytes() == b"old"


# -- backup_file ----------------------------------------------------------------------------------

STAMPED = re.compile(r"^a\.json\.\d{8}T\d{6}Z\.bak$")


def test_backup_file_copies_into_backups_kind(tmp_path: Path) -> None:
    data_dir = tmp_path / "data"
    target = tmp_path / "a.json"
    target.write_bytes(b'{"x": 1}')
    backup = backup_file(target, kind="points", data_dir=data_dir)
    assert backup is not None
    assert backup.parent == data_dir / "backups" / "points"
    assert STAMPED.match(backup.name)
    assert backup.read_bytes() == b'{"x": 1}'
    assert target.read_bytes() == b'{"x": 1}'


def test_backup_of_a_missing_file_is_none(tmp_path: Path) -> None:
    assert backup_file(tmp_path / "absent.json", kind="points", data_dir=tmp_path / "d") is None


def test_only_the_ten_newest_backups_per_kind_are_kept(tmp_path: Path) -> None:
    data_dir = tmp_path / "data"
    folder = data_dir / "backups" / "points"
    folder.mkdir(parents=True)
    old = [f"a.json.2020010{d}T000000Z.bak" for d in range(1, 10)] + [
        "a.json.20200110T000000Z.bak",
        "a.json.20200111T000000Z.bak",
        "a.json.20200112T000000Z.bak",
    ]
    for name in old:
        (folder / name).write_bytes(b"old")
    other = data_dir / "backups" / "config"
    other.mkdir(parents=True)
    (other / "keep.bak").write_bytes(b"x")
    target = tmp_path / "a.json"
    target.write_bytes(b"new")
    created = backup_file(target, kind="points", data_dir=data_dir)
    assert created is not None
    remaining = sorted(p.name for p in folder.iterdir())
    assert len(remaining) == 10
    assert created.name in remaining
    assert remaining[:-1] == sorted(old)[-9:]  # the nine newest of the old ones
    assert (other / "keep.bak").exists()  # another kind is untouched


def test_keep_argument(tmp_path: Path) -> None:
    folder = tmp_path / "data" / "backups" / "k"
    folder.mkdir(parents=True)
    for d in range(1, 6):
        (folder / f"a.json.2020010{d}T000000Z.bak").write_bytes(b"o")
    target = tmp_path / "a.json"
    target.write_bytes(b"n")
    backup_file(target, kind="k", data_dir=tmp_path / "data", keep=2)
    assert len(list(folder.iterdir())) == 2


# -- read_versioned -------------------------------------------------------------------------------


def doc(version: int = 1, **extra: Any) -> dict[str, Any]:
    return {"format_version": version, **extra}


def read(path: Path, data_dir: Path, *, current: int = 1, fail_closed: bool = False) -> Any:
    return read_versioned(
        path, kind="things", current_version=current, data_dir=data_dir, fail_closed=fail_closed
    )


def test_missing_file_gives_none(tmp_path: Path) -> None:
    assert read(tmp_path / "t.json", tmp_path / "d") == (None, None)


def test_current_version_is_used(tmp_path: Path) -> None:
    path = tmp_path / "t.json"
    path.write_text(json.dumps(doc(1, value=7)), encoding="utf-8")
    assert read(path, tmp_path / "d") == ({"format_version": 1, "value": 7}, None)


def test_a_newer_version_is_refused_and_the_file_is_never_touched(tmp_path: Path) -> None:
    path = tmp_path / "t.json"
    text = json.dumps(doc(2, value=7))
    path.write_text(text, encoding="utf-8")
    with pytest.raises(StorageError) as info:
        read(path, tmp_path / "d")
    assert "was written by a newer version of this software" in str(info.value)
    assert info.value.path == path
    assert path.read_text(encoding="utf-8") == text
    assert [p.name for p in tmp_path.iterdir() if p.name.startswith("t.json")] == ["t.json"]


def test_a_newer_version_is_refused_even_when_fail_closed(tmp_path: Path) -> None:
    path = tmp_path / "t.json"
    path.write_text(json.dumps(doc(9)), encoding="utf-8")
    with pytest.raises(StorageError):
        read(path, tmp_path / "d", fail_closed=True)
    assert path.exists()


def corrupt_siblings(directory: Path) -> list[Path]:
    return [p for p in directory.iterdir() if ".corrupt-" in p.name]


@pytest.mark.parametrize(
    "content",
    [
        b"{not json",
        b"",
        b"[1, 2]",
        b'"text"',
        b"\xff\xfe\x00",
        b'{"value": 1}',
        b'{"format_version": "1"}',
    ],
)
def test_a_corrupt_file_is_renamed_and_the_newest_valid_backup_is_loaded(
    tmp_path: Path, content: bytes
) -> None:
    data_dir = tmp_path / "data"
    path = tmp_path / "t.json"
    write_versioned(path, doc(1, value=1), kind="things", data_dir=data_dir, backup=True)
    write_versioned(path, doc(1, value=2), kind="things", data_dir=data_dir, backup=True)
    path.write_bytes(content)
    result, used = read(path, data_dir)
    assert result is not None
    assert result["format_version"] == 1
    assert used is not None
    assert (data_dir / "backups" / "things" / used).exists()
    assert not path.exists() or path.read_bytes() != content  # the bad file is out of the way
    siblings = corrupt_siblings(tmp_path)
    assert len(siblings) == 1
    assert siblings[0].read_bytes() == content
    assert siblings[0].name.startswith("t.json.corrupt-") or siblings[0].name.startswith(
        "t.corrupt-"
    )


def test_an_invalid_newest_backup_is_skipped_for_an_older_valid_one(tmp_path: Path) -> None:
    data_dir = tmp_path / "data"
    folder = data_dir / "backups" / "things"
    folder.mkdir(parents=True)
    (folder / "t.json.20200101T000000Z.bak").write_text(
        json.dumps(doc(1, value="old")), encoding="utf-8"
    )
    (folder / "t.json.20200102T000000Z.bak").write_text("garbage", encoding="utf-8")
    path = tmp_path / "t.json"
    path.write_text("broken", encoding="utf-8")
    result, used = read(path, data_dir)
    assert result == {"format_version": 1, "value": "old"}
    assert used == "t.json.20200101T000000Z.bak"


def test_a_corrupt_file_without_any_backup_gives_the_empty_value(tmp_path: Path) -> None:
    path = tmp_path / "t.json"
    path.write_text("broken", encoding="utf-8")
    assert read(path, tmp_path / "data") == (None, None)
    assert len(corrupt_siblings(tmp_path)) == 1


def test_fail_closed_never_renames_or_falls_back(tmp_path: Path) -> None:
    data_dir = tmp_path / "data"
    path = tmp_path / "t.json"
    write_versioned(path, doc(1, value=1), kind="things", data_dir=data_dir, backup=True)
    write_versioned(path, doc(1, value=2), kind="things", data_dir=data_dir, backup=True)
    path.write_text("broken", encoding="utf-8")
    with pytest.raises(StorageError) as info:
        read(path, data_dir, fail_closed=True)
    assert info.value.path == path
    assert path.read_text(encoding="utf-8") == "broken"
    assert corrupt_siblings(tmp_path) == []


def test_fail_closed_still_reads_a_good_or_missing_file(tmp_path: Path) -> None:
    path = tmp_path / "t.json"
    assert read(path, tmp_path / "d", fail_closed=True) == (None, None)
    path.write_text(json.dumps(doc(1, value=3)), encoding="utf-8")
    assert read(path, tmp_path / "d", fail_closed=True)[0] == {"format_version": 1, "value": 3}


# -- write_versioned ------------------------------------------------------------------------------


def test_write_versioned_round_trips(tmp_path: Path) -> None:
    path = tmp_path / "sub" / "t.json"
    path.parent.mkdir()
    document = doc(1, items=[1, 2, 3], name="café")
    first = write_versioned(path, document, kind="things", data_dir=tmp_path / "d", backup=True)
    assert first is None  # nothing to back up the first time
    assert read(path, tmp_path / "d")[0] == document
    second = write_versioned(
        path, doc(1, items=[]), kind="things", data_dir=tmp_path / "d", backup=True
    )
    assert second is not None
    assert second.parent == tmp_path / "d" / "backups" / "things"
    assert (
        json.loads(second.read_text(encoding="utf-8")) == document
    )  # the backup holds the old one
    assert read(path, tmp_path / "d")[0] == doc(1, items=[])


def test_write_versioned_without_backup_makes_none(tmp_path: Path) -> None:
    path = tmp_path / "t.json"
    write_versioned(path, doc(1, v=1), kind="things", data_dir=tmp_path / "d", backup=False)
    result = write_versioned(
        path, doc(1, v=2), kind="things", data_dir=tmp_path / "d", backup=False
    )
    assert result is None
    assert not (tmp_path / "d" / "backups").exists()
