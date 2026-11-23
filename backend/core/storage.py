"""Atomic writes, backups and versioned JSON documents (``core.md`` 9)."""

from __future__ import annotations

import contextlib
import json
import logging
import os
import time
from collections.abc import Callable, Mapping
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any, Final

from backend.core.errors import StorageError

_log = logging.getLogger("cr3.storage")

_REPLACE_RETRIES: Final = 5
_REPLACE_RETRY_DELAY_S: Final = 0.05
_STAMP_FORMAT: Final = "%Y%m%dT%H%M%SZ"

# Registered migration steps: (kind, from_version) -> function returning the next version's
# document. None exist yet (core.md 9).
MIGRATIONS: Final[dict[tuple[str, int], Callable[[dict[str, Any]], dict[str, Any]]]] = {}


def _utc_stamp(moment: datetime | None = None) -> str:
    return (moment or datetime.now(UTC)).strftime(_STAMP_FORMAT)


def write_atomic(path: Path, data: bytes | memoryview) -> None:
    """Write ``data`` so that no partial file ever appears under ``path``.

    Temporary file in the same directory, flush, fsync, ``os.replace``. A ``PermissionError``
    from the replace (Windows, target briefly held) is retried five times, 50 ms apart.
    """
    path = Path(path)
    tmp = path.with_name(f".{path.name}.{os.getpid()}.{time.perf_counter_ns()}.tmp")
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        with tmp.open("wb") as handle:
            handle.write(data)
            handle.flush()
            os.fsync(handle.fileno())
        attempt = 0
        while True:
            try:
                tmp.replace(path)
                break
            except PermissionError:
                if attempt >= _REPLACE_RETRIES:
                    raise
                attempt += 1
                time.sleep(_REPLACE_RETRY_DELAY_S)
        _fsync_directory(path.parent)
    except OSError as exc:
        with contextlib.suppress(OSError):
            tmp.unlink()
        raise StorageError(f"could not write {path.name}: {exc}", path) from exc
    except BaseException:
        with contextlib.suppress(OSError):
            tmp.unlink()
        raise


def _fsync_directory(directory: Path) -> None:
    if os.name == "nt":
        return
    try:
        fd = os.open(directory, os.O_RDONLY)
    except OSError:
        return
    try:
        os.fsync(fd)
    except OSError:
        pass
    finally:
        os.close(fd)


def _backup_dir(data_dir: Path, kind: str) -> Path:
    return Path(data_dir) / "backups" / kind


def _backup_sort_key(backup: Path) -> tuple[str, str]:
    # <name>.<stamp>.bak -> sort by stamp, then name
    stem = backup.name[: -len(".bak")]
    name, _, stamp = stem.rpartition(".")
    return (stamp, name)


def _list_backups(directory: Path, name: str | None = None) -> list[Path]:
    """Backups in ``directory``, newest first; limited to one file name if given."""
    if not directory.is_dir():
        return []
    found = [
        p
        for p in directory.iterdir()
        if p.is_file()
        and p.name.endswith(".bak")
        and (name is None or p.name.startswith(name + "."))
    ]
    found.sort(key=_backup_sort_key, reverse=True)
    return found


def backup_file(path: Path, *, kind: str, data_dir: Path, keep: int = 10) -> Path | None:
    """Copy ``path`` to ``data/backups/<kind>/<name>.<YYYYMMDD>T<HHMMSS>Z.bak``.

    Returns the backup path, or None if ``path`` does not exist. The ``keep`` newest backups of
    the kind are kept.
    """
    path = Path(path)
    try:
        content = path.read_bytes()
    except FileNotFoundError:
        return None
    except OSError as exc:
        raise StorageError(f"could not read {path.name} for backup: {exc}", path) from exc
    directory = _backup_dir(data_dir, kind)
    moment = datetime.now(UTC)
    target = directory / f"{path.name}.{_utc_stamp(moment)}.bak"
    while target.exists():  # same second: take the next free second, never overwrite
        moment += timedelta(seconds=1)
        target = directory / f"{path.name}.{_utc_stamp(moment)}.bak"
    write_atomic(target, content)
    for old in _list_backups(directory)[max(keep, 0) :]:
        with contextlib.suppress(OSError):
            old.unlink()
    return target


