"""Configuration: schema, loading and validation (``core.md`` 2)."""

from __future__ import annotations

import ipaddress
from collections.abc import Mapping
from pathlib import Path
from typing import Annotated, Any, Literal, Self

import yaml
from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    ValidationError,
    ValidationInfo,
    field_validator,
    model_validator,
)
from pydantic_core import PydanticCustomError

from backend.core.errors import ConfigError, UnknownRobot
from backend.core.models import ROBOT_MODELS

CONFIG_VERSION = 1

_ID_PATTERN = r"^[a-z][a-z0-9_-]{0,31}$"
_WINDOWS_DEVICE_NAMES = frozenset(
    {"con", "prn", "aux", "nul"}
    | {f"com{n}" for n in range(1, 10)}
    | {f"lpt{n}" for n in range(1, 10)}
)
_PRINTABLE_PATTERN = r"^[\x20-\x7e]{1,40}$"

# Strict scalars: no "5" for an int, no true for a number. An int is accepted for a float.
Int = Annotated[int, Field(strict=True)]
Float = Annotated[float, Field(strict=True, allow_inf_nan=False)]
Str = Annotated[str, Field(strict=True)]
Bool = Annotated[bool, Field(strict=True)]

_FROZEN = ConfigDict(frozen=True, extra="forbid")


def _problem(sub: str, message: str) -> PydanticCustomError:
    """A validation error whose field path continues with ``sub`` (see ``_describe``)."""
    return PydanticCustomError("cr3_problem", message, {"sub": sub})


class AddressConfig(BaseModel):
    """Where a robot's controller is."""

    model_config = _FROZEN

    host: Str
    dashboard_port: Annotated[Int, Field(ge=1, le=65535)] = 29999
    motion_port: Annotated[Int, Field(ge=1, le=65535)] = 30003
    feedback_port: Annotated[Int, Field(ge=1, le=65535)] = 30004

    @field_validator("host")
    @classmethod
    def _ipv4_literal(cls, value: str) -> str:
        try:
            ipaddress.IPv4Address(value)
        except ValueError:
            raise PydanticCustomError(
                "cr3_problem", '"{host}" is not an IPv4 address', {"host": value}
            ) from None
        return value

    @model_validator(mode="after")
    def _distinct_ports(self) -> Self:
        if self.dashboard_port == self.motion_port:
            raise _problem("motion_port", "must differ from dashboard_port")
        if self.dashboard_port == self.feedback_port:
            raise _problem("feedback_port", "must differ from dashboard_port")
        if self.motion_port == self.feedback_port:
            raise _problem("feedback_port", "must differ from motion_port")
        return self


class PayloadConfig(BaseModel):
    """The tool payload sent with every enable."""

    model_config = _FROZEN

    mass_kg: Annotated[Float, Field(ge=0.0)] = 1.3
    center_mm: tuple[
        Annotated[Float, Field(ge=-500.0, le=500.0)],
        Annotated[Float, Field(ge=-500.0, le=500.0)],
        Annotated[Float, Field(ge=-500.0, le=500.0)],
    ] = (0.0, 0.0, 60.0)


class EndEffectorConfig(BaseModel):
    """The gripper or other tool on the flange."""

    model_config = _FROZEN

    driver: Literal["dh_ag145"]
    name: Annotated[Str, Field(pattern=_PRINTABLE_PATTERN)] = "DH AG-105-145"
    slave_id: Annotated[Int, Field(ge=1, le=247)] = 1
    # motion.md 2: flange centre to the farthest point of the end effector (lever arms only).
    reach_mm: Annotated[Float, Field(ge=0.0, le=500.0)] = 200.0
    # gripper.md 2: whether register value 1000 is the fully open end (M6).
    open_at_1000: Bool = True


