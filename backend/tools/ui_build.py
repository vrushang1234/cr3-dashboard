"""The built user interface in the data directory, and its atomic swap (``tools.md`` section 7).

Standard library only.
"""

import hashlib
import json
import os
import secrets
import shutil
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Final

from backend.tools._common import Runner

__all__ = [
    "TOKEN_PLACEHOLDER",
    "UiBuild",
    "UiBuildError",
    "api_schema_sha256",
    "build_and_swap",
    "build_problem",
    "read_current_build",
    "validate_build",
]

TOKEN_PLACEHOLDER: Final = "__CR3_SESSION_TOKEN__"
_CURRENT_VERSION: Final = 1


class UiBuildError(Exception):
    """A UI build is missing, invalid or could not be made; ``problem`` says why."""

    def __init__(self, problem: str) -> None:
        super().__init__(problem)
        self.problem = problem


@dataclass(frozen=True, slots=True)
class UiBuild:
    """A valid build folder."""

    build_id: str
    folder: Path
    api_schema_sha256: str
    git_commit: str | None


def _ui_dir(data_dir: Path) -> Path:
    return Path(data_dir) / "ui"


def _builds_dir(data_dir: Path) -> Path:
    return _ui_dir(data_dir) / "builds"


def _current_path(data_dir: Path) -> Path:
    return _ui_dir(data_dir) / "current.json"


def api_schema_sha256(repository_root: Path) -> str:
    """SHA-256 of ``backend/api/openapi.json`` in the checkout (``api.md`` 10)."""
    path = Path(repository_root) / "backend" / "api" / "openapi.json"
    try:
        return hashlib.sha256(path.read_bytes()).hexdigest()
    except OSError as exc:
        raise UiBuildError(
            f"backend/api/openapi.json cannot be read: {exc.strerror or exc}"
        ) from exc


def validate_build(folder: Path) -> UiBuild:
    """Check a build folder; raise ``UiBuildError`` naming the first problem."""
    folder = Path(folder)
    index = folder / "index.html"
    try:
        html = index.read_text(encoding="utf-8")
    except OSError:
        raise UiBuildError(f"{folder.name}: index.html is missing.") from None
    except UnicodeDecodeError:
        raise UiBuildError(f"{folder.name}: index.html is not valid UTF-8.") from None
    count = html.count(TOKEN_PLACEHOLDER)
    if count != 1:
        raise UiBuildError(
            f"{folder.name}: index.html contains {TOKEN_PLACEHOLDER} {count} times, not once."
        )
    try:
        info = json.loads((folder / "build-info.json").read_text(encoding="utf-8"))
    except OSError:
        raise UiBuildError(f"{folder.name}: build-info.json is missing.") from None
    except ValueError:
        raise UiBuildError(f"{folder.name}: build-info.json is not valid JSON.") from None
    if not isinstance(info, dict):
        raise UiBuildError(f"{folder.name}: build-info.json is not a JSON object.")
    build_id = info.get("buildId")
    schema_hash = info.get("apiSchemaSha256")
    if not isinstance(build_id, str) or not build_id:
        raise UiBuildError(f"{folder.name}: build-info.json has no buildId.")
    if not isinstance(schema_hash, str) or not schema_hash:
        raise UiBuildError(f"{folder.name}: build-info.json has no apiSchemaSha256.")
    files = info.get("files", [])
    if not isinstance(files, list) or not all(isinstance(name, str) for name in files):
        raise UiBuildError(f"{folder.name}: build-info.json has an invalid files list.")
    for name in files:
        if not (folder / name).exists():
            raise UiBuildError(
                f"{folder.name}: the file {name} listed in build-info.json is missing."
            )
    commit = info.get("gitCommit")
    return UiBuild(
        build_id=build_id,
        folder=folder,
        api_schema_sha256=schema_hash,
        git_commit=commit if isinstance(commit, str) and commit else None,
    )


def _read_current_document(data_dir: Path) -> dict[str, Any] | None:
    try:
        document = json.loads(_current_path(data_dir).read_text(encoding="utf-8"))
    except OSError:
        return None
    except ValueError:
        return None
    return document if isinstance(document, dict) else None


def read_current_build(data_dir: Path) -> UiBuild | None:
    """The build named by ``current.json``, or None if there is none or it is not valid."""
    document = _read_current_document(data_dir)
    if document is None:
        return None
    build_id = document.get("build_id")
    if not isinstance(build_id, str) or not build_id or "/" in build_id or "\\" in build_id:
        return None
    try:
        return validate_build(_builds_dir(data_dir) / build_id)
    except UiBuildError:
        return None


