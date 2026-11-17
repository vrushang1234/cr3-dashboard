"""Tests for ``backend/sim/kinematics.py``, the kinematics of the fake robot (T1.2a).

The expected forward kinematics is computed in this file, from numbers transcribed by
hand from ``third_party/dobot/ros-6axis/cr3_robot.urdf`` and a few lines of matrix code
that share nothing with the module under test. Property tests use Hypothesis with
``derandomize=True``, so every run tests the same examples.

Units follow the module's interface: degrees and millimetres, unless a name says
otherwise (``_rad``, ``_m``).
"""

import ast
import builtins
import dataclasses
import inspect
import math
import os
import socket
import statistics
import sys
import time
from collections.abc import Callable, Iterable, Sequence
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import numpy as np
import pytest
from hypothesis import HealthCheck, assume, given, settings
from hypothesis import strategies as st

from backend.sim import kinematics
from backend.sim.kinematics import (
    ArmModel,
    EulerConvention,
    KinematicsError,
    ModelError,
    NoSolution,
    Pose,
    euler_to_matrix,
    matrix_to_euler,
    matrix_to_quaternion,
    quaternion_to_matrix,
)

REPO_ROOT = Path(__file__).resolve().parents[3]
URDF_PATH = REPO_ROOT / "third_party" / "dobot" / "ros-6axis" / "cr3_robot.urdf"

XYZ = EulerConvention.XYZ_FIXED
ZYX = EulerConvention.ZYX_FIXED


@dataclasses.dataclass(frozen=True)
class JointSpec:
    """One URDF joint: lengths in metres, angles in radians, as in the file."""

    name: str
    kind: str
    parent: str
    child: str
    xyz: tuple[float, float, float] = (0.0, 0.0, 0.0)
    rpy: tuple[float, float, float] = (0.0, 0.0, 0.0)
    axis: tuple[float, float, float] = (0.0, 0.0, 1.0)
    limit: tuple[float, float] | None = (-3.0, 3.0)


# Transcribed by hand from cr3_robot.urdf, in chain order.
CR3_JOINTS = (
    JointSpec("dummy_joint", "fixed", "dummy_link", "base_link", limit=None),
    JointSpec(
        "joint1",
        "revolute",
        "base_link",
        "Link1",
        xyz=(0.0, 0.0, 0.1283),
        limit=(-6.28, 6.28),
    ),
    JointSpec(
        "joint2",
        "revolute",
        "Link1",
        "Link2",
        rpy=(1.5708, 1.5708, 0.0),
        limit=(-6.28, 6.28),
    ),
    JointSpec(
        "joint3",
        "revolute",
        "Link2",
        "Link3",
        xyz=(-0.274, 0.0, 0.0),
        limit=(-2.705, 2.705),
    ),
    JointSpec(
        "joint4",
        "revolute",
        "Link3",
        "Link4",
        xyz=(-0.23, 0.0, 0.1283),
        rpy=(0.0, 0.0, -1.5708),
        limit=(-6.28, 6.28),
    ),
    JointSpec(
        "joint5",
        "revolute",
        "Link4",
        "Link5",
        xyz=(0.0, -0.116, 0.0),
        rpy=(1.5708, 0.0, 0.0),
        limit=(-6.28, 6.28),
    ),
    JointSpec(
        "joint6",
        "revolute",
        "Link5",
        "Link6",
        xyz=(0.0, 0.105, 0.0),
        rpy=(-1.5708, 0.0, 0.0),
        limit=(-6.28, 6.28),
    ),
)
CR3_LIMITS_RAD = tuple(spec.limit for spec in CR3_JOINTS if spec.kind == "revolute")
CR3_LIMITS_DEG = tuple(
    (math.degrees(lower), math.degrees(upper)) for lower, upper in CR3_LIMITS_RAD
)

PROPERTY = settings(
    derandomize=True,
    deadline=None,
    database=None,
    suppress_health_check=[HealthCheck.too_slow, HealthCheck.filter_too_much],
)

ANGLES_DEG = st.floats(-180.0, 180.0)
JOINTS_DEG = st.tuples(*(st.floats(lower, upper) for lower, upper in CR3_LIMITS_DEG))
SEED_NOISE_DEG = st.tuples(*([st.floats(-2.0, 2.0)] * 6))
# For the acceptance round trip of inverse kinematics: joints at least five degrees
# inside every limit, and a smallest singular value of the Jacobian (metres and
# radians) above which no second solution lies within reach of a two-degree seed.
INNER_JOINTS_DEG = st.tuples(
    *(st.floats(lower + 5.0, upper - 5.0) for lower, upper in CR3_LIMITS_DEG)
)
WELL_CONDITIONED = 0.02
AXES = st.tuples(*([st.floats(-1.0, 1.0)] * 3)).filter(lambda axis: math.hypot(*axis) > 1e-3)
CONVENTIONS = st.sampled_from(EulerConvention)


def poses(reach_mm: float) -> st.SearchStrategy[Pose]:
    """Poses with each coordinate within ``reach_mm`` and any orientation."""
    lengths = st.floats(-reach_mm, reach_mm)
    return st.builds(Pose, lengths, lengths, lengths, ANGLES_DEG, ANGLES_DEG, ANGLES_DEG)


# --------------------------------------------------------------------------------------
# Independent reference calculations. None of them calls the module under test.
# --------------------------------------------------------------------------------------


def _rx(angle_rad: float) -> np.ndarray:
    c, s = math.cos(angle_rad), math.sin(angle_rad)
    return np.array([[1.0, 0.0, 0.0], [0.0, c, -s], [0.0, s, c]])


def _ry(angle_rad: float) -> np.ndarray:
    c, s = math.cos(angle_rad), math.sin(angle_rad)
    return np.array([[c, 0.0, s], [0.0, 1.0, 0.0], [-s, 0.0, c]])


def _rz(angle_rad: float) -> np.ndarray:
    c, s = math.cos(angle_rad), math.sin(angle_rad)
    return np.array([[c, -s, 0.0], [s, c, 0.0], [0.0, 0.0, 1.0]])


def _about_axis(axis: Sequence[float], angle_rad: float) -> np.ndarray:
    """Rotation about ``axis``: each basis vector turned by Rodrigues' vector formula."""
    k = np.asarray(axis, dtype=float)
    k = k / np.linalg.norm(k)
    c, s = math.cos(angle_rad), math.sin(angle_rad)
    turned = [v * c + np.cross(k, v) * s + k * (k @ v) * (1.0 - c) for v in np.eye(3)]
    return np.column_stack(turned)


def _homogeneous(rotation: np.ndarray, translation: Sequence[float]) -> np.ndarray:
    frame = np.eye(4)
    frame[:3, :3] = rotation
    frame[:3, 3] = translation
    return frame


def _euler_rotation(
    rx_deg: float,
    ry_deg: float,
    rz_deg: float,
    convention: EulerConvention,
) -> np.ndarray:
    """The rotation of three orientation angles, straight from the definitions."""
    about_x = _rx(math.radians(rx_deg))
    about_y = _ry(math.radians(ry_deg))
    about_z = _rz(math.radians(rz_deg))
    if convention is XYZ:
        return about_z @ about_y @ about_x
    return about_x @ about_y @ about_z


def _pose_frame_mm(pose: Pose, convention: EulerConvention) -> np.ndarray:
    rotation = _euler_rotation(pose.rx_deg, pose.ry_deg, pose.rz_deg, convention)
    return _homogeneous(rotation, (pose.x_mm, pose.y_mm, pose.z_mm))


def _chain_frame_mm(specs: Iterable[JointSpec], joints_deg: Sequence[float]) -> np.ndarray:
    """The last link's frame in the first link's frame, composed joint by joint."""
    angles_deg = iter(joints_deg)
    frame = np.eye(4)
    for spec in specs:
        roll_rad, pitch_rad, yaw_rad = spec.rpy
        origin = _rz(yaw_rad) @ _ry(pitch_rad) @ _rx(roll_rad)
        frame = frame @ _homogeneous(origin, spec.xyz)
        if spec.kind == "revolute":
            turn = _about_axis(spec.axis, math.radians(next(angles_deg)))
            frame = frame @ _homogeneous(turn, (0.0, 0.0, 0.0))
    frame[:3, 3] *= 1000.0
    return frame


def _flange_mm(joints_deg: Sequence[float]) -> np.ndarray:
    """The CR3 flange frame in the base frame, in millimetres."""
    return _chain_frame_mm(CR3_JOINTS, joints_deg)


def _angle_between_deg(first: np.ndarray, second: np.ndarray) -> float:
    """The angle of the rotation that turns one 3x3 rotation into the other."""
    turn = first.T @ second
    sine = 0.5 * math.sqrt(
        (turn[2, 1] - turn[1, 2]) ** 2
        + (turn[0, 2] - turn[2, 0]) ** 2
        + (turn[1, 0] - turn[0, 1]) ** 2
    )
    cosine = 0.5 * (np.trace(turn) - 1.0)
    return math.degrees(math.atan2(sine, cosine))