class RobotConfig(BaseModel):
    """One robot (``robots[]`` of ``core.md`` 2.1)."""

    model_config = _FROZEN

    id: Annotated[Str, Field(pattern=_ID_PATTERN)]
    name: Annotated[Str, Field(pattern=_PRINTABLE_PATTERN)]
    driver: Literal["dobot_cr_v3"]
    model: Str
    address: AddressConfig
    joint_limits_deg: tuple[tuple[Float, Float], ...] | None = None
    joint_limit_margin_deg: Annotated[Float, Field(ge=0.5, le=20.0)] = 3.0
    payload: PayloadConfig = PayloadConfig()
    end_effector: EndEffectorConfig | None = None
    alarm_refresh_s: Annotated[Float, Field(ge=0.5, le=30.0)] = 2.0
    reserve_stop_connection: Bool = False
    # motion.md 2 and 17: false switches off every use of the controller's kinematics commands.
    straight_line_motion: Bool = True

    @model_validator(mode="before")
    @classmethod
    def _default_name(cls, data: Any) -> Any:
        if isinstance(data, dict) and "name" not in data and isinstance(data.get("id"), str):
            data = {**data, "name": data["id"]}
        return data

    @field_validator("id")
    @classmethod
    def _not_a_reserved_device_name(cls, value: str) -> str:
        # Ruling 150(c): the id becomes file and folder names, and Windows reserves these names
        # (with or without an extension, in any letter case).
        if value.split(".", 1)[0].casefold() in _WINDOWS_DEVICE_NAMES:
            raise PydanticCustomError(
                "cr3_problem",
                '"{id}" is a reserved Windows device name, and a robot id becomes file and '
                "folder names, which Windows would refuse; choose another id",
                {"id": value},
            )
        return value

    @field_validator("model")
    @classmethod
    def _known_model(cls, value: str) -> str:
        if value not in ROBOT_MODELS:
            raise PydanticCustomError(
                "cr3_problem",
                '"{model}" is not a known model (known: {known})',
                {"model": value, "known": ", ".join(ROBOT_MODELS)},
            )
        return value

    @field_validator("joint_limits_deg")
    @classmethod
    def _limits_inside_ceilings(
        cls, value: tuple[tuple[float, float], ...] | None, info: ValidationInfo
    ) -> tuple[tuple[float, float], ...] | None:
        if value is None:
            return None
        spec = ROBOT_MODELS.get(info.data.get("model", ""))
        if spec is None:
            return value
        if len(value) != spec.joint_count:
            raise PydanticCustomError(
                "cr3_problem",
                "needs {count} [lower, upper] pairs, got {got}",
                {"count": spec.joint_count, "got": len(value)},
            )
        for index, ((lower, upper), (floor, ceiling)) in enumerate(
            zip(value, spec.limit_ceilings_deg, strict=True)
        ):
            if lower >= upper:
                raise _problem(f"[{index}]", f"lower ({lower}) must be below upper ({upper})")
            if lower < floor or upper > ceiling:
                raise _problem(
                    f"[{index}]",
                    f"[{lower}, {upper}] is outside the model's ceiling [{floor}, {ceiling}]",
                )
        return value

    @model_validator(mode="after")
    def _soft_range_not_empty(self) -> RobotConfig:
        """BOARD.md ruling 92 (A13): every joint keeps room to move inside its margin.

        The soft range of motion.md 8.1 is ``[lower + margin, upper - margin]``; a joint whose
        soft range holds no angle (``upper - lower <= 2 * margin``) could never be jogged or
        planned, so the configuration is refused with a message naming the joint.
        """
        limits = self.joint_limits_deg
        if limits is None:
            return self
        margin = self.joint_limit_margin_deg
        for index, (lower, upper) in enumerate(limits):
            if lower + margin >= upper - margin:
                raise _problem(
                    f"joint_limits_deg[{index}]",
                    f"[{lower}, {upper}] leaves no room to move inside the margin of {margin} deg "
                    f"at each end (joint_limit_margin_deg); widen the limits to more than "
                    f"{2 * margin} deg apart or lower the margin",
                )
        return self

    @field_validator("payload")
    @classmethod
    def _payload_within_model(cls, value: PayloadConfig, info: ValidationInfo) -> PayloadConfig:
        spec = ROBOT_MODELS.get(info.data.get("model", ""))
        if spec is not None and value.mass_kg > spec.max_payload_kg:
            raise _problem(
                "mass_kg",
                f"{value.mass_kg} kg is above the model's maximum of {spec.max_payload_kg} kg",
            )
        return value


class ServerConfig(BaseModel):
    """The server process."""

    model_config = _FROZEN

    host: Literal["127.0.0.1"] = "127.0.0.1"
    port: Annotated[Int, Field(ge=1024, le=65535)] = 8000
    data_dir: Annotated[Str, Field(min_length=1)] = "data"
    idle_disable_s: Annotated[Float, Field(ge=60.0, le=3600.0)] = 600.0
    telemetry_hz: Annotated[Int, Field(ge=5, le=60)] = 30
    plot_batch_ms: Annotated[Int, Field(ge=50, le=500)] = 100
    console_log_level: Literal["debug", "info", "warning"] = "info"
    process_priority: Literal["normal", "above_normal", "high"] = "above_normal"


