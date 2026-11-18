"""Ruling 31: `server.process_priority`, the platform function and the value reported."""

from __future__ import annotations

import logging
from pathlib import Path
from typing import Any

import pytest
import yaml

from backend.core import platform_support
from backend.core.config import load_config
from backend.core.errors import ConfigError
from backend.core.platform_support import (
    NOT_APPLICABLE,
    process_priority,
    set_process_priority,
)

REALTIME = 0x100
NORMAL, ABOVE_NORMAL, HIGH = 0x20, 0x8000, 0x80
SET_INFORMATION = 0x0200


def write_config(tmp_path: Path, server: dict[str, Any] | None) -> Path:
    document: dict[str, Any] = {
        "config_version": 1,
        "robots": [
            {
                "id": "cr3",
                "driver": "dobot_cr_v3",
                "model": "CR3",
                "address": {"host": "192.168.5.11"},
            }
        ],
    }
    if server is not None:
        document["server"] = server
    path = tmp_path / "config.yaml"
    path.write_text(yaml.safe_dump(document, sort_keys=False), encoding="utf-8")
    return path


class FakeKernel:
    """The five kernel32 functions of the priority code, recording every call."""

    OWN = 0xFFFF

    def __init__(
        self,
        *,
        initial: int = NORMAL,
        open_fails: bool = False,
        set_fails: bool = False,
        get_fails: bool = False,
    ) -> None:
        self.classes: dict[int, int] = {}
        self.initial = initial
        self.open_fails = open_fails
        self.set_fails = set_fails
        self.get_fails = get_fails
        self.requested: list[int] = []
        self.open_access: list[int] = []
        self.closed: list[int] = []
        self.calls: list[str] = []
        self._error = 0

    def get_last_error(self) -> int:
        return self._error

    def GetCurrentProcess(self) -> int:
        self.calls.append("GetCurrentProcess")
        return self.OWN

    def OpenProcess(self, access: int, inherit: bool, pid: int) -> int:  # noqa: ARG002
        self.calls.append("OpenProcess")
        self.open_access.append(access)
        if self.open_fails:
            self._error = 5
            return 0
        return pid + 1000

    def SetPriorityClass(self, handle: int, code: int) -> int:
        self.calls.append("SetPriorityClass")
        self.requested.append(code)
        if self.set_fails:
            self._error = 5
            return 0
        self.classes[handle] = code
        return 1

    def GetPriorityClass(self, handle: int) -> int:
        self.calls.append("GetPriorityClass")
        if self.get_fails:
            self._error = 6
            return 0
        return self.classes.get(handle, self.initial)

    def CloseHandle(self, handle: int) -> int:
        self.calls.append("CloseHandle")
        self.closed.append(handle)
        return 1


def warnings_of(caplog: pytest.LogCaptureFixture) -> list[logging.LogRecord]:
    return [r for r in caplog.records if r.levelno >= logging.WARNING]


# -- configuration --------------------------------------------------------------------------------


@pytest.mark.parametrize("value", ["normal", "above_normal", "high"])
def test_the_three_values_load(tmp_path: Path, value: str) -> None:
    config = load_config(write_config(tmp_path, {"process_priority": value}))
    assert config.server.process_priority == value


def test_the_default_is_above_normal(tmp_path: Path) -> None:
    assert load_config(write_config(tmp_path, None)).server.process_priority == "above_normal"
    assert load_config(write_config(tmp_path, {})).server.process_priority == "above_normal"


@pytest.mark.parametrize("value", ["realtime", "real_time", "idle", "High", "", 3])
def test_an_unknown_value_is_a_configuration_error_with_a_plain_message(
    tmp_path: Path, value: object
) -> None:
    with pytest.raises(ConfigError) as info:
        load_config(write_config(tmp_path, {"process_priority": value}))
    problems = info.value.problems
    assert any(p.startswith("config.yaml: server.process_priority") for p in problems), problems
    assert all(p.isascii() and "Traceback" not in p for p in problems)


# -- the platform function through a fake library -------------------------------------------------


@pytest.mark.parametrize(
    ("setting", "code"), [("normal", NORMAL), ("above_normal", ABOVE_NORMAL), ("high", HIGH)]
)
def test_each_setting_maps_to_its_class_and_the_class_is_read_back(setting: str, code: int) -> None:
    library = FakeKernel(initial=0x4000)
    assert set_process_priority(setting, library=library) == setting
    assert library.requested == [code]
    assert library.classes[FakeKernel.OWN] == code


