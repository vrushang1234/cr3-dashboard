"""Single-instance locks and ``server.json`` (``session.md`` 3)."""

from __future__ import annotations

import contextlib
import json
import logging
import os
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any, Final

from backend.core.platform_support import FileLock, user_state_dir
from backend.core.storage import write_atomic

_log = logging.getLogger("cr3.session")

ROBOT_LOCK_ENV: Final = "CR3_ROBOT_LOCK_PATH"
SERVER_INFO_VERSION: Final = 1


@dataclass(frozen=True, slots=True)
class ServerInfo:
    """What ``server.json`` says about a running server. ``pid`` 0 means "not known"."""

    pid: int
    host: str
    port: int
    sim: bool
    server_version: str
    instance_id: str
    started_utc: str

    def to_json(self) -> dict[str, Any]:
        return {"format_version": SERVER_INFO_VERSION, **asdict(self)}


_UNKNOWN_HOLDER: Final = ServerInfo(
    pid=0, host="", port=0, sim=False, server_version="", instance_id="", started_utc=""
)


def _state_dir(data_dir: Path) -> Path:
    return Path(data_dir) / "state"


def _info_path(data_dir: Path) -> Path:
    return _state_dir(data_dir) / "server.json"


def _checkout_lock_path(data_dir: Path) -> Path:
    return _state_dir(data_dir) / "server.lock"


def _read_info(data_dir: Path) -> ServerInfo:
    """What server.json says, or an all-unknown record if it is missing or unusable."""
    try:
        raw = json.loads(_info_path(data_dir).read_text(encoding="utf-8"))
        return ServerInfo(
            pid=int(raw["pid"]),
            host=str(raw["host"]),
            port=int(raw["port"]),
            sim=bool(raw["sim"]),
            server_version=str(raw["server_version"]),
            instance_id=str(raw["instance_id"]),
            started_utc=str(raw["started_utc"]),
        )
    except OSError, ValueError, KeyError, TypeError:
        return _UNKNOWN_HOLDER


class InstanceLocks:
    """The checkout lock, and the robot lock when the server has a real robot."""

    def __init__(self, data_dir: Path, *, need_robot_lock: bool) -> None:
        self._data_dir = Path(data_dir)
        self._checkout = FileLock(_checkout_lock_path(self._data_dir))
        self._robot: FileLock | None = None
        if need_robot_lock:
            override = os.environ.get(ROBOT_LOCK_ENV)
            if override:
                _log.warning("%s is set; using %s as the robot lock", ROBOT_LOCK_ENV, override)
                robot_path = Path(override)
            else:
                robot_path = user_state_dir() / "cr3-dashboard" / "robot.lock"
            self._robot = FileLock(robot_path)
        self._wrote_info = False

    def acquire(self) -> ServerInfo | None:
        """Take the locks. None: all taken. Otherwise what server.json says of the holder
        (all-unknown fields, pid 0, if it says nothing usable)."""
        if not self._checkout.acquire():
            return _read_info(self._data_dir)
        if self._robot is not None and not self._robot.acquire():
            self._checkout.release()
            return _read_info(self._data_dir)
        return None

    def write_info(self, info: ServerInfo) -> None:
        """Atomically write server.json. Needs the checkout lock."""
        data = json.dumps(info.to_json(), indent=2) + "\n"
        write_atomic(_info_path(self._data_dir), data.encode("utf-8"))
        self._wrote_info = True

    def release(self) -> None:
        """Remove server.json (if this process wrote it) and free the locks."""
        if self._wrote_info or self._checkout.held:
            with contextlib.suppress(OSError):
                _info_path(self._data_dir).unlink()
        self._wrote_info = False
        if self._robot is not None:
            self._robot.release()
        self._checkout.release()


def running_server(data_dir: Path) -> ServerInfo | None:
    """For tools: is a server running here? Takes the checkout lock and frees it at once."""
    path = _checkout_lock_path(Path(data_dir))
    if not path.exists():
        return None
    probe = FileLock(path)
    if probe.acquire():
        probe.release()
        return None
    return _read_info(Path(data_dir))
