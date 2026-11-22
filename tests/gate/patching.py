"""Unified diffs: made from two texts, and applied to a text, with no external `patch` program.

The catalogue stores each break as a unified diff against one product file. Applying is exact:
every context and removed line of a hunk must match, at the hunk's own line or (a line number
that drifted) at one place within `SEARCH_LINES` lines of it. Anything else is `PatchStale`.
"""

from __future__ import annotations

import difflib
import re

SEARCH_LINES = 400
_HUNK = re.compile(r"^@@ -(\d+)(?:,(\d+))? \+(\d+)(?:,(\d+))? @@")


class PatchStale(Exception):
    """The diff no longer applies to the text it was given."""


def make_diff(path: str, old: str, new: str) -> str:
    """The unified diff turning `old` into `new`, for the file `path` (relative to the root)."""
    lines = difflib.unified_diff(
        old.splitlines(keepends=True),
        new.splitlines(keepends=True),
        fromfile=f"a/{path}",
        tofile=f"b/{path}",
        n=3,
    )
    return "".join(lines)


def _parse(patch: str) -> list[tuple[int, list[str]]]:
    hunks: list[tuple[int, list[str]]] = []
    for line in patch.splitlines(keepends=True):
        if line.startswith(("--- ", "+++ ")) and not hunks:
            continue
        found = _HUNK.match(line)
        if found:
            hunks.append((int(found.group(1)), []))
        elif hunks and line[:1] in (" ", "+", "-"):
            hunks[-1][1].append(line)
        elif hunks and line.startswith("\\"):
            continue
        elif hunks and line.strip() == "":
            hunks[-1][1].append(" " + line)
    return hunks


def apply_patch(text: str, patch: str) -> str:
    """`text` with `patch` applied. Raises `PatchStale` if any hunk does not match."""
    if not patch.strip():
        return text  # a patch that changes nothing applies and changes nothing
    hunks = _parse(patch)
    if not hunks:
        raise PatchStale("the patch has no hunk")
    lines = text.splitlines(keepends=True)
    out: list[str] = []
    cursor = 0
    for start, body in hunks:
        before = [b[1:] for b in body if b[0] in (" ", "-")]
        after = [b[1:] for b in body if b[0] in (" ", "+")]
        want = max(start - 1, 0)
        at = _find(lines, before, want, cursor)
        out.extend(lines[cursor:at])
        out.extend(after)
        cursor = at + len(before)
    out.extend(lines[cursor:])
    return "".join(out)


def _find(lines: list[str], before: list[str], want: int, cursor: int) -> int:
    def matches(at: int) -> bool:
        if at < cursor or at + len(before) > len(lines):
            return False
        return all(_same(lines[at + i], before[i]) for i in range(len(before)))

    if matches(want):
        return want
    near = [
        at for at in range(max(cursor, want - SEARCH_LINES), want + SEARCH_LINES + 1) if matches(at)
    ]
    if len(near) == 1:
        return near[0]
    if not near:
        raise PatchStale(f"a hunk at line {want + 1} matches nowhere within {SEARCH_LINES} lines")
    raise PatchStale(f"a hunk at line {want + 1} matches {len(near)} places")


def _same(a: str, b: str) -> bool:
    return a.rstrip("\r\n") == b.rstrip("\r\n")