def _gap(actual_mm: np.ndarray, expected_mm: np.ndarray) -> tuple[float, float]:
    """Distance in mm and angle in degrees between two 4x4 frames."""
    distance_mm = float(np.linalg.norm(actual_mm[:3, 3] - expected_mm[:3, 3]))
    return distance_mm, _angle_between_deg(actual_mm[:3, :3], expected_mm[:3, :3])


def _assert_frames_agree(
    actual_mm: np.ndarray,
    expected_mm: np.ndarray,
    tolerance_mm: float = 1e-9,
    tolerance_deg: float = 1e-9,
) -> None:
    distance_mm, angle_deg = _gap(actual_mm, expected_mm)
    assert distance_mm <= tolerance_mm
    assert angle_deg <= tolerance_deg


def _rotate_by_quaternion(quaternion: Sequence[float], vector: np.ndarray) -> np.ndarray:
    """Rotate a vector by a unit quaternion (w, x, y, z)."""
    w, x, y, z = quaternion
    u = np.array([x, y, z])
    return vector + 2.0 * np.cross(u, np.cross(u, vector) + w * vector)


def _smallest_singular_value(joints_deg: Sequence[float]) -> float:
    """How well the CR3 flange pose determines the joints, in metres and radians.

    It is the smallest singular value of the geometric Jacobian, built here from the
    reference chain: column ``i`` is ``axis_i x (flange - origin_i)`` over ``axis_i``.
    Zero means a singular configuration.
    """
    angles_deg = iter(joints_deg)
    frame = np.eye(4)
    axes, origins_m = [], []
    for spec in CR3_JOINTS:
        roll_rad, pitch_rad, yaw_rad = spec.rpy
        origin = _rz(yaw_rad) @ _ry(pitch_rad) @ _rx(roll_rad)
        frame = frame @ _homogeneous(origin, spec.xyz)
        if spec.kind == "revolute":
            axes.append(frame[:3, :3] @ np.array(spec.axis))
            origins_m.append(frame[:3, 3])
            turn = _about_axis(spec.axis, math.radians(next(angles_deg)))
            frame = frame @ _homogeneous(turn, (0.0, 0.0, 0.0))
    columns = [
        np.concatenate((np.cross(axis, frame[:3, 3] - origin_m), axis))
        for axis, origin_m in zip(axes, origins_m, strict=True)
    ]
    return float(np.linalg.svd(np.column_stack(columns), compute_uv=False)[-1])


def _assert_inside_limits(
    joints_deg: Sequence[float],
    limits_deg: Sequence[tuple[float, float]] = CR3_LIMITS_DEG,
) -> None:
    assert len(joints_deg) == 6
    for joint_deg, (lower_deg, upper_deg) in zip(joints_deg, limits_deg, strict=True):
        assert lower_deg <= joint_deg <= upper_deg


# --------------------------------------------------------------------------------------
# URDF files written by the tests.
# --------------------------------------------------------------------------------------


def _joint_xml(spec: JointSpec) -> str:
    xyz, rpy, axis = (" ".join(map(str, triple)) for triple in (spec.xyz, spec.rpy, spec.axis))
    lines = [
        f'<joint name="{spec.name}" type="{spec.kind}">',
        f'<origin xyz="{xyz}" rpy="{rpy}" />',
        f'<parent link="{spec.parent}" />',
        f'<child link="{spec.child}" />',
        f'<axis xyz="{axis}" />',
    ]
    if spec.limit is not None:
        lower, upper = spec.limit
        lines.append(f'<limit lower="{lower}" upper="{upper}" effort="0" velocity="0" />')
    return "\n".join([*lines, "</joint>"])


def _write_urdf(path: Path, joints: Iterable[str]) -> Path:
    """Write a URDF whose ``<joint>`` elements are the given XML strings."""
    body = "\n".join(joints)
    text = f'<?xml version="1.0"?>\n<robot name="test">\n{body}\n</robot>\n'
    path.write_text(text, encoding="utf-8")
    return path


def _serial_chain(count: int) -> list[JointSpec]:
    """``count`` revolute joints in a row: link0 -> link1 -> ... -> link<count>."""
    return [
        JointSpec(f"j{index}", "revolute", f"link{index - 1}", f"link{index}")
        for index in range(1, count + 1)
    ]


@pytest.fixture(scope="module")
def model() -> ArmModel:
    return ArmModel.from_urdf(URDF_PATH)


@pytest.fixture(scope="module")
def models() -> dict[EulerConvention, ArmModel]:
    return {
        convention: ArmModel.from_urdf(URDF_PATH, convention=convention)
        for convention in EulerConvention
    }


# --------------------------------------------------------------------------------------
# The interface
# --------------------------------------------------------------------------------------

POSITIONAL = inspect.Parameter.POSITIONAL_OR_KEYWORD
KEYWORD = inspect.Parameter.KEYWORD_ONLY
REQUIRED = inspect.Parameter.empty
FRAMES = [("tool", KEYWORD, None), ("user", KEYWORD, None)]
FK_PARAMETERS = [
    ("self", POSITIONAL, REQUIRED),
    ("joints_deg", POSITIONAL, REQUIRED),
    *FRAMES,
]
INTERFACE = {
    "euler_to_matrix": [
        ("rx_deg", POSITIONAL, REQUIRED),
        ("ry_deg", POSITIONAL, REQUIRED),
        ("rz_deg", POSITIONAL, REQUIRED),
        ("convention", POSITIONAL, XYZ),
    ],
    "matrix_to_euler": [
        ("rotation", POSITIONAL, REQUIRED),
        ("convention", POSITIONAL, XYZ),
    ],
    "matrix_to_quaternion": [("rotation", POSITIONAL, REQUIRED)],
    "quaternion_to_matrix": [("quaternion_wxyz", POSITIONAL, REQUIRED)],
    "Pose.as_tuple": [("self", POSITIONAL, REQUIRED)],
    "ArmModel.from_urdf": [
        ("path", POSITIONAL, REQUIRED),
        ("convention", KEYWORD, XYZ),
    ],
    "ArmModel.fk": FK_PARAMETERS,
    "ArmModel.fk_matrix": FK_PARAMETERS,
    "ArmModel.fk_quaternion": FK_PARAMETERS,
    "ArmModel.ik": [
        ("self", POSITIONAL, REQUIRED),
        ("pose", POSITIONAL, REQUIRED),
        ("seed_deg", POSITIONAL, REQUIRED),
        *FRAMES,
        ("position_tolerance_mm", KEYWORD, 1e-6),
        ("orientation_tolerance_deg", KEYWORD, 1e-6),
        ("max_iterations", KEYWORD, 200),
    ],
}
PROPERTIES = ("joint_names", "joint_limits_deg", "convention")


def _resolve(dotted_name: str) -> Callable[..., object]:
    target = kinematics
    for part in dotted_name.split("."):
        target = getattr(target, part)
    return target


def test_the_module_under_test_belongs_to_this_checkout() -> None:
    expected = REPO_ROOT / "backend" / "sim" / "kinematics.py"
    assert Path(kinematics.__file__).resolve() == expected


def test_the_public_names_are_exactly_the_interface() -> None:
    expected = {
        "ArmModel",
        "EulerConvention",
        "KinematicsError",
        "ModelError",
        "NoSolution",
        "Pose",
        "euler_to_matrix",
        "matrix_to_euler",
        "matrix_to_quaternion",
        "quaternion_to_matrix",
    }
    defined_here = {
        name
        for name, value in vars(kinematics).items()
        if not name.startswith("_") and getattr(value, "__module__", None) == kinematics.__name__
    }
    assert set(kinematics.__all__) == expected
    assert defined_here == expected


def test_the_arm_model_has_exactly_the_listed_members() -> None:
    public = {name for name in vars(ArmModel) if not name.startswith("_")}
    methods = {"from_urdf", "fk", "fk_matrix", "fk_quaternion", "ik"}
    assert public == methods | set(PROPERTIES)
    for name in PROPERTIES:
        assert isinstance(vars(ArmModel)[name], property)


@pytest.mark.parametrize("name", sorted(INTERFACE))
def test_signatures_match_the_interface(name: str) -> None:
    parameters = inspect.signature(_resolve(name)).parameters.values()
    actual = [(p.name, p.kind, p.default) for p in parameters]
    assert actual == INTERFACE[name]


def test_pose_is_a_frozen_dataclass_in_millimetres_and_degrees() -> None:
    names = [field.name for field in dataclasses.fields(Pose)]
    assert names == ["x_mm", "y_mm", "z_mm", "rx_deg", "ry_deg", "rz_deg"]
    pose = Pose(1.0, 2.0, 3.0, 4.0, 5.0, 6.0)
    assert pose.as_tuple() == (1.0, 2.0, 3.0, 4.0, 5.0, 6.0)
    assert pose == Pose(x_mm=1.0, y_mm=2.0, z_mm=3.0, rx_deg=4.0, ry_deg=5.0, rz_deg=6.0)
    with pytest.raises(dataclasses.FrozenInstanceError):
        pose.x_mm = 0.0  # type: ignore[misc]


