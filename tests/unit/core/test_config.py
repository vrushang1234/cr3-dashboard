"""T2.1 criteria 1 to 4: the configuration of core.md 2 (one case per field of 2.1)."""

from __future__ import annotations

import copy
import json
import re
import socket
from pathlib import Path
from typing import Any

import pytest
import yaml

from backend.core.config import (
    AddressConfig,
    config_to_json,
    load_config,
    resolve_data_dir,
    with_addresses,
)
from backend.core.errors import ConfigError

ROOT = Path(__file__).resolve().parents[3]
CORE_MD = ROOT / "docs/architecture/core.md"


def minimal() -> dict[str, Any]:
    return {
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


def second_robot() -> dict[str, Any]:
    return {
        "id": "cr3b",
        "driver": "dobot_cr_v3",
        "model": "CR3",
        "address": {"host": "192.168.5.12"},
    }


_TOKEN = re.compile(r"([A-Za-z_][A-Za-z_0-9]*)|\[(\d+)\]")


def set_path(doc: dict[str, Any], path: str, value: Any) -> dict[str, Any]:
    """A copy of `doc` with the dotted/indexed `path` set (created if missing)."""
    out = copy.deepcopy(doc)
    node: Any = out
    tokens = [(m.group(1), m.group(2)) for m in _TOKEN.finditer(path)]
    for i, (name, index) in enumerate(tokens):
        last = i == len(tokens) - 1
        key: Any = name if name else int(index)
        if last:
            node[key] = value
        else:
            nxt = tokens[i + 1]
            if isinstance(node, dict) and key not in node:
                node[key] = [] if nxt[1] is not None else {}
            node = node[key]
    return out


def write(tmp_path: Path, doc: dict[str, Any] | str, name: str = "config.yaml") -> Path:
    path = tmp_path / name
    text = doc if isinstance(doc, str) else yaml.safe_dump(doc, sort_keys=False)
    path.write_text(text, encoding="utf-8")
    return path


def problems_of(tmp_path: Path, doc: dict[str, Any] | str) -> tuple[str, ...]:
    with pytest.raises(ConfigError) as info:
        load_config(write(tmp_path, doc))
    return info.value.problems


def assert_field_named(tmp_path: Path, doc: dict[str, Any], field: str) -> None:
    problems = problems_of(tmp_path, doc)
    assert problems, "no problems reported"
    assert any(p.startswith(f"config.yaml: {field}") for p in problems), problems


# -- criterion 1: the example file ----------------------------------------------------------------


def test_example_file_is_the_text_of_core_md_2_3_and_loads() -> None:
    text = CORE_MD.read_text(encoding="utf-8")
    section = text.split("### 2.3", 1)[1]
    block = re.search(r"```yaml\n(.*?)```", section, re.DOTALL)
    assert block is not None
    example = (ROOT / "config.example.yaml").read_bytes()
    assert example == block.group(1).encode("utf-8")
    config = load_config(ROOT / "config.example.yaml")
    assert config.robots[0].id == "cr3"
    assert config.robots[0].address.host == "192.168.5.11"
    assert config.robots[0].joint_limits_deg is None


# -- defaults (core.md 2.1) -----------------------------------------------------------------------


def test_every_default_of_2_1(tmp_path: Path) -> None:
    config = load_config(write(tmp_path, minimal()))
    assert config.config_version == 1
    server = config.server
    assert (server.host, server.port, server.data_dir) == ("127.0.0.1", 8000, "data")
    assert (server.idle_disable_s, server.telemetry_hz, server.plot_batch_ms) == (600, 30, 100)
    assert server.console_log_level == "info"
    assert (config.limits.joint_speed_cap_deg_s, config.limits.tool_speed_cap_mm_s) == (18.0, 250.0)
    assert (config.recording.max_duration_s, config.recording.min_free_mb) == (3600, 500)
    sim = config.simulator
    assert (sim.time_scale, sim.feedback_period_s) == (1.0, 0.008)
    assert (sim.initial_powered, sim.initial_enabled) == (True, False)
    assert (sim.studio_speed_ratio, sim.demo_motion) == (50.0, False)
    robot = config.robots[0]
    assert robot.name == "cr3"
    assert (robot.address.dashboard_port, robot.address.motion_port) == (29999, 30003)
    assert robot.address.feedback_port == 30004
    assert robot.joint_limits_deg is None
    assert robot.joint_limit_margin_deg == 3.0
    assert (robot.payload.mass_kg, tuple(robot.payload.center_mm)) == (1.3, (0.0, 0.0, 60.0))
    assert robot.end_effector is None
    assert robot.alarm_refresh_s == 2.0
    assert robot.reserve_stop_connection is False


def test_end_effector_defaults(tmp_path: Path) -> None:
    doc = set_path(minimal(), "robots[0].end_effector", {"driver": "dh_ag145"})
    effector = load_config(write(tmp_path, doc)).robots[0].end_effector
    assert effector is not None
    assert (effector.driver, effector.name, effector.slave_id) == ("dh_ag145", "DH AG-105-145", 1)
    assert effector.open_at_1000 is True  # gripper.md 2 (M6): optional, so old files stay valid


def test_end_effector_open_at_1000_may_be_false(tmp_path: Path) -> None:
    doc = set_path(
        minimal(), "robots[0].end_effector", {"driver": "dh_ag145", "open_at_1000": False}
    )
    effector = load_config(write(tmp_path, doc)).robots[0].end_effector
    assert effector is not None
    assert effector.open_at_1000 is False


def test_a_full_valid_file_loads(tmp_path: Path) -> None:
    doc = minimal()
    doc["server"] = {
        "host": "127.0.0.1",
        "port": 9000,
        "data_dir": "somewhere",
        "idle_disable_s": 120,
        "telemetry_hz": 60,
        "plot_batch_ms": 500,
        "console_log_level": "debug",
    }
    doc["limits"] = {"joint_speed_cap_deg_s": 36.0, "tool_speed_cap_mm_s": 100.0}
    doc["recording"] = {"max_duration_s": 14400, "min_free_mb": 100000}
    doc["robots"][0].update(
        name="Arm 1",
        joint_limits_deg=[
            [-178, 178],
            [-135, 135],
            [-150, 150],
            [-178, 178],
            [-178, 178],
            [-360, 360],
        ],
        joint_limit_margin_deg=20.0,
        payload={"mass_kg": 3.0, "center_mm": [500, -500, 0]},
        end_effector={"driver": "dh_ag145", "name": "Gripper", "slave_id": 247},
        alarm_refresh_s=30.0,
        reserve_stop_connection=True,
    )
    doc["robots"][0]["address"].update(dashboard_port=1, motion_port=2, feedback_port=65535)
    doc["simulator"] = {
        "time_scale": 100,
        "feedback_period_s": 0.2,
        "initial_powered": False,
        "initial_enabled": False,
        "studio_speed_ratio": 100,
        "demo_motion": True,
    }
    config = load_config(write(tmp_path, doc))
    assert config.robots[0].joint_limits_deg is not None
    assert len(config.robots[0].joint_limits_deg) == 6
    assert config.server.port == 9000


# -- criterion 2: one case per field, violations name the field path ------------------------------

VIOLATIONS: list[tuple[str, Any]] = [
    ("config_version", 0),
    ("config_version", "1"),
    ("config_version", None),
    ("server.host", "0.0.0.0"),
    ("server.host", "localhost"),
    ("server.port", 1023),
    ("server.port", 65536),
    ("server.port", "8000"),
    ("server.port", 8000.5),
    ("server.data_dir", 5),
    ("server.idle_disable_s", 59.9),
    ("server.idle_disable_s", 3600.1),
    ("server.idle_disable_s", "600"),
    ("server.telemetry_hz", 4),
    ("server.telemetry_hz", 61),
    ("server.plot_batch_ms", 49),
    ("server.plot_batch_ms", 501),
    ("server.console_log_level", "trace"),
    ("server.console_log_level", "INFO"),
    ("limits.joint_speed_cap_deg_s", 0.9),
    ("limits.joint_speed_cap_deg_s", 36.1),
    ("limits.tool_speed_cap_mm_s", 9.9),
    ("limits.tool_speed_cap_mm_s", 250.1),
    ("limits.tool_speed_cap_mm_s", 251),
    ("recording.max_duration_s", 9.9),
    ("recording.max_duration_s", 14400.1),
    ("recording.min_free_mb", 99),
    ("recording.min_free_mb", 100001),
    ("robots[0].id", "Cr3"),
    ("robots[0].id", "1cr3"),
    ("robots[0].id", ""),
    ("robots[0].id", "a" * 33),
    ("robots[0].id", "cr 3"),
    ("robots[0].id", 3),
    ("robots[0].name", ""),
    ("robots[0].name", "n" * 41),
    ("robots[0].name", "café"),
    ("robots[0].name", "tab\there"),
    ("robots[0].driver", "other"),
    ("robots[0].driver", None),
    ("robots[0].model", "CR5"),
    ("robots[0].model", "cr3"),
    ("robots[0].address.host", "robot.local"),
    ("robots[0].address.host", "256.1.1.1"),
    ("robots[0].address.host", "192.168.5"),
    ("robots[0].address.host", "::1"),
    ("robots[0].address.host", 5),
    ("robots[0].address.dashboard_port", 0),
    ("robots[0].address.dashboard_port", 65536),
    ("robots[0].address.motion_port", 0),
    ("robots[0].address.motion_port", 65536),
    ("robots[0].address.feedback_port", 0),
    ("robots[0].address.feedback_port", 65536),
    ("robots[0].joint_limit_margin_deg", 0.4),
    ("robots[0].joint_limit_margin_deg", 20.1),
    ("robots[0].payload.mass_kg", -0.1),
    ("robots[0].payload.mass_kg", 3.1),
    ("robots[0].payload.center_mm", [0, 0]),
    ("robots[0].payload.center_mm", [0, 0, 501]),
    ("robots[0].payload.center_mm", [-501, 0, 0]),
    ("robots[0].payload.center_mm", [0, 0, 0, 0]),
    ("robots[0].alarm_refresh_s", 0.4),
    ("robots[0].alarm_refresh_s", 30.1),
    ("robots[0].reserve_stop_connection", "yes"),
    ("robots[0].end_effector", {"driver": "other"}),
    ("robots[0].end_effector", {"name": "no driver"}),
    ("robots[0].end_effector", {"driver": "dh_ag145", "name": ""}),
    ("robots[0].end_effector", {"driver": "dh_ag145", "name": "n" * 41}),
    ("robots[0].end_effector", {"driver": "dh_ag145", "slave_id": 0}),
    ("robots[0].end_effector", {"driver": "dh_ag145", "slave_id": 248}),
    ("robots[0].end_effector", {"driver": "dh_ag145", "open_at_1000": "yes"}),
    ("robots[0].end_effector", {"driver": "dh_ag145", "open_at_1000": 1}),
    ("simulator.time_scale", 0.09),
    ("simulator.time_scale", 100.1),
    ("simulator.feedback_period_s", 0.0019),
    ("simulator.feedback_period_s", 0.21),
    ("simulator.initial_powered", "yes"),
    ("simulator.initial_enabled", 2),
    ("simulator.studio_speed_ratio", 0.9),
    ("simulator.studio_speed_ratio", 100.1),
    ("simulator.demo_motion", "no"),
]


@pytest.mark.parametrize(("field", "value"), VIOLATIONS)
def test_each_violation_names_its_field_path(tmp_path: Path, field: str, value: Any) -> None:
    assert_field_named(tmp_path, set_path(minimal(), field, value), field)


def test_robots_list_bounds(tmp_path: Path) -> None:
    assert_field_named(tmp_path, set_path(minimal(), "robots", []), "robots")
    doc = minimal()
    doc["robots"] = []
    for n in range(5):
        robot = second_robot()
        robot["id"] = f"r{n}"
        robot["address"]["host"] = f"192.168.5.{20 + n}"
        doc["robots"].append(robot)
    assert_field_named(tmp_path, doc, "robots")
    doc["robots"] = doc["robots"][:4]
    assert len(load_config(write(tmp_path, doc)).robots) == 4
    missing = minimal()
    del missing["robots"]
    assert_field_named(tmp_path, missing, "robots")


@pytest.mark.parametrize("field", ["id", "driver", "model", "address"])
def test_required_robot_fields(tmp_path: Path, field: str) -> None:
    doc = minimal()
    del doc["robots"][0][field]
    assert_field_named(tmp_path, doc, f"robots[0].{field}")


def test_required_address_host(tmp_path: Path) -> None:
    doc = minimal()
    doc["robots"][0]["address"] = {}
    assert_field_named(tmp_path, doc, "robots[0].address.host")


def test_config_version_above_one_has_its_own_message(tmp_path: Path) -> None:
    problems = problems_of(tmp_path, set_path(minimal(), "config_version", 2))
    assert problems[0] == (
        "config.yaml: config_version: 2 is newer than this software understands (1)"
    )


def test_config_version_is_required(tmp_path: Path) -> None:
    doc = minimal()
    del doc["config_version"]
    assert_field_named(tmp_path, doc, "config_version")


def test_unknown_keys_are_refused_at_every_level(tmp_path: Path) -> None:
    for path in (
        "surprise",
        "server.surprise",
        "limits.surprise",
        "recording.surprise",
        "simulator.surprise",
        "robots[0].surprise",
        "robots[0].address.surprise",
        "robots[0].payload.surprise",
    ):
        doc = set_path(minimal(), path, 1)
        if path.endswith("payload.surprise"):
            doc = set_path(doc, "robots[0].payload.mass_kg", 1.0)
            doc = set_path(doc, "robots[0].payload.center_mm", [0, 0, 0])
        assert_field_named(tmp_path, doc, path)


def test_unknown_key_in_end_effector(tmp_path: Path) -> None:
    doc = set_path(minimal(), "robots[0].end_effector", {"driver": "dh_ag145", "x": 1})
    assert_field_named(tmp_path, doc, "robots[0].end_effector.x")


def test_duplicate_yaml_key_is_refused(tmp_path: Path) -> None:
    text = "config_version: 1\nserver:\n  port: 8000\n  port: 8001\nrobots:\n"
    text += "  - {id: cr3, driver: dobot_cr_v3, model: CR3, address: {host: 192.168.5.11}}\n"
    problems = problems_of(tmp_path, text)
    assert any("port" in p for p in problems), problems


def test_duplicate_top_level_key_is_refused(tmp_path: Path) -> None:
    text = "config_version: 1\nconfig_version: 1\nrobots:\n"
    text += "  - {id: cr3, driver: dobot_cr_v3, model: CR3, address: {host: 192.168.5.11}}\n"
    assert problems_of(tmp_path, text)


def test_duplicate_robot_ids(tmp_path: Path) -> None:
    doc = minimal()
    other = second_robot()
    other["id"] = "cr3"
    doc["robots"].append(other)
    problems = problems_of(tmp_path, doc)
    assert any("robots[1].id" in p for p in problems), problems


@pytest.mark.parametrize("port_field", ["dashboard_port", "motion_port", "feedback_port"])
def test_two_robots_may_not_share_a_host_and_port(tmp_path: Path, port_field: str) -> None:
    doc = minimal()
    other = second_robot()
    other["address"] = {"host": "192.168.5.11", port_field: doc_port(port_field)}
    doc["robots"].append(other)
    problems = problems_of(tmp_path, doc)
    assert any(p.startswith("config.yaml: robots[1].address") for p in problems), problems


def doc_port(port_field: str) -> int:
    return {"dashboard_port": 29999, "motion_port": 30003, "feedback_port": 30004}[port_field]


def test_two_robots_on_the_same_host_with_different_ports_are_fine(tmp_path: Path) -> None:
    doc = minimal()
    other = second_robot()
    other["address"] = {
        "host": "192.168.5.11",
        "dashboard_port": 1001,
        "motion_port": 1002,
        "feedback_port": 1003,
    }
    doc["robots"].append(other)
    assert len(load_config(write(tmp_path, doc)).robots) == 2


@pytest.mark.parametrize(
    "pair",
    [
        ("dashboard_port", "motion_port"),
        ("dashboard_port", "feedback_port"),
        ("motion_port", "feedback_port"),
    ],
)
def test_the_three_ports_of_one_robot_are_distinct(tmp_path: Path, pair: tuple[str, str]) -> None:
    doc = minimal()
    doc["robots"][0]["address"] = {pair[0]: 5000, pair[1]: 5000}
    assert problems_of(tmp_path, doc)


def test_several_problems_are_all_reported(tmp_path: Path) -> None:
    doc = set_path(minimal(), "server.port", 80)
    doc = set_path(doc, "limits.tool_speed_cap_mm_s", 400)
    doc = set_path(doc, "robots[0].address.host", "robot.local")
    doc = set_path(doc, "simulator.time_scale", 0)
    problems = problems_of(tmp_path, doc)
    for field in (
        "server.port",
        "limits.tool_speed_cap_mm_s",
        "robots[0].address.host",
        "simulator.time_scale",
    ):
        assert any(f"config.yaml: {field}" in p for p in problems), (field, problems)
    assert len(problems) >= 4


def test_str_of_the_error_is_the_first_problem(tmp_path: Path) -> None:
    doc = set_path(minimal(), "server.port", 80)
    with pytest.raises(ConfigError) as info:
        load_config(write(tmp_path, doc))
    assert str(info.value) == info.value.problems[0]
    assert info.value.problems[0].startswith("config.yaml: server.port")


def test_problem_lines_use_the_file_name_as_given(tmp_path: Path) -> None:
    path = write(tmp_path, set_path(minimal(), "server.port", 80), name="my-config.yaml")
    with pytest.raises(ConfigError) as info:
        load_config(path)
    assert all(p.startswith("my-config.yaml: ") for p in info.value.problems)


def test_missing_and_malformed_files_raise_config_error(tmp_path: Path) -> None:
    with pytest.raises(ConfigError):
        load_config(tmp_path / "absent.yaml")
    assert problems_of(tmp_path, "config_version: [1\n")
    assert problems_of(tmp_path, "just text\n")
    assert problems_of(tmp_path, "")
    assert problems_of(tmp_path, "- 1\n- 2\n")


# -- criterion 3: joint limits, payload, tool speed cap -------------------------------------------

CEILING = [[-360, 360], [-360, 360], [-155, 155], [-360, 360], [-360, 360], [-360, 360]]


def test_joint_limits_equal_to_the_ceiling_are_accepted(tmp_path: Path) -> None:
    doc = set_path(minimal(), "robots[0].joint_limits_deg", CEILING)
    assert load_config(write(tmp_path, doc)).robots[0].joint_limits_deg is not None


@pytest.mark.parametrize(
    "limits",
    [
        [[-360.1, 360], *CEILING[1:]],  # J1 below the ceiling
        [CEILING[0], CEILING[1], [-155.1, 155], *CEILING[3:]],  # J3 ceiling is 155
        [CEILING[0], CEILING[1], [-100, 155.1], *CEILING[3:]],
        [*CEILING[:5], [-360, 361]],
        [[10, 10], *CEILING[1:]],  # lower == upper
        [[20, 10], *CEILING[1:]],  # lower > upper
        CEILING[:5],  # five pairs
        [*CEILING, [-1, 1]],  # seven pairs
        [],
        "not a list",
        [[-1, 1, 2], *CEILING[1:]],
    ],
)
def test_bad_joint_limits_are_refused(tmp_path: Path, limits: Any) -> None:
    assert_field_named(
        tmp_path,
        set_path(minimal(), "robots[0].joint_limits_deg", limits),
        "robots[0].joint_limits_deg",
    )


def test_payload_at_the_model_maximum_is_accepted(tmp_path: Path) -> None:
    doc = set_path(minimal(), "robots[0].payload", {"mass_kg": 3.0, "center_mm": [0, 0, 0]})
    assert load_config(write(tmp_path, doc)).robots[0].payload.mass_kg == 3.0


def test_tool_speed_cap_can_be_lowered_never_raised(tmp_path: Path) -> None:
    low = set_path(minimal(), "limits.tool_speed_cap_mm_s", 10.0)
    assert load_config(write(tmp_path, low)).limits.tool_speed_cap_mm_s == 10.0
    assert_field_named(
        tmp_path,
        set_path(minimal(), "limits.tool_speed_cap_mm_s", 250.5),
        "limits.tool_speed_cap_mm_s",
    )


# -- criterion 4: no network ----------------------------------------------------------------------


def test_load_config_opens_no_socket_and_resolves_no_name(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def forbidden(*args: object, **kwargs: object) -> None:  # noqa: ARG001
        raise AssertionError("load_config touched the network")

    monkeypatch.setattr(socket, "getaddrinfo", forbidden)
    monkeypatch.setattr(socket, "gethostbyname", forbidden)
    monkeypatch.setattr(socket.socket, "connect", forbidden)
    monkeypatch.setattr(socket.socket, "bind", forbidden)
    load_config(write(tmp_path, minimal()))
    bad = set_path(minimal(), "robots[0].address.host", "robot.local")
    assert problems_of(tmp_path, bad)  # a host name is refused, not resolved


# -- the helpers ----------------------------------------------------------------------------------


def test_config_to_json_is_plain_json_with_the_names_of_2_1(tmp_path: Path) -> None:
    config = load_config(write(tmp_path, minimal()))
    data = config_to_json(config)
    assert json.loads(json.dumps(data)) == data  # only plain JSON values
    assert data["config_version"] == 1
    assert data["server"]["port"] == 8000
    assert data["limits"]["tool_speed_cap_mm_s"] == 250.0
    assert data["recording"]["min_free_mb"] == 500
    assert data["simulator"]["feedback_period_s"] == 0.008
    robot = data["robots"][0]
    assert robot["id"] == "cr3"
    assert robot["address"] == {
        "host": "192.168.5.11",
        "dashboard_port": 29999,
        "motion_port": 30003,
        "feedback_port": 30004,
    }
    assert robot["payload"] == {"mass_kg": 1.3, "center_mm": [0.0, 0.0, 60.0]}
    assert robot["joint_limits_deg"] is None
    assert robot["end_effector"] is None


def test_with_addresses_replaces_only_the_named_robots(tmp_path: Path) -> None:
    doc = minimal()
    doc["robots"].append(second_robot())
    config = load_config(write(tmp_path, doc))
    new = with_addresses(
        config,
        {
            "cr3": AddressConfig(
                host="127.0.0.1", dashboard_port=41001, motion_port=41002, feedback_port=41003
            )
        },
    )
    assert new.robots[0].address.host == "127.0.0.1"
    assert new.robots[0].address.feedback_port == 41003
    assert new.robots[1].address == config.robots[1].address
    assert config.robots[0].address.host == "192.168.5.11"  # the original is unchanged
    assert new.robots[0].id == "cr3"
    assert new.server == config.server


def test_config_is_frozen(tmp_path: Path) -> None:
    config = load_config(write(tmp_path, minimal()))
    with pytest.raises((TypeError, ValueError)):
        config.server.port = 9999  # type: ignore[misc]


def test_resolve_data_dir(tmp_path: Path) -> None:
    config = load_config(write(tmp_path, minimal()))
    assert resolve_data_dir(config, tmp_path) == tmp_path / "data"
    absolute = tmp_path / "elsewhere"
    doc = set_path(minimal(), "server.data_dir", str(absolute))
    config = load_config(write(tmp_path, doc))
    assert resolve_data_dir(config, Path("/does/not/matter")) == absolute
    doc = set_path(minimal(), "server.data_dir", "sub/dir")
    config = load_config(write(tmp_path, doc))
    assert resolve_data_dir(config, tmp_path) == tmp_path / "sub" / "dir"