class LimitsConfig(BaseModel):
    """Speed caps."""

    model_config = _FROZEN

    joint_speed_cap_deg_s: Annotated[Float, Field(ge=1.0, le=36.0)] = 18.0
    tool_speed_cap_mm_s: Annotated[Float, Field(ge=10.0, le=250.0)] = 250.0


class RecordingConfig(BaseModel):
    """Telemetry recording limits."""

    model_config = _FROZEN

    max_duration_s: Annotated[Float, Field(ge=10.0, le=14400.0)] = 3600.0
    min_free_mb: Annotated[Int, Field(ge=100, le=100000)] = 500


class SimulatorConfig(BaseModel):
    """Options passed to the fake robot with ``--sim``."""

    model_config = _FROZEN

    time_scale: Annotated[Float, Field(ge=0.1, le=100.0)] = 1.0
    feedback_period_s: Annotated[Float, Field(ge=0.002, le=0.2)] = 0.008
    initial_powered: Bool = True
    initial_enabled: Bool = False
    studio_speed_ratio: Annotated[Float, Field(ge=1.0, le=100.0)] = 50.0
    demo_motion: Bool = False


class Config(BaseModel):
    """The whole configuration, format version 1."""

    model_config = _FROZEN

    config_version: Int
    server: ServerConfig = ServerConfig()
    limits: LimitsConfig = LimitsConfig()
    recording: RecordingConfig = RecordingConfig()
    robots: tuple[RobotConfig, ...]
    simulator: SimulatorConfig = SimulatorConfig()

    @field_validator("config_version")
    @classmethod
    def _version(cls, value: int) -> int:
        if value > CONFIG_VERSION:
            raise PydanticCustomError(
                "cr3_problem",
                "{value} is newer than this software understands ({current})",
                {"value": value, "current": CONFIG_VERSION},
            )
        if value != CONFIG_VERSION:
            raise PydanticCustomError(
                "cr3_problem",
                "must be exactly {current}, got {value}",
                {"value": value, "current": CONFIG_VERSION},
            )
        return value

    @field_validator("robots")
    @classmethod
    def _robot_count(cls, value: tuple[RobotConfig, ...]) -> tuple[RobotConfig, ...]:
        if not 1 <= len(value) <= 4:
            raise PydanticCustomError(
                "cr3_problem", "needs 1 to 4 robots, got {got}", {"got": len(value)}
            )
        return value

    @model_validator(mode="after")
    def _unique(self) -> Self:
        found: list[tuple[str, str]] = []
        seen_ids: set[str] = set()
        seen_endpoints: dict[tuple[str, str, int], str] = {}
        for index, robot in enumerate(self.robots):
            if robot.id in seen_ids:
                found.append((f"robots[{index}].id", f'duplicate robot id "{robot.id}"'))
            seen_ids.add(robot.id)
            for port_name in ("dashboard_port", "feedback_port", "motion_port"):
                key = (port_name, robot.address.host, getattr(robot.address, port_name))
                if key in seen_endpoints:
                    found.append(
                        (
                            f"robots[{index}].address.{port_name}",
                            (
                                f"{key[1]}:{key[2]} is already used by robot "
                                f'"{seen_endpoints[key]}" ({port_name})'
                            ),
                        )
                    )
                seen_endpoints.setdefault(key, robot.id)
        if found:
            # One error carries every problem; _describe expands "more" (one path|text per line).
            more = "\n".join(f"{path}|{text}" for path, text in found[1:])
            raise PydanticCustomError(
                "cr3_problem", found[0][1], {"sub": found[0][0], "more": more}
            )
        return self


# --------------------------------------------------------------------------- loading


def _format_loc(loc: tuple[Any, ...]) -> str:
    out = ""
    for part in loc:
        if isinstance(part, int):
            out += f"[{part}]"
        else:
            out += f".{part}" if out else str(part)
    return out or "(file)"


def _describe(error: Mapping[str, Any]) -> tuple[str, str]:
    """Turn one pydantic error into (field path, problem)."""
    path = _format_loc(tuple(error["loc"]))
    ctx = error.get("ctx") or {}
    kind = error["type"]
    if kind == "cr3_problem":
        sub = ctx.get("sub")
        if sub:
            path = (
                sub
                if path == "(file)"
                else (path + sub if sub.startswith("[") else f"{path}.{sub}")
            )
        return path, str(error["msg"])
    if kind == "extra_forbidden":
        return path, "unknown key"
    if kind == "missing":
        if error["loc"] and isinstance(error["loc"][-1], int):
            return path, "has too few items"
        return path, "is required"
    if kind == "string_pattern_mismatch":
        return path, f"{error['input']!r} does not match the allowed pattern ({ctx.get('pattern')})"
    shown = repr(error.get("input"))
    if len(shown) > 60:
        shown = shown[:57] + "..."
    return path, f"{error['msg']} (got {shown})"


