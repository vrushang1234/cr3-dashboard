"""The vendor files under ``third_party/dobot/`` are exactly the ones recorded.

``third_party/SOURCES.md`` lists every vendor file with its SHA-256. These tests
recompute the checksums and fail on a mismatch, on a listed file that is missing, and
on a file under ``third_party/dobot/`` that is not listed. They use only the standard
library.

Each ``## name`` heading of ``SOURCES.md`` that is followed by a table describes the
folder ``third_party/dobot/name``; the table's ``File`` column holds paths relative to
that folder and its ``SHA-256`` column the expected checksum.
"""

import hashlib
import re
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[2]
SOURCES_MD = REPO_ROOT / "third_party" / "SOURCES.md"
VENDOR_ROOT = REPO_ROOT / "third_party" / "dobot"

_SHA256 = re.compile(r"[0-9a-f]{64}")
_SEPARATOR_CELL = re.compile(r":?-+:?")


def _cells(line: str) -> list[str]:
    """Return the cells of one Markdown table row, without backticks or padding."""
    return [cell.strip().strip("`") for cell in line.strip().strip("|").split("|")]


def listed_checksums(sources_text: str) -> tuple[dict[str, str], list[str]]:
    """Return the checksums listed in ``SOURCES.md`` and the problems found in it.

    The checksums are keyed by the file's POSIX path relative to ``third_party/dobot``.
    """
    listed: dict[str, str] = {}
    problems: list[str] = []
    section = ""
    columns: tuple[int, int] | None = None
    for line in sources_text.splitlines():
        if line.startswith("## "):
            section = line[3:].strip()
            columns = None
        elif not line.lstrip().startswith("|"):
            columns = None
        else:
            cells = _cells(line)
            if "File" in cells and "SHA-256" in cells:
                columns = (cells.index("File"), cells.index("SHA-256"))
            elif columns is None:
                problems.append(f"table row outside a File / SHA-256 table: {line}")
            elif not all(_SEPARATOR_CELL.fullmatch(cell) for cell in cells):
                if len(cells) <= max(columns):
                    problems.append(f"table row with too few cells: {line}")
                    continue
                name, checksum = cells[columns[0]], cells[columns[1]]
                path = f"{section}/{name}"
                if not name or not _SHA256.fullmatch(checksum):
                    problems.append(f"malformed row for {path}: {line}")
                elif path in listed:
                    problems.append(f"file is listed twice: {path}")
                else:
                    listed[path] = checksum
    if not listed:
        problems.append("no files are listed")
    return listed, problems


def vendor_problems(sources_md: Path, vendor_root: Path) -> list[str]:
    """Return every way the files under ``vendor_root`` differ from ``sources_md``."""
    listed, problems = listed_checksums(sources_md.read_text(encoding="utf-8"))
    for path, expected in listed.items():
        file = vendor_root / path
        if not file.is_file():
            problems.append(f"listed file is missing: {path}")
            continue
        actual = hashlib.sha256(file.read_bytes()).hexdigest()
        if actual != expected:
            found = f"{path} is {actual}, SOURCES.md lists {expected}"
            problems.append(f"checksum mismatch: {found}")
    present = sorted(
        file.relative_to(vendor_root).as_posix()
        for file in vendor_root.rglob("*")
        if file.is_file()
    )
    unlisted = [path for path in present if path not in listed]
    problems.extend(f"file is not listed in SOURCES.md: {path}" for path in unlisted)
    return problems


def _sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _write_tree(root: Path) -> tuple[Path, Path]:
    """Create a small vendor tree with a matching ``SOURCES.md`` under ``root``."""
    files = {
        "pkg-a/data.json": b'{"alarm": 1}\n',
        "pkg-a/LICENSE": b"MIT\n",
        "pkg-b/meshes/part.STL": bytes(range(256)),
    }
    vendor_root = root / "dobot"
    for path, data in files.items():
        file = vendor_root / path
        file.parent.mkdir(parents=True, exist_ok=True)
        file.write_bytes(data)
    lines = ["# Third-party sources", "", "Some prose with a | pipe in it.", ""]
    for section in ("pkg-a", "pkg-b"):
        lines += [f"## {section}", "", "- Upstream: https://example.invalid/", ""]
        lines += ["| File | Upstream path | SHA-256 |", "|---|---|---|"]
        for path, data in files.items():
            if path.startswith(f"{section}/"):
                name = path.removeprefix(f"{section}/")
                lines.append(f"| `{name}` | `upstream/{name}` | `{_sha256(data)}` |")
        lines.append("")
    lines += ["## Updating", "", "Replace the files and the checksums together.", ""]
    sources_md = root / "SOURCES.md"
    sources_md.write_text("\n".join(lines), encoding="utf-8")
    return sources_md, vendor_root