@pytest.mark.parametrize(
    ("setting", "code"), [("normal", NORMAL), ("above_normal", ABOVE_NORMAL), ("high", HIGH)]
)
def test_another_process_is_opened_with_set_access_set_and_closed(setting: str, code: int) -> None:
    library = FakeKernel()
    assert set_process_priority(setting, pid=4242, library=library) == setting
    assert library.requested == [code]
    assert library.classes[4242 + 1000] == code
    assert library.open_access[0] & SET_INFORMATION
    assert set(library.closed) == {4242 + 1000}
    assert len(library.closed) == library.calls.count("OpenProcess")  # every handle is closed


def test_the_class_returned_is_the_one_read_back_not_the_one_asked_for() -> None:
    class Stubborn(FakeKernel):
        def SetPriorityClass(self, handle: int, code: int) -> int:  # noqa: ARG002
            self.requested.append(code)
            return 1  # claims success, changes nothing

    assert set_process_priority("high", library=Stubborn(initial=NORMAL)) == "normal"


def test_a_failing_open_process_warns_and_does_not_raise(
    caplog: pytest.LogCaptureFixture,
) -> None:
    library = FakeKernel(open_fails=True)
    with caplog.at_level(logging.WARNING):
        result = set_process_priority("high", pid=77, library=library)
    assert isinstance(result, str)
    assert library.requested == []
    assert warnings_of(caplog), "no warning was logged"
    assert library.closed == []  # nothing was opened


def test_a_failing_set_priority_class_warns_and_does_not_raise(
    caplog: pytest.LogCaptureFixture,
) -> None:
    library = FakeKernel(set_fails=True, initial=NORMAL)
    with caplog.at_level(logging.WARNING):
        result = set_process_priority("above_normal", library=library)
    assert result == "normal"  # what is in force is still reported
    assert warnings_of(caplog)
    caplog.clear()
    library = FakeKernel(set_fails=True, initial=NORMAL)
    with caplog.at_level(logging.WARNING):
        set_process_priority("above_normal", pid=9, library=library)
    assert warnings_of(caplog)
    assert library.closed.count(9 + 1000) >= 1  # the opened handle is closed even on failure


def test_a_class_that_cannot_be_read_is_unknown_and_does_not_raise() -> None:
    assert set_process_priority("high", library=FakeKernel(get_fails=True)) == "unknown"
    assert process_priority(library=FakeKernel(get_fails=True)) == "unknown"
    assert process_priority(5, library=FakeKernel(open_fails=True)) == "unknown"


def test_process_priority_reads_this_or_another_process_and_never_sets() -> None:
    library = FakeKernel(initial=ABOVE_NORMAL)
    assert process_priority(library=library) == "above_normal"
    assert process_priority(123, library=library) == "above_normal"
    assert library.requested == []


@pytest.mark.parametrize(
    "setting",
    ["normal", "above_normal", "high", "realtime", "real_time", "REALTIME", "", "x", "256"],
)
@pytest.mark.parametrize("pid", [None, 31])
def test_the_real_time_class_is_never_requested(setting: str, pid: int | None) -> None:
    library = FakeKernel()
    set_process_priority(setting, pid=pid, library=library)
    assert REALTIME not in library.requested
    assert all(code in (NORMAL, ABOVE_NORMAL, HIGH) for code in library.requested)
    if setting not in ("normal", "above_normal", "high"):
        assert library.requested == []  # an unknown setting changes nothing


# -- other systems --------------------------------------------------------------------------------


def test_off_windows_nothing_is_called_and_the_result_is_not_applicable(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(platform_support, "_WINDOWS", False)

    def boom(*_args: object, **_kwargs: object) -> None:
        raise AssertionError("the Windows API was touched")

    monkeypatch.setattr(platform_support, "_PriorityApi", boom)
    assert NOT_APPLICABLE == "not_applicable"
    for setting in ("normal", "above_normal", "high", "realtime"):
        assert set_process_priority(setting) == NOT_APPLICABLE
        assert set_process_priority(setting, pid=1) == NOT_APPLICABLE
    assert process_priority() == NOT_APPLICABLE
    assert process_priority(1) == NOT_APPLICABLE