def _parse_document(raw: bytes) -> dict[str, Any] | None:
    """Return the document if it is a JSON object with an integer format_version, else None."""
    try:
        document = json.loads(raw.decode("utf-8"))
    except UnicodeDecodeError, ValueError:
        return None
    if not isinstance(document, dict):
        return None
    version = document.get("format_version")
    if not isinstance(version, int) or isinstance(version, bool):
        return None
    return document


def _migrate(document: dict[str, Any], *, kind: str, current_version: int) -> dict[str, Any]:
    version = document["format_version"]
    while version < current_version and (kind, version) in MIGRATIONS:
        document = MIGRATIONS[(kind, version)](document)
        version = document["format_version"]
    return document


def _newer_error(path: Path) -> StorageError:
    return StorageError(f"{path.name} was written by a newer version of this software.", path)


def read_versioned(
    path: Path,
    *,
    kind: str,
    current_version: int,
    data_dir: Path,
    fail_closed: bool = False,
) -> tuple[dict[str, Any] | None, str | None]:
    """Read a versioned JSON document.

    Returns ``(document or None if missing, name of the backup used or None)``.

    - Missing file: ``(None, None)``.
    - Version equal: the document. Lower: migrated in memory, file untouched.
    - Version higher: ``StorageError``; the file is never touched.
    - Unreadable or invalid: with ``fail_closed`` a ``StorageError`` and nothing is renamed;
      otherwise the file is renamed to ``<name>.corrupt-<time>``, the newest valid backup is
      loaded, and if there is none the result is ``(None, None)`` with a warning logged.
    """
    path = Path(path)
    try:
        raw = path.read_bytes()
    except FileNotFoundError:
        return None, None
    except OSError as exc:
        if fail_closed:
            raise StorageError(f"could not read {path.name}: {exc}", path) from exc
        raw = None
    document = _parse_document(raw) if raw is not None else None
    if document is not None:
        if document["format_version"] > current_version:
            raise _newer_error(path)
        return _migrate(document, kind=kind, current_version=current_version), None

    if fail_closed:
        raise StorageError(f"{path.name} is not a valid document.", path)

    corrupt = path.with_name(f"{path.name}.corrupt-{_utc_stamp()}")
    try:
        path.replace(corrupt)
    except OSError as exc:
        raise StorageError(
            f"could not set aside the corrupt file {path.name}: {exc}", path
        ) from exc
    for backup in _list_backups(_backup_dir(data_dir, kind), path.name):
        try:
            candidate = _parse_document(backup.read_bytes())
        except OSError:
            continue
        if candidate is None or candidate["format_version"] > current_version:
            continue
        _log.warning(
            "%s was corrupt and was set aside as %s; loaded the backup %s",
            path.name,
            corrupt.name,
            backup.name,
        )
        return _migrate(candidate, kind=kind, current_version=current_version), backup.name
    _log.warning(
        "%s was corrupt and was set aside as %s; no valid backup exists, using the empty value",
        path.name,
        corrupt.name,
    )
    return None, None


def write_versioned(
    path: Path,
    document: Mapping[str, Any],
    *,
    kind: str,
    data_dir: Path,
    backup: bool,
) -> Path | None:
    """Write a JSON document atomically, optionally backing up the previous file first.

    ``document`` must carry an integer ``format_version``. A file on disk that was written by
    a newer version is never overwritten. Returns the backup path, if one was made.
    """
    path = Path(path)
    version = document.get("format_version")
    if not isinstance(version, int) or isinstance(version, bool):
        raise StorageError("a stored document needs an integer format_version", path)
    try:
        existing = _parse_document(path.read_bytes())
    except OSError:
        existing = None
    if existing is not None and existing["format_version"] > version:
        raise _newer_error(path)
    text = json.dumps(dict(document), indent=2, ensure_ascii=False) + "\n"
    made = backup_file(path, kind=kind, data_dir=data_dir) if backup else None
    write_atomic(path, text.encode("utf-8"))
    return made