def test_vendor_files_match_sources_md() -> None:
    assert vendor_problems(SOURCES_MD, VENDOR_ROOT) == []


def test_sources_md_lists_the_files_this_project_depends_on() -> None:
    listed, problems = listed_checksums(SOURCES_MD.read_text(encoding="utf-8"))
    assert problems == []
    for path in (
        "python-sdk-v3/dobot_api.py",
        "python-sdk-v3/alarm_controller.json",
        "python-sdk-v3/alarm_servo.json",
        "python-sdk-v3/LICENSE",
        "ros-6axis/cr3_robot.urdf",
        "ros-6axis/LICENSE",
    ):
        assert path in listed


def test_checker_accepts_a_matching_tree(tmp_path: Path) -> None:
    sources_md, vendor_root = _write_tree(tmp_path)
    assert vendor_problems(sources_md, vendor_root) == []


def test_checker_reports_a_changed_file(tmp_path: Path) -> None:
    sources_md, vendor_root = _write_tree(tmp_path)
    changed = vendor_root / "pkg-b" / "meshes" / "part.STL"
    changed.write_bytes(changed.read_bytes()[:-1] + b"\x00")
    problems = vendor_problems(sources_md, vendor_root)
    assert len(problems) == 1
    assert problems[0].startswith("checksum mismatch: pkg-b/meshes/part.STL is ")


def test_checker_reports_changed_line_endings(tmp_path: Path) -> None:
    sources_md, vendor_root = _write_tree(tmp_path)
    changed = vendor_root / "pkg-a" / "LICENSE"
    changed.write_bytes(changed.read_bytes().replace(b"\n", b"\r\n"))
    problems = vendor_problems(sources_md, vendor_root)
    assert len(problems) == 1
    assert problems[0].startswith("checksum mismatch: pkg-a/LICENSE is ")


def test_checker_reports_a_missing_file(tmp_path: Path) -> None:
    sources_md, vendor_root = _write_tree(tmp_path)
    (vendor_root / "pkg-a" / "data.json").unlink()
    problems = vendor_problems(sources_md, vendor_root)
    assert problems == ["listed file is missing: pkg-a/data.json"]


def test_checker_reports_unlisted_files(tmp_path: Path) -> None:
    sources_md, vendor_root = _write_tree(tmp_path)
    (vendor_root / "pkg-a" / "extra.py").write_bytes(b"print('hello')\n")
    (vendor_root / "pkg-c" / "deep").mkdir(parents=True)
    (vendor_root / "pkg-c" / "deep" / "blob.bin").write_bytes(b"\x01\x02")
    (vendor_root / "stray.txt").write_bytes(b"stray\n")
    assert vendor_problems(sources_md, vendor_root) == [
        "file is not listed in SOURCES.md: pkg-a/extra.py",
        "file is not listed in SOURCES.md: pkg-c/deep/blob.bin",
        "file is not listed in SOURCES.md: stray.txt",
    ]


def test_checker_reports_a_malformed_checksum(tmp_path: Path) -> None:
    sources_md, vendor_root = _write_tree(tmp_path)
    text = sources_md.read_text(encoding="utf-8")
    checksum = _sha256(b"MIT\n")
    sources_md.write_text(text.replace(checksum, checksum[:-1]), encoding="utf-8")
    problems = vendor_problems(sources_md, vendor_root)
    assert len(problems) == 2
    assert problems[0].startswith("malformed row for pkg-a/LICENSE: ")
    assert problems[1] == "file is not listed in SOURCES.md: pkg-a/LICENSE"


def test_checker_reports_a_file_listed_twice(tmp_path: Path) -> None:
    sources_md, vendor_root = _write_tree(tmp_path)
    text = sources_md.read_text(encoding="utf-8")
    row = next(line for line in text.splitlines() if line.startswith("| `LICENSE`"))
    sources_md.write_text(text.replace(row, f"{row}\n{row}"), encoding="utf-8")
    problems = vendor_problems(sources_md, vendor_root)
    assert problems == ["file is listed twice: pkg-a/LICENSE"]


def test_checker_reports_a_sources_file_without_tables(tmp_path: Path) -> None:
    sources_md, vendor_root = _write_tree(tmp_path)
    sources_md.write_text("# Third-party sources\n\nNothing here.\n", encoding="utf-8")
    problems = vendor_problems(sources_md, vendor_root)
    assert problems[0] == "no files are listed"
    assert len(problems) == 4
