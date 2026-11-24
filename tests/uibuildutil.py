"""The user-interface build in tests: one writer of a stub build, and the check a run that needs
a real page makes before it starts anything.

A stub build is what the server needs to serve a page: an ``index.html`` with the token
placeholder once, and a ``build-info.json`` whose ``apiSchemaSha256`` is the checkout's schema.
The real build (``npm run build`` in ``frontend/``, git-ignored) is needed only by a run that
drives the page in a browser; every other run writes a stub into its own temporary folder.
"""

from __future__ import annotations

import hashlib
import json
from collections.abc import Sequence
from pathlib import Path

from backend.tools.ui_build import TOKEN_PLACEHOLDER, UiBuildError, validate_build

REPO_ROOT = Path(__file__).resolve().parents[1]
BUILD_HINT = "build it with `npm run build` in frontend/"


def checkout_schema_sha256() -> str:
    """SHA-256 of this checkout's ``backend/api/openapi.json`` (what a build is stamped with)."""
    return hashlib.sha256((REPO_ROOT / "backend" / "api" / "openapi.json").read_bytes()).hexdigest()


def write_build(
    folder: Path,
    build_id: str = "b1",
    *,
    sha: str,
    tokens: int = 1,
    files: Sequence[str] = ("index.html",),
    info: dict[str, object] | None = None,
) -> None:
    """Write a build folder: ``tokens`` placeholders in ``index.html`` (the way the real page
    carries the token, in ``<meta name="cr3-token">``) and a ``build-info.json`` (``info``
    replaces the whole document, to make a malformed one)."""
    folder.mkdir(parents=True, exist_ok=True)
    (folder / "index.html").write_text(
        "<html>" + (f'<meta name="cr3-token" content="{TOKEN_PLACEHOLDER}">' * tokens) + "</html>",
        encoding="utf-8",
    )
    document = (
        info
        if info is not None
        else {"buildId": build_id, "apiSchemaSha256": sha, "files": list(files)}
    )
    (folder / "build-info.json").write_text(json.dumps(document), encoding="utf-8")


def write_stub_build(folder: Path) -> Path:
    """A stub build for this checkout's schema in ``folder``; returns the folder."""
    write_build(folder, sha=checkout_schema_sha256())
    return folder


def require_real_build(folder: Path) -> Path:
    """Return ``folder`` if it holds a build for this checkout's schema, else raise
    ``RuntimeError`` naming the folder and saying to build it. Reads the files only (the product's
    own check: a valid build whose ``apiSchemaSha256`` equals the schema's); starts nothing."""
    try:
        build = validate_build(folder)
    except UiBuildError as exc:
        raise RuntimeError(
            f"this run drives the page and needs a built user interface, but {folder} has "
            f"none that can be served ({exc.problem}); {BUILD_HINT}"
        ) from None
    if build.api_schema_sha256 != checkout_schema_sha256():
        raise RuntimeError(
            f"this run drives the page, but the user interface in {folder} was built for "
            f"another API schema; {BUILD_HINT}"
        )
    return folder