def _problems_from(exc: ValidationError, file_name: str) -> list[str]:
    lines = []
    for error in exc.errors():
        path, problem = _describe(error)
        lines.append(f"{file_name}: {path}: {problem}")
        for extra in (error.get("ctx") or {}).get("more", "").split("\n"):
            if extra:
                extra_path, _, extra_text = extra.partition("|")
                lines.append(f"{file_name}: {extra_path}: {extra_text}")
    return lines


def _walk_duplicates(node: yaml.Node, path: str, file_name: str, out: list[str]) -> None:
    if isinstance(node, yaml.MappingNode):
        seen: set[Any] = set()
        for key_node, value_node in node.value:
            key = getattr(key_node, "value", None)
            child = key if not path else f"{path}.{key}"
            if isinstance(key_node, yaml.ScalarNode) and key_node.tag != "tag:yaml.org,2002:merge":
                if key in seen:
                    out.append(
                        f"{file_name}: {child}: duplicate key (line {key_node.start_mark.line + 1})"
                    )
                seen.add(key)
            _walk_duplicates(value_node, str(child), file_name, out)
    elif isinstance(node, yaml.SequenceNode):
        for index, item in enumerate(node.value):
            _walk_duplicates(item, f"{path}[{index}]", file_name, out)


def _parse_yaml(text: str, file_name: str) -> tuple[Any, list[str]]:
    loader = yaml.SafeLoader(text)
    try:
        node = loader.get_single_node()
        if node is None:
            return None, [f"{file_name}: (file): the file is empty"]
        problems: list[str] = []
        _walk_duplicates(node, "", file_name, problems)
        return loader.construct_document(node), problems
    except yaml.YAMLError as exc:
        mark = getattr(exc, "problem_mark", None)
        where = f" (line {mark.line + 1})" if mark is not None else ""
        reason = getattr(exc, "problem", None) or str(exc)
        return None, [f"{file_name}: (file): invalid YAML{where}: {reason}"]
    finally:
        loader.dispose()


def _validate(data: Any, file_name: str) -> tuple[Config | None, list[str]]:
    if not isinstance(data, dict):
        return None, [f"{file_name}: (file): the top level must be a mapping"]
    try:
        return Config.model_validate(data), []
    except ValidationError as exc:
        return None, _problems_from(exc, file_name)


def load_config(path: Path) -> Config:
    """Read and validate a configuration file. Raises ``ConfigError`` listing every problem.

    Opens no socket and resolves no name.
    """
    path = Path(path)
    file_name = path.name
    try:
        text = path.read_text(encoding="utf-8")
    except FileNotFoundError:
        raise ConfigError(f"{file_name}: (file): not found ({path})") from None
    except UnicodeDecodeError as exc:
        raise ConfigError(f"{file_name}: (file): not valid UTF-8 ({exc.reason})") from None
    except OSError as exc:
        raise ConfigError(f"{file_name}: (file): cannot be read ({exc.strerror or exc})") from None
    data, problems = _parse_yaml(text, file_name)
    if data is None and problems:
        raise ConfigError(problems)
    config, more = _validate(data, file_name)
    problems.extend(more)
    if problems or config is None:
        raise ConfigError(problems)
    return config


def config_to_json(config: Config) -> dict[str, Any]:
    """The configuration as plain JSON values, with the field names of ``core.md`` 2.1."""
    return config.model_dump(mode="json")


def with_addresses(config: Config, addresses: Mapping[str, AddressConfig]) -> Config:
    """Return a copy in which the named robots have new addresses (for ``--sim``)."""
    known = {robot.id for robot in config.robots}
    for robot_id in addresses:
        if robot_id not in known:
            raise UnknownRobot(robot_id)
    data = config_to_json(config)
    for robot in data["robots"]:
        if robot["id"] in addresses:
            robot["address"] = addresses[robot["id"]].model_dump(mode="json")
    result, problems = _validate(data, "config")
    if result is None:
        raise ConfigError(problems)
    return result


def resolve_data_dir(config: Config, repository_root: Path) -> Path:
    """The data directory; a relative ``server.data_dir`` is under the repository root."""
    data_dir = Path(config.server.data_dir)
    if data_dir.is_absolute():
        return data_dir
    return Path(repository_root) / data_dir
