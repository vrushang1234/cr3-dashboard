"""WP11 (`M7-hardening.md` 11.3): the PC is kept awake while an arm is enabled (`session.md` 10.3).

A real server (in this process) on a fake robot: Enable, then Disable. Recorded: every `set(wanted)`
the server makes, and, on Windows, every `SetThreadExecutionState` flag word the keep-awake thread
really passed to the system (the real call is still made). Expected on Windows: `0x80000001`
(continuous and system required) after Enable, `0x80000000` (continuous alone) after Disable, and
`0x80000000` when the server closes. Off Windows the keep-awake is a no-op: only the `set` calls
are checked. Windows-only lines: the stand-in for `ctypes.WinDLL` (`_spy_on_dll`) and the flag asserts.
"""

from __future__ import annotations

import ctypes
from typing import Any

import pytest

from backend.core.platform_support import KeepAwake
from tests.conftest import ServerFactory
from tests.integration.test_review_exit import enable_through_the_api
from tests.serverutil import request
from tests.support import wait_until
from tests.windows.probeutil import WINDOWS, Probe

pytestmark = pytest.mark.serial  # b: measures what is requested and reports it

ES_CONTINUOUS = 0x80000000
ES_SYSTEM_REQUIRED = 0x00000001


def _spy_on_dll(flags: list[int]) -> Any:  # Windows only
    """A stand-in for `ctypes.WinDLL` whose `SetThreadExecutionState` notes the flag word it was
    given and then makes the real call (the product's private calls are not touched)."""
    real_dll = ctypes.WinDLL  # type: ignore[attr-defined]

    class Function:
        def __init__(self, function: Any) -> None:
            object.__setattr__(self, "_function", function)

        def __call__(self, word: int) -> Any:
            flags.append(int(word))
            return self._function(word)  # type: ignore[attr-defined]

        def __setattr__(self, name: str, value: Any) -> None:
            setattr(self._function, name, value)  # type: ignore[attr-defined]

    class Spy:
        def __init__(self, *args: Any, **kwargs: Any) -> None:
            object.__setattr__(self, "_dll", real_dll(*args, **kwargs))

        def __getattr__(self, name: str) -> Any:
            attribute = getattr(self._dll, name)  # type: ignore[attr-defined]
            return Function(attribute) if name == "SetThreadExecutionState" else attribute

        def __setattr__(self, name: str, value: Any) -> None:
            setattr(self._dll, name, value)  # type: ignore[attr-defined]

    return Spy


class Recorder(KeepAwake):
    def __init__(self) -> None:
        super().__init__()
        self.calls: list[bool] = []

    def set(self, wanted: bool) -> None:
        self.calls.append(wanted)
        super().set(wanted)


def test_flags_are_requested_on_enable_and_released_on_disable(
    server_factory: ServerFactory, monkeypatch: pytest.MonkeyPatch, probe: Probe
) -> None:
    flags: list[int] = []
    if WINDOWS:  # Windows only
        monkeypatch.setattr(ctypes, "WinDLL", _spy_on_dll(flags))
    rig = server_factory(robots=1)
    recorder = Recorder()
    rig.runtime.keep_awake = recorder
    wait_until(lambda: len(recorder.calls) >= 2, 5.0, "the supervisor's calls")
    client = enable_through_the_api(rig)
    try:
        wait_until(lambda: recorder.calls[-1] is True, 5.0, "keep-awake requested")
        wait_until(lambda: not WINDOWS or bool(flags), 5.0, "the request reaching the system")
        asked_while_enabled = list(flags)
        response = request(rig, "POST", "/robots/r0/disable", client_id="tab-a")
        assert response.status_code == 202, response.text
        wait_until(lambda: recorder.calls[-1] is False, 8.0, "keep-awake released")
        wait_until(lambda: not WINDOWS or len(flags) >= 2, 5.0, "the release reaching the system")
    finally:
        client.close()
    probe.record("set_calls_wanted", ",".join(str(w) for w in recorder.calls[-4:]))
    probe.record(
        "flags_while_enabled", ",".join(f"0x{f:08X}" for f in asked_while_enabled) or "none"
    )
    probe.record("flags_after_disable", ",".join(f"0x{f:08X}" for f in flags) or "none")
    assert True in recorder.calls
    assert recorder.calls[-1] is False
    if WINDOWS:  # Windows only
        assert asked_while_enabled[-1:] == [ES_CONTINUOUS | ES_SYSTEM_REQUIRED], flags
        assert flags[-1] == ES_CONTINUOUS, flags
