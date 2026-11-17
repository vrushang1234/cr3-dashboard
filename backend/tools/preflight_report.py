"""Results, console summary, report.json and the diagnostics zip of the preflight tool.

Specified in docs/architecture/preflight.md sections 4, 7 and 8. Standard library only.
"""

import contextlib
import json
import math
import os
import tempfile
import zipfile
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Final, Literal

__all__ = [
    "CHECKS",
    "STATUS_RANK",
    "CheckResult",
    "Finding",
    "Status",
    "ascii_safe",
    "check_status",
    "dumps_json",
    "json_safe",
    "render_summary",
    "report_json",
    "verdict_of",
    "write_zip",
]

Status = Literal["PASS", "WARN", "FAIL", "INFO", "SKIP"]

# Worst first: a check's status is the worst of its findings (preflight.md section 4).
STATUS_RANK: Final[Mapping[str, int]] = {"FAIL": 4, "WARN": 3, "PASS": 2, "INFO": 1, "SKIP": 0}

# (id, name, title) of the fifteen checks, in report order.
CHECKS: Final[tuple[tuple[str, str, str], ...]] = (
    ("C01", "environment", "Environment"),
    ("C02", "dashboard_connect", "Dashboard connection"),
    ("C03", "tcp_mode", "TCP mode"),
    ("C04", "feedback_connect", "Feedback connection"),
    ("C05", "feedback_stream", "Feedback stream"),
    ("C06", "robot_type", "Robot type"),
    ("C07", "state", "State"),
    ("C08", "cross_check", "Decoding cross-check"),
    ("C09", "alarms", "Alarms"),
    ("C10", "second_dashboard", "Second dashboard connection"),
    ("C11", "second_feedback", "Second feedback connection"),
    ("C12", "kinematics_probe", "Kinematics probe"),
    ("C13", "orientation_convention", "Orientation convention"),
    ("C14", "terminal485", "Flange RS485 settings"),
    ("C15", "notes", "Operator notes"),
)

_INDENT: Final[str] = " " * 6


@dataclass
class Finding:
    """One result line of a check: a stable code, a status and a message for the operator."""

    code: str
    status: Status
    message: str
    lines: list[str] = field(default_factory=list)


@dataclass
class CheckResult:
    """The findings and details of one check."""

    check_id: str
    name: str
    title: str
    findings: list[Finding] = field(default_factory=list)
    details: dict[str, Any] = field(default_factory=dict)

    @property
    def status(self) -> Status:
        """The worst status of the findings (``SKIP`` when there are none)."""
        return check_status(self.findings)

    def add(self, code: str, status: Status, message: str, lines: Iterable[str] = ()) -> Finding:
        """Append a finding and return it."""
        finding = Finding(code=code, status=status, message=message, lines=list(lines))
        self.findings.append(finding)
        return finding

    def codes(self) -> list[str]:
        """The codes of the findings, in order."""
        return [finding.code for finding in self.findings]


def check_status(findings: Sequence[Finding]) -> Status:
    """The worst status among ``findings`` in the order FAIL > WARN > PASS > INFO > SKIP."""
    worst: Status = "SKIP"
    for finding in findings:
        if STATUS_RANK[finding.status] > STATUS_RANK[worst]:
            worst = finding.status
    return worst


def verdict_of(results: Sequence[CheckResult]) -> str:
    """``FAIL`` if any check failed, else ``PASS_WITH_WARNINGS`` if any warned, else ``PASS``."""
    statuses = [result.status for result in results]
    if "FAIL" in statuses:
        return "FAIL"
    if "WARN" in statuses:
        return "PASS_WITH_WARNINGS"
    return "PASS"


def ascii_safe(text: str) -> str:
    """Replace every non-ASCII character with ``?`` (console output is ASCII only)."""
    return text.encode("ascii", "replace").decode("ascii")


def json_safe(value: Any) -> Any:
    """Copy ``value`` for JSON: tuples become lists, non-finite floats become ``None``."""
    if isinstance(value, float):
        return value if math.isfinite(value) else None
    if isinstance(value, Mapping):
        return {str(key): json_safe(item) for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [json_safe(item) for item in value]
    return value


def render_summary(
    header: Sequence[str],
    results: Sequence[CheckResult],
    decision_32: str,
    diagnostics_line: str,
    upload_line: str | None,
) -> list[str]:
    """The console summary block of preflight.md section 7 (without the progress lines)."""
    lines = list(header)
    lines.append("")
    for result in results:
        for finding in result.findings:
            lines.append(f"[{finding.status}] {result.check_id} {result.title}: {finding.message}")
            lines.extend(f"{_INDENT}{extra}" for extra in finding.lines)
    failed = sum(1 for result in results if result.status == "FAIL")
    warned = sum(1 for result in results if result.status == "WARN")
    lines.append(f"Result: {verdict_of(results)}  ({failed} failed, {warned} warning(s))")
    lines.append(f"Straight-line motion through the stream (decision 32): {decision_32}")
    lines.append(diagnostics_line)
    if upload_line is not None:
        lines.append(upload_line)
    return lines


def report_json(
    *,
    version: str,
    started_utc: str,
    duration_s: float,
    python: str,
    platform_text: str,
    target: Mapping[str, Any],
    options: Mapping[str, Any],
    results: Sequence[CheckResult],
    exit_code: int,
    decision_32: str,
    notes: Mapping[str, str] | None,
) -> dict[str, Any]:
    """The ``report.json`` object (format version 1), keys in the order of preflight.md 8."""
    return {
        "format_version": 1,
        "tool": {"name": "cr3-dashboard preflight", "version": version},
        "started_utc": started_utc,
        "duration_s": duration_s,
        "environment": {"python": python, "platform": platform_text},
        "target": dict(target),
        "options": dict(options),
        "verdict": verdict_of(results),
        "exit_code": exit_code,
        "decision_32": decision_32,
        "checks": [
            {
                "id": result.check_id,
                "name": result.name,
                "title": result.title,
                "status": result.status,
                "findings": [
                    {
                        "code": finding.code,
                        "status": finding.status,
                        "message": finding.message,
                        "lines": list(finding.lines),
                    }
                    for finding in result.findings
                ],
                "details": result.details,
            }
            for result in results
        ],
        "notes": None if notes is None else dict(notes),
    }


def dumps_json(value: Any, *, indent: int | None = None) -> str:
    """Serialise strictly: finite numbers only, original (non-ASCII) text kept."""
    return json.dumps(json_safe(value), indent=indent, ensure_ascii=False, allow_nan=False)


def write_zip(directory: Path, file_name: str, members: Sequence[tuple[str, bytes]]) -> Path:
    """Write ``members`` to ``directory/file_name`` atomically and return the absolute path.

    The directory is created if needed. The zip is written under a temporary name in the same
    directory and then renamed with ``os.replace``. Raises ``OSError`` on failure.
    """
    directory.mkdir(parents=True, exist_ok=True)
    final = (directory / file_name).resolve()
    handle, temporary_name = tempfile.mkstemp(prefix=".preflight-", suffix=".tmp", dir=directory)
    temporary = Path(temporary_name)
    try:
        with (
            os.fdopen(handle, "wb") as stream,
            zipfile.ZipFile(stream, "w", compression=zipfile.ZIP_DEFLATED) as archive,
        ):
            for name, data in members:
                archive.writestr(name, data)
        temporary.replace(final)
    except BaseException:
        with contextlib.suppress(OSError):
            temporary.unlink(missing_ok=True)
        raise
    return final
