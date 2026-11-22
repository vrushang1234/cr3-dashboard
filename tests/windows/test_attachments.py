"""What a failing test attaches to its report (`tests/stallwatch.py`, `tests/conftest.py`;
`M7-hardening.md` 11.2 row 3 and 11.3 acceptance 3), tested by a test that fails on purpose inside
a sub-run, and the scrubbing it relies on.

The sub-run is a second pytest process on a scratch test file, with the repository's `conftest.py`
loaded as a plugin. The scratch test starts a fake robot, writes a log file that names the account,
the home folder and an address, and fails.
"""

from __future__ import annotations

import getpass
import os
import subprocess
import sys
from pathlib import Path

import pytest

from tests import stallwatch
from tests.windows.benchutil import REPO_ROOT

SECTIONS = (
    "process stalls during this test",
    "process logs of this test",
    "fake robot 1 record of this test",
    "probe measurements",
)

SCRATCH = """
from pathlib import Path

import pytest

from tests.windows.probeutil import Probe


def test_fails_on_purpose(fake_robot, tmp_path, probe, report_attachments):
    probe.record("figure_ms", 12.5)
    report_attachments("a section the test asked for", lambda: "asked-for text from {home}")
    import socket
    with socket.create_connection(("127.0.0.1", fake_robot.dashboard_port)) as c:
        c.sendall(b"RobotMode()\\n")
        c.recv(100)
    (tmp_path / "server.out").write_text(
        "line one\\n"
        + "".join(f"filler {{i}}\\n" for i in range(300))
        + "{user} opened {home}/data on 192.168.5.11 and 127.0.0.1\\n"
        + "the last line\\n",
        encoding="utf-8",
    )
    assert False, "failing on purpose"
"""


def _subrun(tmp_path: Path, *, attach_dir: Path | None) -> str:
    user = getpass.getuser()
    home = str(Path.home())
    (tmp_path / "test_scratch.py").write_text(
        SCRATCH.format(user=user, home=home), encoding="utf-8"
    )
    (tmp_path / "pytest.ini").write_text(
        f"[pytest]\npythonpath = {REPO_ROOT}\nfilterwarnings = error\n", encoding="utf-8"
    )
    env = {k: v for k, v in os.environ.items() if k != stallwatch.ATTACH_DIR_ENV}
    if attach_dir is not None:
        env[stallwatch.ATTACH_DIR_ENV] = str(attach_dir)
    done = subprocess.run(
        [
            sys.executable, "-m", "pytest", "-p", "tests.conftest", "-p", "tests.windows.conftest",
            "-p", "no:cacheprovider", "-n", "0", "-q", str(tmp_path / "test_scratch.py"),
        ],
        cwd=tmp_path,
        env=env,
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=120,
        check=False,
    )  # fmt: skip
    assert done.returncode == 1, done.stdout + done.stderr
    return done.stdout


def test_a_failing_test_attaches_logs_records_and_measurements(tmp_path: Path) -> None:
    output = _subrun(tmp_path, attach_dir=None)
    for heading in SECTIONS:
        assert f" {heading} " in output, heading
    assert " a section the test asked for " in output
    assert "RobotMode()" in output  # the fake robot's record
    assert "figure_ms = 12.5" in output
    assert "the last line" in output
    assert "filler 299" in output
    assert "filler 50\n" not in output  # only the last lines (the tail is cut)


def test_what_is_attached_names_neither_the_account_nor_the_home_folder(tmp_path: Path) -> None:
    user = getpass.getuser()
    if len(user) < 3:
        pytest.skip("the account name is too short to be searched for")
    output = _subrun(tmp_path, attach_dir=None)
    attached = output[output.index(" process logs of this test ") :]
    assert user not in attached
    assert str(Path.home()) not in attached
    assert "192.168.5.11" not in attached
    assert "<ip>" in attached
    assert "127.0.0.1" in attached  # loopback is kept


def test_a_larger_tail_goes_to_the_attach_folder_only_when_it_is_named(tmp_path: Path) -> None:
    attach = tmp_path / "attach"
    sub = tmp_path / "run"
    sub.mkdir()
    _subrun(sub, attach_dir=attach)
    files = sorted(attach.glob("*.txt"))
    assert files, "nothing was written to the attach folder"
    text = files[0].read_text(encoding="utf-8")
    assert "the last line" in text
    assert "filler 299" in text
    sub2 = tmp_path / "run2"
    sub2.mkdir()
    _subrun(sub2, attach_dir=None)
    assert not (tmp_path / "run2" / "attach").exists()


def test_scrub_replaces_paths_names_and_addresses() -> None:
    home = str(Path.home())
    root = str(REPO_ROOT)
    text = f"{root}/backend/x.py and {home}/other 10.0.0.7 127.0.0.1 0.0.0.0 1.2.3"
    cleaned = stallwatch.scrub(text)
    assert cleaned.startswith("backend/x.py")
    assert "~/other" in cleaned
    assert "<ip>" in cleaned
    assert "127.0.0.1" in cleaned
    assert "0.0.0.0" in cleaned
    assert "1.2.3" in cleaned
    assert home not in cleaned


def test_the_tail_of_a_file_is_bounded(tmp_path: Path) -> None:
    path = tmp_path / "big.log"
    path.write_text("".join(f"{'x' * 400} {i}\n" for i in range(5000)), encoding="utf-8")
    tail = stallwatch.tail_of_file(path)
    assert len(tail) <= stallwatch.MAX_FILE_CHARS + 4
    assert max(len(line) for line in tail.splitlines()) <= stallwatch.MAX_LINE_CHARS + 8