def test_conventions_and_errors_are_as_listed() -> None:
    assert {member.name: member.value for member in EulerConvention} == {
        "XYZ_FIXED": "xyz_fixed",
        "ZYX_FIXED": "zyx_fixed",
    }
    assert issubclass(KinematicsError, Exception)
    assert issubclass(ModelError, KinematicsError)
    assert issubclass(NoSolution, KinematicsError)
    assert not issubclass(ModelError, NoSolution)
    assert not issubclass(NoSolution, ModelError)


def _public_callables() -> dict[str, Callable[..., object]]:
    callables = {name: _resolve(name) for name in INTERFACE}
    for name in PROPERTIES:
        callables[f"ArmModel.{name}"] = vars(ArmModel)[name].fget
    return callables


@pytest.mark.parametrize("name", sorted(_public_callables()))
def test_public_callables_are_annotated_and_documented(name: str) -> None:
    target = _public_callables()[name]
    signature = inspect.signature(target)
    assert signature.return_annotation is not inspect.Signature.empty
    for parameter in signature.parameters.values():
        if parameter.name != "self":
            assert parameter.annotation is not inspect.Parameter.empty
    assert inspect.getdoc(target)


@pytest.mark.parametrize(
    ("name", "words"),
    [
        ("euler_to_matrix", ("degrees", "frame")),
        ("matrix_to_euler", ("degrees", "frame")),
        ("matrix_to_quaternion", ("(w, x, y, z)", "frame")),
        ("quaternion_to_matrix", ("(w, x, y, z)", "frame")),
        ("Pose", ("millimetres", "degrees", "frame")),
        ("ArmModel", ("degrees", "millimetres", "base frame", "flange frame")),
        ("ArmModel.fk", ("degrees", "millimetres", "tool frame", "user frame")),
        ("ArmModel.fk_matrix", ("degrees", "millimetres", "tool frame", "user frame")),
        ("ArmModel.fk_quaternion", ("degrees", "tool frame", "user frame")),
        ("ArmModel.ik", ("degrees", "millimetres", "tool frame", "user frame")),
    ],
)
def test_docstrings_state_units_and_frames(name: str, words: tuple[str, ...]) -> None:
    text = " ".join(inspect.getdoc(_resolve(name)).split())
    for word in words:
        assert word in text


def test_the_module_docstring_documents_the_solver_and_its_limits() -> None:
    text = " ".join(inspect.getdoc(kinematics).split())
    for phrase in ("Inverse kinematics", "Limits of the solver", "Joint limits"):
        assert phrase in text


def test_the_module_imports_only_numpy_and_the_standard_library() -> None:
    tree = ast.parse(Path(kinematics.__file__).read_text(encoding="utf-8"))
    imported = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            imported.update(alias.name.split(".")[0] for alias in node.names)
        elif isinstance(node, ast.ImportFrom):
            assert node.level == 0
            imported.add(node.module.split(".")[0])
    assert "numpy" in imported
    assert imported - {"numpy"} <= sys.stdlib_module_names
    does_io = {"io", "os", "shutil", "socket", "subprocess", "tempfile", "urllib"}
    assert not imported & does_io


