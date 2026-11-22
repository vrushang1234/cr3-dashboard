"""Ruling 150(c), through the configuration's public loader (T7.16b).

A robot id becomes file and folder names (the end effector's confirmation, the calibration, the
motion records), and Windows refuses a file named for one of its devices: `aux`, `con`, `nul`,
`prn`, `com1` to `com9`, `lpt1` to `lpt9`. The configuration refuses such an id when it is loaded,
with a message that names the id and says why. Any ordinary id is accepted. (The id's own pattern
allows only lower-case letters, digits, `_` and `-`; an id written in capitals is refused by that
pattern with a message that still names the id.)
"""

from __future__ import annotations

from pathlib import Path

import pytest

from backend.core.config import Config, load_config
from backend.core.errors import ConfigError
from tests.coreutil import config_document, robot_entry, write_config

RESERVED = [
    "aux",
    "con",
    "nul",
    "prn",
    *[f"com{n}" for n in range(1, 10)],
    *[f"lpt{n}" for n in range(1, 10)],
]
ORDINARY = ["cr3", "cr3b", "arm1", "com10", "lpt0", "com0", "console", "auxiliary", "a-con", "nul2"]


def _load(tmp_path: Path, *ids: str) -> Config:
    robots = [robot_entry(i, f"192.168.5.{11 + n}") for n, i in enumerate(ids)]
    return load_config(write_config(tmp_path / "config.yaml", config_document(robots=robots)))


@pytest.mark.parametrize("robot_id", RESERVED)
def test_a_reserved_windows_device_name_is_refused_and_named(tmp_path: Path, robot_id: str) -> None:
    with pytest.raises(ConfigError) as caught:
        _load(tmp_path, robot_id)
    text = "\n".join(caught.value.problems)
    assert f'"{robot_id}"' in text, text
    assert "reserved Windows device name" in text, text
    assert "robots[0].id" in text, text


@pytest.mark.parametrize("robot_id", ["AUX", "Con", "NUL", "pRn", "COM1", "Com9", "LPT1", "lPt9"])
def test_a_reserved_name_in_capitals_is_refused_and_named_too(
    tmp_path: Path, robot_id: str
) -> None:
    with pytest.raises(ConfigError) as caught:
        _load(tmp_path, robot_id)
    text = "\n".join(caught.value.problems)
    assert robot_id in text, text
    assert "robots[0].id" in text, text


@pytest.mark.parametrize("robot_id", ORDINARY)
def test_an_ordinary_id_is_accepted(tmp_path: Path, robot_id: str) -> None:
    config = _load(tmp_path, robot_id)
    assert [r.id for r in config.robots] == [robot_id]


def test_the_reserved_id_of_a_second_robot_is_refused_with_its_place(tmp_path: Path) -> None:
    with pytest.raises(ConfigError) as caught:
        _load(tmp_path, "cr3", "com3")
    text = "\n".join(caught.value.problems)
    assert '"com3"' in text, text
    assert "robots[1].id" in text, text
    assert '"cr3"' not in text, text


def test_every_reserved_id_of_a_file_is_reported_not_only_the_first(tmp_path: Path) -> None:
    with pytest.raises(ConfigError) as caught:
        _load(tmp_path, "aux", "ok", "prn")
    text = "\n".join(caught.value.problems)
    assert '"aux"' in text, text
    assert '"prn"' in text, text