def build_problem(
    repository_root: Path,
    data_dir: Path,
    *,
    ui_dir: Path | None = None,
    head_commit: str | None = None,
) -> str | None:
    """Why the UI build cannot be served by this checkout (``tools.md`` T5), or None if it can.

    ``head_commit`` is the checkout's ``HEAD`` when known; it is compared with the build's
    ``gitCommit`` unless ``ui_dir`` is given.
    """
    if ui_dir is not None:
        try:
            build = validate_build(ui_dir)
        except UiBuildError as exc:
            return exc.problem
    else:
        build_or_none = read_current_build(data_dir)
        if build_or_none is None:
            return "there is no valid user interface build."
        build = build_or_none
    try:
        expected = api_schema_sha256(repository_root)
    except UiBuildError as exc:
        return exc.problem
    if build.api_schema_sha256 != expected:
        return "the user interface was built for a different API schema."
    if ui_dir is None and head_commit and build.git_commit and build.git_commit != head_commit:
        return "the user interface was built from a different commit."
    return None


def _write_current(data_dir: Path, build_id: str, previous_build_id: str | None) -> None:
    """Atomic replacement of ``current.json``: the swap."""
    path = _current_path(data_dir)
    path.parent.mkdir(parents=True, exist_ok=True)
    document = {
        "format_version": _CURRENT_VERSION,
        "build_id": build_id,
        "previous_build_id": previous_build_id,
    }
    temporary = path.with_name(f".current-{secrets.token_hex(4)}.tmp")
    data = (json.dumps(document, indent=2) + "\n").encode("utf-8")
    try:
        with temporary.open("wb") as handle:
            handle.write(data)
            handle.flush()
            os.fsync(handle.fileno())
        temporary.replace(path)
    finally:
        temporary.unlink(missing_ok=True)


def _clean_builds(data_dir: Path, keep: set[str]) -> None:
    builds = _builds_dir(data_dir)
    try:
        entries = list(builds.iterdir())
    except OSError:
        return
    for entry in entries:
        if entry.name in keep and not entry.name.startswith(".tmp-"):
            continue
        if entry.is_dir():
            shutil.rmtree(entry, ignore_errors=True)


def build_and_swap(repository_root: Path, data_dir: Path, run: Runner) -> UiBuild:
    """Steps 1 to 6 of ``tools.md`` 7. On any failure of 1 to 4 ``current.json`` and the current
    build are untouched, the temporary folder is deleted and ``UiBuildError`` is raised."""
    root = Path(repository_root)
    frontend = root / "frontend"
    builds = _builds_dir(data_dir)
    builds.mkdir(parents=True, exist_ok=True)
    temporary = builds / f".tmp-{secrets.token_hex(6)}"
    try:
        code = run(["npm", "ci"], frontend)
        if code != 0:
            raise UiBuildError(f"npm ci failed (exit code {code}).")
        code = run(["npm", "run", "build", "--", "--outDir", str(temporary)], frontend)
        if code != 0:
            raise UiBuildError(f"The user interface build failed (exit code {code}).")
        build = validate_build(temporary)
        if build.api_schema_sha256 != api_schema_sha256(root):
            raise UiBuildError("The new build does not match backend/api/openapi.json.")
        if any(bad in build.build_id for bad in ("/", "\\")) or build.build_id.startswith("."):
            raise UiBuildError("The new build has an unusable buildId.")
        final = builds / build.build_id
        if final.exists():
            raise UiBuildError(f"A build named {build.build_id} already exists.")
        temporary.replace(final)
    except OSError as exc:
        shutil.rmtree(temporary, ignore_errors=True)
        raise UiBuildError(f"The build could not be stored: {exc.strerror or exc}.") from exc
    except UiBuildError:
        shutil.rmtree(temporary, ignore_errors=True)
        raise
    previous = read_current_build(data_dir)
    previous_id = previous.build_id if previous is not None else None
    _write_current(data_dir, build.build_id, previous_id)
    keep = {build.build_id}
    if previous_id is not None:
        keep.add(previous_id)
    _clean_builds(data_dir, keep)
    return UiBuild(
        build_id=build.build_id,
        folder=final,
        api_schema_sha256=build.api_schema_sha256,
        git_commit=build.git_commit,
    )