def test_nothing_is_opened_after_the_model_is_built(
    model: ArmModel,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def refuse(*_args: object, **_kwargs: object) -> None:
        raise AssertionError("the kinematics module tried to do input or output")

    monkeypatch.setattr(builtins, "open", refuse)
    monkeypatch.setattr(os, "open", refuse)
    monkeypatch.setattr(Path, "open", refuse)
    monkeypatch.setattr(socket, "socket", refuse)

    joints = (10.0, -20.0, 70.0, 15.0, -80.0, 5.0)
    tool = Pose(0.0, 0.0, 120.0, 0.0, 0.0, 30.0)
    user = Pose(100.0, 50.0, 0.0, 0.0, 0.0, 90.0)
    pose = model.fk(joints, tool=tool, user=user)
    model.fk_matrix(joints, tool=tool, user=user)
    model.fk_quaternion(joints, tool=tool, user=user)
    model.ik(pose, [q + 1.0 for q in joints], tool=tool, user=user)
    with pytest.raises(NoSolution):
        model.ik(Pose(2000.0, 0.0, 0.0, 0.0, 0.0, 0.0), joints)
    matrix_to_quaternion(euler_to_matrix(10.0, 20.0, 30.0))
    matrix_to_euler(quaternion_to_matrix((1.0, 0.0, 0.0, 0.0)))


# --------------------------------------------------------------------------------------
# Reading the URDF
# --------------------------------------------------------------------------------------


def test_from_urdf_finds_the_six_joints_in_chain_order(model: ArmModel) -> None:
    expected = ("joint1", "joint2", "joint3", "joint4", "joint5", "joint6")
    assert model.joint_names == expected
    assert isinstance(model.joint_names, tuple)


def test_from_urdf_reads_the_limits_in_degrees(model: ArmModel) -> None:
    assert model.joint_limits_deg == CR3_LIMITS_DEG
    for lower_deg, upper_deg in model.joint_limits_deg:
        assert lower_deg < 0.0 < upper_deg
    assert model.joint_limits_deg[2] == pytest.approx((-154.985, 154.985), abs=1e-3)
    assert model.joint_limits_deg[0] == pytest.approx((-359.817, 359.817), abs=1e-3)


def test_from_urdf_keeps_the_convention(
    models: dict[EulerConvention, ArmModel],
) -> None:
    assert ArmModel.from_urdf(URDF_PATH).convention is XYZ
    for convention, arm in models.items():
        assert arm.convention is convention


def test_from_urdf_accepts_a_path_given_as_text(model: ArmModel) -> None:
    joints = (5.0, 10.0, 15.0, 20.0, 25.0, 30.0)
    other = ArmModel.from_urdf(str(URDF_PATH))
    assert other.fk(joints) == model.fk(joints)


def test_from_urdf_follows_the_chain_not_the_file_order(tmp_path: Path) -> None:
    """Fixed joints, tilted axes, unnormalised axes and a shuffled file."""
    chain = [
        JointSpec("mount", "fixed", "world", "base", (0.1, 0.2, 0.3), (0.3, -0.2, 0.9)),
        JointSpec("a", "revolute", "base", "l1", (0.0, 0.0, 0.2), axis=(0.0, 0.0, 2.0)),
        JointSpec("b", "revolute", "l1", "l2", (0.1, 0.0, 0.0), (0.4, 0.5, 0.6), (0, 1, 0)),
        JointSpec("spacer", "fixed", "l2", "l2b", (0.0, 0.3, 0.0), (1.0, 0.0, -0.5)),
        JointSpec("c", "revolute", "l2b", "l3", (0.2, 0.0, 0.1), axis=(1.0, 1.0, 0.0)),
        JointSpec("d", "revolute", "l3", "l4", (0.0, 0.1, 0.0), (0.0, 1.2, 0.0), (1, 0, 0)),
        JointSpec("e", "revolute", "l4", "l5", (0.05, 0.0, 0.1), axis=(-1.0, 2.0, 0.5)),
        JointSpec("f", "revolute", "l5", "l6", (0.0, 0.0, 0.1), (0.7, 0.0, 0.0)),
        JointSpec("flange", "fixed", "l6", "tip", (0.0, 0.02, 0.05), (0.0, 0.0, 1.57)),
    ]
    shuffled = [chain[index] for index in (4, 8, 0, 6, 2, 7, 1, 5, 3)]
    path = _write_urdf(tmp_path / "arm.urdf", map(_joint_xml, shuffled))
    arm = ArmModel.from_urdf(path)
    assert arm.joint_names == ("a", "b", "c", "d", "e", "f")
    assert arm.joint_limits_deg == ((math.degrees(-3.0), math.degrees(3.0)),) * 6
    for joints in ((0.0,) * 6, (10.0, -20.0, 30.0, -40.0, 50.0, -60.0)):
        _assert_frames_agree(arm.fk_matrix(joints), _chain_frame_mm(chain, joints))


def test_from_urdf_uses_the_urdf_defaults_for_origin_and_axis(tmp_path: Path) -> None:
    """A missing ``<origin>`` is the identity and a missing ``<axis>`` is X."""
    chain = [
        JointSpec(f"j{index}", "revolute", f"l{index - 1}", f"l{index}", axis=(1, 0, 0))
        for index in range(1, 7)
    ]
    joints_xml = [
        f'<joint name="{spec.name}" type="revolute"><parent link="{spec.parent}" />'
        f'<child link="{spec.child}" /><limit lower="-1" upper="1" /></joint>'
        for spec in chain
    ]
    arm = ArmModel.from_urdf(_write_urdf(tmp_path / "arm.urdf", joints_xml))
    joints = (10.0, 20.0, 30.0, 40.0, 50.0, 60.0)
    _assert_frames_agree(arm.fk_matrix(joints), _chain_frame_mm(chain, joints))
    assert arm.fk(joints).rx_deg == pytest.approx(-150.0, abs=1e-9)


def _broken(base: Sequence[JointSpec], index: int, **changes: object) -> list[str]:
    specs = list(base)
    specs[index] = dataclasses.replace(specs[index], **changes)
    return [_joint_xml(spec) for spec in specs]


SIX = _serial_chain(6)
BROKEN_URDFS = {
    "five joints": ([_joint_xml(spec) for spec in _serial_chain(5)], "5 revolute"),
    "seven joints": ([_joint_xml(spec) for spec in _serial_chain(7)], "7 revolute"),
    "no joints": ([], "expected one root link, found 0"),
    "a prismatic joint": (_broken(SIX, 2, kind="prismatic"), "unsupported type"),
    "a continuous joint": (_broken(SIX, 5, kind="continuous"), "unsupported type"),
    "a fixed joint in place of a revolute one": (
        _broken(SIX, 3, kind="fixed"),
        "5 rev",
    ),
    "a branch": (
        [*map(_joint_xml, SIX), _joint_xml(JointSpec("x", "fixed", "link2", "side"))],
        "branches at link 'link2'",
    ),
    "a second chain": (
        [*map(_joint_xml, SIX), _joint_xml(JointSpec("x", "fixed", "p", "q"))],
        "expected one root link, found 2",
    ),
    "a loop": (_broken(SIX, 0, parent="link6"), "expected one root link, found 0"),
    "a loop beside the chain": (
        [
            *map(_joint_xml, SIX),
            _joint_xml(JointSpec("x", "fixed", "p", "q")),
            _joint_xml(JointSpec("y", "fixed", "q", "p")),
        ],
        "not every joint is part of one serial chain",
    ),
    "a link with two parents": (_broken(SIX, 5, child="link3"), "child of two joints"),
    "a joint without a limit": (
        _broken(SIX, 1, limit=None),
        "<limit lower=...> is mis",
    ),
    "an empty range": (_broken(SIX, 1, limit=(1.0, 1.0)), "empty range of motion"),
    "a reversed range": (_broken(SIX, 1, limit=(1.0, -1.0)), "empty range of motion"),
    "a zero axis": (_broken(SIX, 4, axis=(0.0, 0.0, 0.0)), "zero axis"),
    "an infinite limit": (_broken(SIX, 0, limit=(-math.inf, 1.0)), "finite number"),
    "a two-number axis": (
        [
            *map(_joint_xml, SIX[:5]),
            _joint_xml(SIX[5]).replace('"0.0 0.0 1.0"', '"0 1"'),
        ],
        "needs 3 finite number",
    ),
    "a non-numeric origin": (
        [
            *map(_joint_xml, SIX[:5]),
            _joint_xml(SIX[5]).replace("rpy=", 'rpy="a b c" x='),
        ],
        "is not numeric",
    ),
    "a joint without a child": (
        [*map(_joint_xml, SIX[:5]), '<joint name="j6" type="revolute" />'],
        "no parent or child link",
    ),
}


@pytest.mark.parametrize("case", sorted(BROKEN_URDFS))
def test_from_urdf_refuses_a_file_that_is_not_a_six_joint_chain(
    case: str,
    tmp_path: Path,
) -> None:
    joints_xml, message = BROKEN_URDFS[case]
    path = _write_urdf(tmp_path / "arm.urdf", joints_xml)
    with pytest.raises(ModelError, match=message) as raised:
        ArmModel.from_urdf(path)
    assert str(path) in str(raised.value)


def test_from_urdf_refuses_text_that_is_not_xml(tmp_path: Path) -> None:
    path = tmp_path / "arm.urdf"
    path.write_text("<robot><joint></robot>", encoding="utf-8")
    with pytest.raises(ModelError, match="not well-formed XML"):
        ArmModel.from_urdf(path)


def test_from_urdf_refuses_xml_that_is_not_a_urdf(tmp_path: Path) -> None:
    path = tmp_path / "arm.urdf"
    path.write_text("<sdf><joint /></sdf>", encoding="utf-8")
    with pytest.raises(ModelError, match="root element is <sdf>"):
        ArmModel.from_urdf(path)


def test_from_urdf_reports_a_missing_file_as_an_os_error(tmp_path: Path) -> None:
    with pytest.raises(FileNotFoundError):
        ArmModel.from_urdf(tmp_path / "missing.urdf")


def test_the_convention_must_be_an_euler_convention() -> None:
    with pytest.raises(TypeError, match="EulerConvention"):
        ArmModel.from_urdf(URDF_PATH, convention="xyz_fixed")  # type: ignore[arg-type]


# --------------------------------------------------------------------------------------
# Forward kinematics
# --------------------------------------------------------------------------------------


@settings(PROPERTY, max_examples=1000)
@given(joints=JOINTS_DEG)
def test_fk_agrees_with_the_independent_calculation(
    model: ArmModel,
    joints: tuple[float, ...],
) -> None:
    expected = _flange_mm(joints)
    _assert_frames_agree(model.fk_matrix(joints), expected)

    pose = model.fk(joints)
    _assert_frames_agree(_pose_frame_mm(pose, XYZ), expected)
    assert -180.0 < pose.rx_deg <= 180.0
    assert -90.0 <= pose.ry_deg <= 90.0
    assert -180.0 < pose.rz_deg <= 180.0

    quaternion = model.fk_quaternion(joints)
    assert quaternion[0] >= 0.0
    assert math.sqrt(sum(part * part for part in quaternion)) == pytest.approx(1.0)
    for basis_vector in np.eye(3):
        turned = _rotate_by_quaternion(quaternion, basis_vector)
        assert np.abs(turned - expected[:3, :3] @ basis_vector).max() <= 1e-12


@settings(PROPERTY, max_examples=200)
@given(joints=JOINTS_DEG)
def test_fk_in_the_other_convention_is_the_same_frame(
    models: dict[EulerConvention, ArmModel],
    joints: tuple[float, ...],
) -> None:
    expected = _flange_mm(joints)
    _assert_frames_agree(models[ZYX].fk_matrix(joints), expected)
    _assert_frames_agree(_pose_frame_mm(models[ZYX].fk(joints), ZYX), expected)
    assert models[ZYX].fk_quaternion(joints) == models[XYZ].fk_quaternion(joints)


def test_fk_matrix_is_a_homogeneous_transform_in_millimetres(model: ArmModel) -> None:
    matrix = model.fk_matrix((10.0, 20.0, 30.0, 40.0, 50.0, 60.0))
    assert matrix.shape == (4, 4)
    assert matrix.dtype == np.float64
    assert matrix[3].tolist() == [0.0, 0.0, 0.0, 1.0]
    assert np.abs(matrix[:3, :3] @ matrix[:3, :3].T - np.eye(3)).max() <= 1e-12
    assert np.linalg.det(matrix[:3, :3]) == pytest.approx(1.0)
    assert 100.0 < np.linalg.norm(matrix[:3, 3]) < 1000.0


def test_the_zero_pose_is_the_arm_pointing_straight_up(model: ArmModel) -> None:
    """Derived by hand from the link lengths of the CR3.

    With every joint at zero the arm stands upright: the flange is 128.3 + 274 + 230 +
    116 mm above the base and offset 128.3 + 105 mm along the base's negative Y axis,
    which is also the direction the flange's Z axis points in. The URDF rounds its
    right angles to 1.5708 rad, which moves the flange by a few micrometres.
    """
    matrix = model.fk_matrix((0.0,) * 6)
    assert matrix[:3, 3] == pytest.approx((0.0, -233.3, 748.3), abs=0.01)
    assert matrix[:3, 2] == pytest.approx((0.0, -1.0, 0.0), abs=1e-4)
    assert matrix[:3, 0] == pytest.approx((-1.0, 0.0, 0.0), abs=1e-4)
    pose = model.fk((0.0,) * 6)
    assert pose.as_tuple() == pytest.approx((0, -233.3, 748.3, -90, 0, 180), abs=0.01)


def test_fk_roughly_reproduces_the_robot_sample_in_the_brief(model: ArmModel) -> None:
    """A check against the real controller, for gross errors only.

    PLAN.md section 3 quotes a ``GetAngle()`` and a ``GetPose()`` reply of the real
    arm. The URDF model reproduces that pose to about 6.3 mm and 0.36 degrees. The two
    replies are examples and may not have been read at the same instant, so this is
    not an accuracy test: it catches a wrong joint order or sign, a wrong frame or a
    wrong angle convention, each of which moves the pose by far more.
    """
    joints = (106.075073, 2.879166, 68.326088, 16.651398, -96.545937, 78.707039)
    reported = Pose(209.441025, -304.900299, 382.443146, -172.807114, 0.721561, 117.323051)
    distance_mm, angle_deg = _gap(model.fk_matrix(joints), _pose_frame_mm(reported, XYZ))
    assert distance_mm < 10.0
    assert angle_deg < 1.0


@settings(PROPERTY, max_examples=200)
@given(joints=JOINTS_DEG, turn_deg=ANGLES_DEG)
def test_the_first_and_last_joints_turn_about_the_base_and_flange_z_axes(
    model: ArmModel,
    joints: tuple[float, ...],
    turn_deg: float,
) -> None:
    about_z = _homogeneous(_rz(math.radians(turn_deg)), (0.0, 0.0, 0.0))
    start = model.fk_matrix(joints)
    first_turned = model.fk_matrix((joints[0] + turn_deg, *joints[1:]))
    last_turned = model.fk_matrix((*joints[:5], joints[5] + turn_deg))
    _assert_frames_agree(first_turned, about_z @ start, 1e-8, 1e-8)
    _assert_frames_agree(last_turned, start @ about_z, 1e-8, 1e-8)


def test_fk_does_not_check_the_joint_limits(model: ArmModel) -> None:
    joints = (40.0, -30.0, 100.0, 10.0, 80.0, -20.0)
    beyond = tuple(q + 720.0 for q in joints)
    _assert_frames_agree(model.fk_matrix(beyond), model.fk_matrix(joints), 1e-8, 1e-8)
    _assert_frames_agree(model.fk_matrix(beyond), _flange_mm(beyond))


def test_fk_returns_a_new_array_every_time(model: ArmModel) -> None:
    joints = (10.0, 20.0, 30.0, 40.0, 50.0, 60.0)
    first = model.fk_matrix(joints)
    kept = first.copy()
    first[:] = 0.0
    assert np.array_equal(model.fk_matrix(joints), kept)
    assert model.fk(joints) == model.fk(list(joints)) == model.fk(np.array(joints))


@settings(PROPERTY, max_examples=500)
@given(
    joints=JOINTS_DEG,
    tool=poses(300.0),
    user=poses(1000.0),
    convention=CONVENTIONS,
)
def test_tool_and_user_frames(
    models: dict[EulerConvention, ArmModel],
    joints: tuple[float, ...],
    tool: Pose,
    user: Pose,
    convention: EulerConvention,
) -> None:
    arm = models[convention]
    flange = _flange_mm(joints)
    tool_frame = _pose_frame_mm(tool, convention)
    user_frame = _pose_frame_mm(user, convention)
    cases = {
        (True, True): np.linalg.inv(user_frame) @ flange @ tool_frame,
        (True, False): flange @ tool_frame,
        (False, True): np.linalg.inv(user_frame) @ flange,
    }
    for (with_tool, with_user), expected in cases.items():
        frames = {
            "tool": tool if with_tool else None,
            "user": user if with_user else None,
        }
        _assert_frames_agree(arm.fk_matrix(joints, **frames), expected, 1e-8, 1e-9)
        pose = arm.fk(joints, **frames)
        _assert_frames_agree(_pose_frame_mm(pose, convention), expected, 1e-8, 1e-9)
        quaternion = arm.fk_quaternion(joints, **frames)
        for basis_vector in np.eye(3):
            turned = _rotate_by_quaternion(quaternion, basis_vector)
            assert np.abs(turned - expected[:3, :3] @ basis_vector).max() <= 1e-12


def test_identity_tool_and_user_frames_change_nothing(model: ArmModel) -> None:
    joints = (15.0, -35.0, 95.0, 25.0, -70.0, 45.0)
    identity = Pose(0.0, 0.0, 0.0, 0.0, 0.0, 0.0)
    plain = model.fk_matrix(joints)
    _assert_frames_agree(model.fk_matrix(joints, tool=identity, user=identity), plain)


@pytest.mark.parametrize(
    "joints",
    [
        (1.0, 2.0, 3.0, 4.0, 5.0),
        (1.0, 2.0, 3.0, 4.0, 5.0, 6.0, 7.0),
        (1.0, 2.0, 3.0, 4.0, 5.0, math.nan),
        (1.0, 2.0, math.inf, 4.0, 5.0, 6.0),
        (1.0, 2.0, 3.0, 4.0, 5.0, "6"),
        (1.0, 2.0, 3.0, 4.0, 5.0, None),
        ((1.0, 2.0, 3.0, 4.0, 5.0, 6.0),),
        "123456",
        7.0,
        None,
    ],
)
def test_joint_vectors_must_be_six_finite_numbers(model: ArmModel, joints: object) -> None:
    pose = Pose(200.0, -200.0, 400.0, 180.0, 0.0, 0.0)
    with pytest.raises(ValueError, match="joints_deg must be 6 finite numbers"):
        model.fk(joints)  # type: ignore[arg-type]
    with pytest.raises(ValueError, match="joints_deg must be 6 finite numbers"):
        model.fk_matrix(joints)  # type: ignore[arg-type]
    with pytest.raises(ValueError, match="joints_deg must be 6 finite numbers"):
        model.fk_quaternion(joints)  # type: ignore[arg-type]
    with pytest.raises(ValueError, match="seed_deg must be 6 finite numbers"):
        model.ik(pose, joints)  # type: ignore[arg-type]


@pytest.mark.parametrize("bad", [math.nan, math.inf, -math.inf])
@pytest.mark.parametrize("field", ["x_mm", "rz_deg"])
def test_poses_must_be_finite(model: ArmModel, field: str, bad: float) -> None:
    joints = (10.0, 20.0, 30.0, 40.0, 50.0, 60.0)
    good = Pose(100.0, 100.0, 300.0, 180.0, 0.0, 90.0)
    broken = dataclasses.replace(good, **{field: bad})
    with pytest.raises(ValueError, match="tool must be 6 finite numbers"):
        model.fk(joints, tool=broken)
    with pytest.raises(ValueError, match="user must be 6 finite numbers"):
        model.fk_matrix(joints, user=broken)
    with pytest.raises(ValueError, match="pose must be 6 finite numbers"):
        model.ik(broken, joints)
    with pytest.raises(ValueError, match="tool must be 6 finite numbers"):
        model.ik(good, joints, tool=broken)
    with pytest.raises(ValueError, match="user must be 6 finite numbers"):
        model.ik(good, joints, user=broken)


def test_frames_must_be_poses(model: ArmModel) -> None:
    joints = (10.0, 20.0, 30.0, 40.0, 50.0, 60.0)
    as_tuple = (0.0, 0.0, 100.0, 0.0, 0.0, 0.0)
    with pytest.raises(TypeError, match="tool must be a Pose"):
        model.fk(joints, tool=as_tuple)  # type: ignore[arg-type]
    with pytest.raises(TypeError, match="user must be a Pose"):
        model.fk_quaternion(joints, user=as_tuple)  # type: ignore[arg-type]
    with pytest.raises(TypeError, match="pose must be a Pose"):
        model.ik(as_tuple, joints)  # type: ignore[arg-type]


# --------------------------------------------------------------------------------------
# Rotation helpers
# --------------------------------------------------------------------------------------


@pytest.mark.parametrize("convention", list(EulerConvention))
@settings(PROPERTY, max_examples=10_000)
@given(rx_deg=ANGLES_DEG, ry_deg=st.floats(-89.0, 89.0), rz_deg=ANGLES_DEG)
def test_euler_angles_round_trip_away_from_gimbal_lock(
    convention: EulerConvention,
    rx_deg: float,
    ry_deg: float,
    rz_deg: float,
) -> None:
    expected = _euler_rotation(rx_deg, ry_deg, rz_deg, convention)
    assert np.abs(euler_to_matrix(rx_deg, ry_deg, rz_deg, convention) - expected).max() <= 1e-12

    angles = matrix_to_euler(expected, convention)
    assert -180.0 < angles[0] <= 180.0
    assert -90.0 <= angles[1] <= 90.0
    assert -180.0 < angles[2] <= 180.0
    for actual, wanted in zip(angles, (rx_deg, ry_deg, rz_deg), strict=True):
        assert abs(math.remainder(actual - wanted, 360.0)) <= 1e-9
    assert np.abs(euler_to_matrix(*angles, convention) - expected).max() <= 1e-9


@settings(PROPERTY, max_examples=1000)
@given(
    rx_deg=ANGLES_DEG,
    rz_deg=ANGLES_DEG,
    sign=st.sampled_from((-1.0, 1.0)),
    convention=CONVENTIONS,
)
def test_gimbal_lock_gives_finite_angles_that_reproduce_the_matrix(
    rx_deg: float,
    rz_deg: float,
    sign: float,
    convention: EulerConvention,
) -> None:
    rotation = _euler_rotation(rx_deg, sign * 90.0, rz_deg, convention)
    angles = matrix_to_euler(rotation, convention)
    assert all(math.isfinite(angle) for angle in angles)
    assert -180.0 < angles[0] <= 180.0
    assert angles[1] == pytest.approx(sign * 90.0, abs=1e-9)
    assert angles[2] == 0.0
    assert np.abs(euler_to_matrix(*angles, convention) - rotation).max() <= 1e-9


@settings(PROPERTY, max_examples=2000)
@given(
    rx_deg=ANGLES_DEG,
    rz_deg=ANGLES_DEG,
    sign=st.sampled_from((-1.0, 1.0)),
    exponent=st.floats(0.0, 15.0),
    convention=CONVENTIONS,
)
def test_matrix_to_euler_reproduces_the_matrix_next_to_gimbal_lock(
    rx_deg: float,
    rz_deg: float,
    sign: float,
    exponent: float,
    convention: EulerConvention,
) -> None:
    ry_deg = sign * (90.0 - 10.0**-exponent)
    rotation = _euler_rotation(rx_deg, ry_deg, rz_deg, convention)
    angles = matrix_to_euler(rotation, convention)
    assert all(math.isfinite(angle) for angle in angles)
    assert np.abs(euler_to_matrix(*angles, convention) - rotation).max() <= 1e-9


@pytest.mark.parametrize(
    ("convention", "angles", "x_axis", "y_axis"),
    [
        (XYZ, (90.0, 0.0, 0.0), (1, 0, 0), (0, 0, 1)),
        (XYZ, (0.0, 90.0, 0.0), (0, 0, -1), (0, 1, 0)),
        (XYZ, (0.0, 0.0, 90.0), (0, 1, 0), (-1, 0, 0)),
        # About fixed X first, then fixed Z: the Y axis goes to Z and stays there.
        (XYZ, (90.0, 0.0, 90.0), (0, 1, 0), (0, 0, 1)),
        # About fixed Z first, then fixed X: the X axis goes to Y, then to Z.
        (ZYX, (90.0, 0.0, 90.0), (0, 0, 1), (-1, 0, 0)),
        (ZYX, (0.0, 90.0, 0.0), (0, 0, -1), (0, 1, 0)),
        # About fixed Y first, then fixed X: X goes to -Z, then to Y; Y goes to Z.
        (ZYX, (90.0, 90.0, 0.0), (0, 1, 0), (0, 0, 1)),
        # About fixed X first, then fixed Y: the Y axis goes to Z, then to X.
        (XYZ, (90.0, 90.0, 0.0), (0, 0, -1), (1, 0, 0)),
    ],
)
def test_euler_conventions_on_rotations_worked_out_by_hand(
    convention: EulerConvention,
    angles: tuple[float, float, float],
    x_axis: tuple[int, int, int],
    y_axis: tuple[int, int, int],
) -> None:
    rotation = euler_to_matrix(*angles, convention)
    assert rotation.shape == (3, 3)
    assert rotation[:, 0] == pytest.approx(x_axis, abs=1e-12)
    assert rotation[:, 1] == pytest.approx(y_axis, abs=1e-12)
    assert rotation[:, 2] == pytest.approx(np.cross(x_axis, y_axis), abs=1e-12)


def test_the_default_convention_is_xyz_fixed() -> None:
    assert np.array_equal(euler_to_matrix(10.0, 20.0, 30.0), euler_to_matrix(10, 20, 30, XYZ))
    rotation = _euler_rotation(10.0, 20.0, 30.0, XYZ)
    assert matrix_to_euler(rotation) == pytest.approx((10.0, 20.0, 30.0), abs=1e-12)
    assert matrix_to_euler(rotation) != pytest.approx(matrix_to_euler(rotation, ZYX))


@pytest.mark.parametrize(
    ("angles", "expected"),
    [
        ((0.0, 0.0, 0.0), (0.0, 0.0, 0.0)),
        ((180.0, 0.0, 0.0), (180.0, 0.0, 0.0)),
        ((-180.0, 0.0, 0.0), (180.0, 0.0, 0.0)),
        ((0.0, 0.0, -180.0), (0.0, 0.0, 180.0)),
        ((0.0, 120.0, 0.0), (180.0, 60.0, 180.0)),
        ((350.0, 0.0, 370.0), (-10.0, 0.0, 10.0)),
    ],
)
def test_matrix_to_euler_returns_angles_in_the_stated_ranges(
    angles: tuple[float, float, float],
    expected: tuple[float, float, float],
) -> None:
    for convention in EulerConvention:
        rotation = _euler_rotation(*angles, convention)
        assert matrix_to_euler(rotation, convention) == pytest.approx(expected, abs=1e-9)


@settings(PROPERTY, max_examples=10_000)
@given(axis=AXES, angle_deg=ANGLES_DEG)
def test_quaternions_round_trip(axis: tuple[float, ...], angle_deg: float) -> None:
    unit_axis = np.array(axis) / np.linalg.norm(axis)
    half_rad = math.radians(angle_deg) / 2.0
    rotation = _about_axis(unit_axis, 2.0 * half_rad)

    quaternion = matrix_to_quaternion(rotation)
    assert len(quaternion) == 4
    assert quaternion[0] >= 0.0
    assert math.sqrt(sum(part * part for part in quaternion)) == pytest.approx(1.0, abs=1e-12)
    by_definition = np.array([math.cos(half_rad), *(unit_axis * math.sin(half_rad))])
    difference = min(
        np.abs(quaternion - by_definition).max(),
        np.abs(quaternion + by_definition).max(),
    )
    assert difference <= 1e-9

    assert np.abs(quaternion_to_matrix(quaternion) - rotation).max() <= 1e-9
    assert np.abs(quaternion_to_matrix(by_definition) - rotation).max() <= 1e-9
    for basis_vector in np.eye(3):
        turned = _rotate_by_quaternion(quaternion, basis_vector)
        assert np.abs(turned - rotation @ basis_vector).max() <= 1e-9


@pytest.mark.parametrize(
    ("rotation", "expected"),
    [
        (np.eye(3), (1.0, 0.0, 0.0, 0.0)),
        (_rx(math.pi), (0.0, 1.0, 0.0, 0.0)),
        (_ry(math.pi), (0.0, 0.0, 1.0, 0.0)),
        (_rz(math.pi), (0.0, 0.0, 0.0, 1.0)),
        (_rz(math.pi / 2.0), (math.sqrt(0.5), 0.0, 0.0, math.sqrt(0.5))),
        (_rz(-math.pi / 2.0), (math.sqrt(0.5), 0.0, 0.0, -math.sqrt(0.5))),
        (_rx(2.0 * math.pi / 3.0), (0.5, math.sqrt(0.75), 0.0, 0.0)),
        (_ry(-4.0 * math.pi / 3.0), (0.5, 0.0, math.sqrt(0.75), 0.0)),
    ],
)
def test_quaternions_of_rotations_worked_out_by_hand(
    rotation: np.ndarray,
    expected: tuple[float, float, float, float],
) -> None:
    assert matrix_to_quaternion(rotation) == pytest.approx(expected, abs=1e-12)
    assert np.abs(quaternion_to_matrix(expected) - rotation).max() <= 1e-12


def test_quaternion_to_matrix_normalises_and_ignores_the_sign() -> None:
    quaternion = np.array([0.5, -0.5, 0.5, 0.5])
    rotation = quaternion_to_matrix(quaternion)
    assert rotation.shape == (3, 3)
    assert np.abs(quaternion_to_matrix(tuple(3.0 * quaternion)) - rotation).max() <= 1e-15
    assert np.abs(quaternion_to_matrix(list(-quaternion)) - rotation).max() <= 1e-15
    assert matrix_to_quaternion(rotation) == pytest.approx(tuple(quaternion))


@pytest.mark.parametrize(
    "rotation",
    [
        np.eye(4),
        np.eye(3)[:2],
        np.zeros((3, 3)),
        2.0 * np.eye(3),
        np.diag([1.0, 1.0, -1.0]),
        np.array([[1.0, 0.1, 0.0], [0.0, 1.0, 0.0], [0.0, 0.0, 1.0]]),
        np.full((3, 3), math.nan),
        [[1.0, 0.0, 0.0], [0.0, 1.0, 0.0]],
        "not a matrix",
        None,
    ],
)
def test_rotation_helpers_refuse_what_is_not_a_rotation_matrix(
    rotation: object,
) -> None:
    with pytest.raises(ValueError, match="rotation must be"):
        matrix_to_euler(rotation)  # type: ignore[arg-type]
    with pytest.raises(ValueError, match="rotation must be"):
        matrix_to_quaternion(rotation)  # type: ignore[arg-type]


def test_rotation_helpers_accept_nested_lists() -> None:
    rows = _euler_rotation(10.0, 20.0, 30.0, XYZ).tolist()
    assert matrix_to_euler(rows) == pytest.approx((10.0, 20.0, 30.0))
    assert matrix_to_quaternion(rows) == matrix_to_quaternion(np.array(rows))


@pytest.mark.parametrize(
    "quaternion",
    [
        (0.0, 0.0, 0.0, 0.0),
        (1.0, 0.0, 0.0),
        (1.0, 0.0, 0.0, 0.0, 0.0),
        (1.0, 0.0, 0.0, math.nan),
        (math.inf, 0.0, 0.0, 0.0),
        "wxyz",
        None,
    ],
)
def test_quaternion_to_matrix_refuses_bad_quaternions(quaternion: object) -> None:
    with pytest.raises(ValueError, match="quaternion_wxyz must"):
        quaternion_to_matrix(quaternion)  # type: ignore[arg-type]


@pytest.mark.parametrize("bad", [math.nan, math.inf, -math.inf, "1", None])
def test_euler_to_matrix_refuses_angles_that_are_not_finite_numbers(
    bad: object,
) -> None:
    for angles in ((bad, 0.0, 0.0), (0.0, bad, 0.0), (0.0, 0.0, bad)):
        with pytest.raises(ValueError, match="orientation angles must be 3 finite"):
            euler_to_matrix(*angles)  # type: ignore[arg-type]


def test_rotation_helpers_refuse_an_unknown_convention() -> None:
    with pytest.raises(TypeError, match="EulerConvention"):
        euler_to_matrix(1.0, 2.0, 3.0, "xyz_fixed")  # type: ignore[arg-type]
    with pytest.raises(TypeError, match="EulerConvention"):
        matrix_to_euler(np.eye(3), "xyz_fixed")  # type: ignore[arg-type]


# --------------------------------------------------------------------------------------
# Inverse kinematics
# --------------------------------------------------------------------------------------


@settings(PROPERTY, max_examples=2000)
@given(joints=INNER_JOINTS_DEG, noise=SEED_NOISE_DEG)
def test_ik_reaches_the_pose_from_a_seed_within_two_degrees(
    model: ArmModel,
    joints: tuple[float, ...],
    noise: tuple[float, ...],
) -> None:
    """The acceptance round trip: 2,000 poses, seeds within two degrees.

    The joints are drawn at least five degrees inside every limit, and configurations
    whose Jacobian has a smallest singular value below ``WELL_CONDITIONED`` are
    rejected, as the task allows. Such a threshold keeps about three quarters of
    uniformly drawn joint vectors.
    """
    assume(_smallest_singular_value(joints) > WELL_CONDITIONED)
    pose = model.fk(joints)
    seed = [joint + offset for joint, offset in zip(joints, noise, strict=True)]
    solution = model.ik(pose, seed)
    assert isinstance(solution, tuple)
    assert all(type(joint) is float for joint in solution)
    _assert_inside_limits(solution)
    _assert_frames_agree(_flange_mm(solution), _pose_frame_mm(pose, XYZ), 1e-6, 1e-6)
    # Away from singular configurations the nearest solution is the original one.
    assert max(abs(a - b) for a, b in zip(solution, joints, strict=True)) <= 1e-4


@settings(PROPERTY, max_examples=1000)
@given(joints=JOINTS_DEG, noise=SEED_NOISE_DEG)
def test_ik_is_right_or_refuses_anywhere_inside_the_limits(
    model: ArmModel,
    joints: tuple[float, ...],
    noise: tuple[float, ...],
) -> None:
    """On the limits and at singular configurations: a correct answer or NoSolution."""
    pose = model.fk(joints)
    seed = [joint + offset for joint, offset in zip(joints, noise, strict=True)]
    try:
        solution = model.ik(pose, seed)
    except NoSolution:
        return
    _assert_inside_limits(solution)
    _assert_frames_agree(_flange_mm(solution), _pose_frame_mm(pose, XYZ), 1e-6, 1e-6)


@settings(PROPERTY, max_examples=1000)
@given(joints=JOINTS_DEG)
def test_ik_returns_the_true_joints_when_seeded_with_them(
    model: ArmModel,
    joints: tuple[float, ...],
) -> None:
    solution = model.ik(model.fk(joints), joints)
    assert max(abs(a - b) for a, b in zip(solution, joints, strict=True)) <= 1e-6


@settings(PROPERTY, max_examples=500)
@given(
    joints=JOINTS_DEG,
    noise=SEED_NOISE_DEG,
    tool=poses(300.0),
    user=poses(1000.0),
    convention=CONVENTIONS,
)
def test_ik_with_tool_and_user_frames(
    models: dict[EulerConvention, ArmModel],
    joints: tuple[float, ...],
    noise: tuple[float, ...],
    tool: Pose,
    user: Pose,
    convention: EulerConvention,
) -> None:
    arm = models[convention]
    pose = arm.fk(joints, tool=tool, user=user)
    seed = [joint + offset for joint, offset in zip(joints, noise, strict=True)]
    solution = arm.ik(pose, seed, tool=tool, user=user)
    _assert_inside_limits(solution)
    user_frame = _pose_frame_mm(user, convention)
    tool_frame = _pose_frame_mm(tool, convention)
    reached = np.linalg.inv(user_frame) @ _flange_mm(solution) @ tool_frame
    # The independent calculation carries rounding of about 1e-13 of the offsets.
    _assert_frames_agree(reached, _pose_frame_mm(pose, convention), 1.001e-6, 1e-6)


@pytest.mark.parametrize(
    "seed",
    [
        (0.0, 0.0, 0.0, 0.0, 0.0, 0.0),
        (0.0, 0.0, -90.0, 0.0, 90.0, 0.0),
        (120.0, -45.0, 100.0, 200.0, -75.0, 300.0),
    ],
)
def test_ik_raises_no_solution_two_metres_from_the_base(
    model: ArmModel,
    seed: tuple[float, ...],
) -> None:
    with pytest.raises(NoSolution, match="within 200 iterations"):
        model.ik(Pose(2000.0, 0.0, 0.0, 180.0, 0.0, 0.0), seed)
    with pytest.raises(KinematicsError):
        model.ik(Pose(0.0, -1200.0, 1600.0, 0.0, 90.0, 0.0), seed)


@settings(PROPERTY, max_examples=50)
@given(
    direction=AXES,
    distance_mm=st.floats(1000.0, 10_000.0),
    rx_deg=ANGLES_DEG,
    ry_deg=st.floats(-90.0, 90.0),
    rz_deg=ANGLES_DEG,
    seed=JOINTS_DEG,
)
def test_ik_raises_no_solution_beyond_reach(
    model: ArmModel,
    direction: tuple[float, ...],
    distance_mm: float,
    rx_deg: float,
    ry_deg: float,
    rz_deg: float,
    seed: tuple[float, ...],
) -> None:
    """The links of the CR3 add up to 982 mm, so nothing a metre away is reachable."""
    x_mm, y_mm, z_mm = distance_mm * np.array(direction) / np.linalg.norm(direction)
    with pytest.raises(NoSolution):
        model.ik(Pose(x_mm, y_mm, z_mm, rx_deg, ry_deg, rz_deg), seed)


def test_ik_stops_at_max_iterations(model: ArmModel) -> None:
    joints = (30.0, -40.0, 80.0, 20.0, -60.0, 10.0)
    pose = model.fk(joints)
    seed = [joint + 1.5 for joint in joints]
    unlimited = model.ik(pose, seed)

    def solves(max_iterations: int) -> bool:
        try:
            model.ik(pose, seed, max_iterations=max_iterations)
        except NoSolution:
            return False
        return True

    needed = next(budget for budget in range(1, 201) if solves(budget))
    assert 2 <= needed <= 20
    assert not any(solves(budget) for budget in range(1, needed))
    for budget in (needed, needed + 1, 1000):
        assert model.ik(pose, seed, max_iterations=budget) == unlimited
    assert model.ik(pose, joints, max_iterations=1) == pytest.approx(joints, abs=1e-6)


def test_ik_keeps_every_iterate_inside_the_joint_limits(
    model: ArmModel,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """White box: every joint vector the solver evaluates is inside the limits."""
    evaluated = []
    forward = model._joint_frames_m

    def spy(joints_rad: np.ndarray) -> np.ndarray:
        evaluated.append(np.array(joints_rad))
        return forward(joints_rad)

    monkeypatch.setattr(model, "_joint_frames_m", spy)
    lower_deg, upper_deg = (np.array(bounds) for bounds in zip(*CR3_LIMITS_DEG, strict=True))
    on_the_limits = (
        upper_deg[0],
        lower_deg[1],
        upper_deg[2],
        30.0,
        -50.0,
        lower_deg[5],
    )
    beyond = np.add(on_the_limits, (5.0, -5.0, 5.0, 5.0, 5.0, -5.0))
    model.ik(model.fk(on_the_limits), beyond)
    model.ik(model.fk((200.0, -100.0, 60.0, 300.0, 45.0, -250.0)), (0.0,) * 6)
    with pytest.raises(NoSolution):
        model.ik(Pose(2000.0, 0.0, 0.0, 0.0, 0.0, 0.0), (350.0, -350.0, 150.0, 0, 0, 0))

    lower_rad, upper_rad = (np.array(bounds) for bounds in zip(*CR3_LIMITS_RAD, strict=True))
    assert len(evaluated) > 200
    for joints_rad in evaluated:
        assert np.all(joints_rad >= lower_rad)
        assert np.all(joints_rad <= upper_rad)


def test_ik_clamps_a_seed_outside_the_limits(model: ArmModel) -> None:
    lower_deg, upper_deg = zip(*CR3_LIMITS_DEG, strict=True)
    pose = model.fk(upper_deg)
    solution = model.ik(pose, [joint + 30.0 for joint in upper_deg])
    assert solution == pytest.approx(upper_deg, abs=1e-6)
    _assert_inside_limits(solution)
    solution = model.ik(model.fk(lower_deg), [joint - 1000.0 for joint in lower_deg])
    assert solution == pytest.approx(lower_deg, abs=1e-6)
    _assert_inside_limits(solution)


@pytest.fixture(scope="module")
def narrow_model(tmp_path_factory: pytest.TempPathFactory) -> ArmModel:
    """The CR3 with every joint limited to +/-1.2 rad (about 69 degrees)."""
    text = URDF_PATH.read_text(encoding="utf-8")
    for limit in ("6.28", "2.705"):
        text = text.replace(f'lower="-{limit}"', 'lower="-1.2"')
        text = text.replace(f'upper="{limit}"', 'upper="1.2"')
    path = tmp_path_factory.mktemp("narrow") / "cr3_narrow.urdf"
    path.write_text(text, encoding="utf-8")
    return ArmModel.from_urdf(path)


NARROW_LIMITS_DEG = ((math.degrees(-1.2), math.degrees(1.2)),) * 6


@settings(PROPERTY, max_examples=300)
@given(joints=JOINTS_DEG, seed=st.tuples(*([st.floats(-68.0, 68.0)] * 6)))
def test_ik_never_returns_joints_outside_narrow_limits(
    narrow_model: ArmModel,
    joints: tuple[float, ...],
    seed: tuple[float, ...],
) -> None:
    """Poses the full arm reaches, asked of an arm with much narrower limits."""
    pose = Pose(*_pose_of(joints))
    try:
        solution = narrow_model.ik(pose, seed)
    except NoSolution:
        return
    _assert_inside_limits(solution, NARROW_LIMITS_DEG)
    _assert_frames_agree(_flange_mm(solution), _pose_frame_mm(pose, XYZ), 1e-6, 1e-6)


def _pose_of(joints_deg: Sequence[float]) -> tuple[float, ...]:
    """The flange pose of the CR3 as (x, y, z, rx, ry, rz), from the reference alone."""
    frame = _flange_mm(joints_deg)
    ry_rad = math.atan2(-frame[2, 0], math.hypot(frame[0, 0], frame[1, 0]))
    rx_rad = math.atan2(frame[2, 1], frame[2, 2])
    rz_rad = math.atan2(frame[1, 0], frame[0, 0])
    return (*frame[:3, 3], *map(math.degrees, (rx_rad, ry_rad, rz_rad)))


def test_ik_with_narrow_limits_solves_inside_and_refuses_outside(
    narrow_model: ArmModel,
) -> None:
    assert np.allclose(narrow_model.joint_limits_deg, NARROW_LIMITS_DEG)
    inside = (50.0, -60.0, 65.0, -40.0, 55.0, -68.0)
    solution = narrow_model.ik(Pose(*_pose_of(inside)), [joint * 0.9 for joint in inside])
    assert solution == pytest.approx(inside, abs=1e-6)
    # A flange directly above the base at full height needs the upright arm, and with
    # this orientation of the flange the first joint must be near 180 degrees.
    upright_turned = (180.0, 0.0, 0.0, 0.0, 0.0, 0.0)
    with pytest.raises(NoSolution):
        narrow_model.ik(Pose(*_pose_of(upright_turned)), (0.0,) * 6)


@pytest.mark.parametrize(
    ("position_tolerance_mm", "orientation_tolerance_deg"),
    [(1.0, 1.0), (1e-3, 1e-2), (1e-2, 1e-5), (1e-6, 1e-6), (1e-9, 1e-9)],
)
def test_ik_meets_the_requested_tolerances(
    model: ArmModel,
    position_tolerance_mm: float,
    orientation_tolerance_deg: float,
) -> None:
    joints = (-75.0, 35.0, -110.0, 140.0, 65.0, -200.0)
    pose = model.fk(joints)
    solution = model.ik(
        pose,
        [joint + 2.0 for joint in joints],
        position_tolerance_mm=position_tolerance_mm,
        orientation_tolerance_deg=orientation_tolerance_deg,
    )
    distance_mm, angle_deg = _gap(_flange_mm(solution), _pose_frame_mm(pose, XYZ))
    assert distance_mm <= position_tolerance_mm + 1e-9
    assert angle_deg <= orientation_tolerance_deg + 1e-9


def test_ik_never_returns_a_wrong_answer_at_tolerances_below_double_precision(
    model: ArmModel,
) -> None:
    """At a tolerance finer than double precision the result depends on the platform's rounding.

    Whether the solver lands exactly on the pose differs between Linux and Windows builds of
    numpy, so both outcomes are right: ``NoSolution``, or a solution that really is on the pose.
    """
    joints = (-75.0, 35.0, -110.0, 140.0, 65.0, -200.0)
    seed = [joint + 2.0 for joint in joints]
    target = model.fk(joints)
    try:
        solution = model.ik(target, seed, position_tolerance_mm=1e-15)
    except NoSolution:
        return
    reached = model.fk(solution)
    distance_mm = math.dist(reached.as_tuple()[:3], target.as_tuple()[:3])
    assert distance_mm <= 1e-9


@pytest.mark.parametrize(
    "arguments",
    [
        {"position_tolerance_mm": 0.0},
        {"position_tolerance_mm": -1e-6},
        {"position_tolerance_mm": math.nan},
        {"position_tolerance_mm": math.inf},
        {"orientation_tolerance_deg": 0.0},
        {"orientation_tolerance_deg": -1.0},
        {"orientation_tolerance_deg": math.nan},
        {"max_iterations": 0},
        {"max_iterations": -5},
    ],
)
def test_ik_refuses_bad_tolerances_and_budgets(
    model: ArmModel,
    arguments: dict[str, float],
) -> None:
    joints = (10.0, 20.0, 30.0, 40.0, 50.0, 60.0)
    with pytest.raises(ValueError, match="must be"):
        model.ik(model.fk(joints), joints, **arguments)


def _ik_cases(count: int) -> list[tuple[tuple[float, ...], list[float]]]:
    """Joint vectors inside the CR3 limits and seeds within two degrees of them."""
    random = np.random.default_rng(20261116)
    lower_deg, upper_deg = zip(*CR3_LIMITS_DEG, strict=True)
    joints = random.uniform(lower_deg, upper_deg, size=(count, 6))
    seeds = joints + random.uniform(-2.0, 2.0, size=(count, 6))
    pairs = zip(joints.tolist(), seeds.tolist(), strict=True)
    return [(tuple(q), list(seed)) for q, seed in pairs]


def test_ik_is_deterministic(model: ArmModel) -> None:
    other = ArmModel.from_urdf(URDF_PATH)
    for joints, seed in _ik_cases(50):
        pose = model.fk(joints)
        first = model.ik(pose, seed)
        assert model.ik(pose, seed) == first
        assert other.ik(pose, seed) == first
    far_seed = (150.0, 100.0, -120.0, -200.0, 80.0, 310.0)
    pose = model.fk((-60.0, -30.0, 75.0, 110.0, -45.0, 20.0))
    assert model.ik(pose, far_seed) == other.ik(pose, far_seed)


def test_the_model_can_be_shared_between_threads(model: ArmModel) -> None:
    cases = _ik_cases(200)

    def solve(
        case: tuple[tuple[float, ...], list[float]],
    ) -> tuple[Pose, tuple[float, ...]]:
        joints, seed = case
        pose = model.fk(joints)
        return pose, model.ik(pose, seed)

    alone = [solve(case) for case in cases]
    with ThreadPoolExecutor(max_workers=8) as pool:
        together = list(pool.map(solve, cases))
    assert together == alone


# --------------------------------------------------------------------------------------
# Speed
# --------------------------------------------------------------------------------------


def _median_ms(calls: Iterable[Callable[[], object]]) -> float:
    durations_ns = []
    for call in calls:
        started_ns = time.perf_counter_ns()
        call()
        durations_ns.append(time.perf_counter_ns() - started_ns)
    return statistics.median(durations_ns) / 1e6


def test_fk_takes_under_a_fifth_of_a_millisecond(model: ArmModel) -> None:
    cases = _ik_cases(1000)
    median_ms = _median_ms(lambda q=joints: model.fk(q) for joints, _ in cases)
    assert median_ms < 0.2


def test_ik_takes_under_five_milliseconds(model: ArmModel) -> None:
    cases = [(model.fk(joints), seed) for joints, seed in _ik_cases(1000)]
    median_ms = _median_ms(lambda p=pose, s=seed: model.ik(p, s) for pose, seed in cases)
    assert median_ms < 5.0
