"""The import rules of docs/architecture/README.md section 3, checked by parsing every import."""

import ast
import sys
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[2]
BACKEND = REPO_ROOT / "backend"
STDLIB = set(sys.stdlib_module_names)


def module_name(path: Path) -> str:
    relative = path.relative_to(REPO_ROOT).with_suffix("")
    parts = list(relative.parts)
    if parts[-1] == "__init__":
        parts.pop()
    return ".".join(parts)


def imported_modules(path: Path) -> list[str]:
    """Absolute dotted names of everything the file imports (relative imports resolved)."""
    tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
    package = module_name(path).split(".")
    if path.name != "__init__.py":
        package = package[:-1]
    found: list[str] = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            found.extend(alias.name for alias in node.names)
        elif isinstance(node, ast.ImportFrom):
            if node.level:
                base = package[: len(package) - (node.level - 1)]
                prefix = ".".join(base)
                target = f"{prefix}.{node.module}" if node.module else prefix
            else:
                target = node.module or ""
            found.append(target)
            # `from backend import something` may import a submodule
            found.extend(f"{target}.{alias.name}" for alias in node.names if target == "backend")
    return found


def files_under(*patterns: str) -> list[Path]:
    paths: set[Path] = set()
    for pattern in patterns:
        paths.update(BACKEND.glob(pattern))
    return sorted(paths)


def is_stdlib(name: str) -> bool:
    return name.split(".", maxsplit=1)[0] in STDLIB


def violations(
    paths: list[Path], *, third_party: set[str], backend_prefixes: tuple[str, ...]
) -> list[str]:
    """Imports that are neither standard library, allowed third party, nor allowed backend."""
    bad: list[str] = []
    for path in paths:
        for name in imported_modules(path):
            top = name.split(".")[0]
            if is_stdlib(name) or top in third_party:
                continue
            if top == "backend" and any(
                name == p or name.startswith(p + ".") for p in backend_prefixes
            ):
                continue
            bad.append(f"{path.relative_to(REPO_ROOT)} imports {name}")
    return bad


def test_the_files_to_check_exist() -> None:
    assert files_under("robot/*.py")
    assert files_under("sim/*.py")
    assert files_under("tools/preflight*.py", "tools/rotation.py")


def test_robot_imports_only_the_standard_library_and_itself() -> None:
    assert (
        violations(
            files_under("robot/*.py"), third_party=set(), backend_prefixes=("backend.robot",)
        )
        == []
    )


def test_sim_imports_only_the_standard_library_numpy_and_itself() -> None:
    assert (
        violations(
            files_under("sim/*.py"), third_party={"numpy"}, backend_prefixes=("backend.sim",)
        )
        == []
    )


def test_preflight_and_rotation_import_only_stdlib_backend_robot_and_each_other() -> None:
    # `backend` itself is allowed for __version__.
    paths = files_under("tools/preflight*.py", "tools/rotation.py")
    assert (
        violations(
            paths,
            third_party=set(),
            backend_prefixes=(
                "backend",
                "backend.robot",
                "backend.tools.preflight",
                "backend.tools.preflight_checks",
                "backend.tools.preflight_report",
                "backend.tools.rotation",
            ),
        )
        == []
    )


def test_preflight_never_imports_the_fake_robot() -> None:
    for path in files_under("tools/*.py"):
        assert not any(n.startswith("backend.sim") for n in imported_modules(path)), path


def test_robot_never_imports_the_fake_robot_or_tools() -> None:
    for path in files_under("robot/*.py"):
        names = imported_modules(path)
        assert not any(n.startswith(("backend.sim", "backend.tools")) for n in names), path


def test_sim_never_imports_the_client_or_the_tools() -> None:
    for path in files_under("sim/*.py"):
        names = imported_modules(path)
        assert not any(n.startswith(("backend.robot", "backend.tools")) for n in names), path


@pytest.mark.parametrize(
    ("package", "forbidden"),
    [
        ("safety", ("backend.control", "backend.session", "backend.core", "backend.api")),
        ("control", ("backend.session", "backend.core", "backend.api")),
        ("session", ("backend.api",)),
        ("core", ("backend.api",)),
    ],
)
def test_later_packages_respect_the_layering(package: str, forbidden: tuple[str, ...]) -> None:
    for path in files_under(f"{package}/**/*.py"):
        names = imported_modules(path)
        assert not any(n == f or n.startswith(f + ".") for n in names for f in forbidden), path
