"""Helpers shared by the tests of the server core, session layer and tools."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import yaml

from backend.core.config import Config, RobotConfig, load_config


def config_document(
    *,
    robots: list[dict[str, Any]] | None = None,
    **sections: dict[str, Any],
) -> dict[str, Any]:
    """A valid configuration document; `sections` adds or replaces top-level sections."""
    document: dict[str, Any] = {
        "config_version": 1,
        "robots": robots
        or [
            {
                "id": "cr3",
                "driver": "dobot_cr_v3",
                "model": "CR3",
                "address": {"host": "192.168.5.11"},
            }
        ],
    }
    document.update(sections)
    return document


def robot_entry(robot_id: str = "cr3", host: str = "192.168.5.11", **extra: Any) -> dict[str, Any]:
    address: dict[str, Any] = {"host": host}
    address.update(extra.pop("address", {}))
    return {
        "id": robot_id,
        "driver": "dobot_cr_v3",
        "model": "CR3",
        "address": address,
        **extra,
    }


def write_config(path: Path, document: dict[str, Any]) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(yaml.safe_dump(document, sort_keys=False), encoding="utf-8")
    return path


def make_config(tmp_path: Path, document: dict[str, Any] | None = None) -> Config:
    return load_config(write_config(tmp_path / "config.yaml", document or config_document()))


def make_robot(
    tmp_path: Path, robot_id: str = "cr3", host: str = "192.168.5.11", **extra: Any
) -> RobotConfig:
    config = make_config(tmp_path, config_document(robots=[robot_entry(robot_id, host, **extra)]))
    return config.robots[0]
