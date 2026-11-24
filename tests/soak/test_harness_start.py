"""The soak harness's start (ruling 199(a), (b)): the build a run needs, and a start that fails.

(a) A run that does not drive the page gets a stub build in a folder of its own and depends on
nothing git ignores; a run that does needs a real build for this checkout's schema and says so
before it starts anything.
(b) A start that fails after the child exists leaves no process (the child, its fake robots) and
no open file, in each way a start can fail.
"""

from __future__ import annotations

import json
import socket
from pathlib import Path

import pytest

from tests.portutil import free_port, pid_alive
from tests.soak.session import run_s1
from tests.soakutil import ServerProcess, SoakParams, ui_dir_for
from tests.uibuildutil import checkout_schema_sha256, write_build

OLD_SHA = "0" * 64


def real_build(folder: Path) -> Path:
    write_build(folder, sha=checkout_schema_sha256())
    return folder


# -- (a) the build ----------------------------------------------------------------------------


def test_a_run_without_the_page_gets_its_own_stub_whatever_the_real_folder_holds(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    stale = tmp_path / "stale"
    write_build(stale, sha=OLD_SHA)
    for named in (tmp_path / "absent", stale):
        monkeypatch.setenv("CR3_SOAK_UI_DIR", str(named))
        folder = ui_dir_for(page=False, scratch=tmp_path / "run")
        assert folder == tmp_path / "run" / "ui-stub"
        info = json.loads((folder / "build-info.json").read_text(encoding="utf-8"))
        assert info["apiSchemaSha256"] == checkout_schema_sha256()
        assert 'name="cr3-token"' in (folder / "index.html").read_text(encoding="utf-8")
    assert not (tmp_path / "absent").exists(), "the stub never touches the named folder"


def test_a_run_with_the_page_uses_the_real_build(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    built = real_build(tmp_path / "dist")
    monkeypatch.setenv("CR3_SOAK_UI_DIR", str(built))
    assert ui_dir_for(page=True, scratch=tmp_path / "run") == built


def test_a_run_with_the_page_and_no_build_fails_naming_the_folder(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    missing = tmp_path / "no-such-dist"
    monkeypatch.setenv("CR3_SOAK_UI_DIR", str(missing))
    with pytest.raises(RuntimeError) as info:
        ui_dir_for(page=True, scratch=tmp_path / "run")
    assert str(missing) in str(info.value)
    assert "npm run build" in str(info.value)
    assert not (tmp_path / "run").exists(), "nothing is written before the refusal"


def test_a_run_with_the_page_and_a_build_for_another_schema_fails_naming_the_folder(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    stale = tmp_path / "stale-dist"
    write_build(stale, sha=OLD_SHA)
    monkeypatch.setenv("CR3_SOAK_UI_DIR", str(stale))
    with pytest.raises(RuntimeError) as info:
        ui_dir_for(page=True, scratch=tmp_path / "run")
    assert str(stale) in str(info.value)
    assert "another API schema" in str(info.value)
    assert "npm run build" in str(info.value)


def test_s1_with_the_page_refuses_before_starting_anything(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:

    monkeypatch.setenv("CR3_SOAK_UI_DIR", str(tmp_path / "nothing"))
    params = SoakParams(minutes=0.1, out_dir=tmp_path / "out", page=True)
    with pytest.raises(RuntimeError, match="npm run build"):
        run_s1(params, tmp_path / "server")
    assert not (tmp_path / "server" / "server.err").exists(), "no server was started"


# -- (b) a failed start leaves nothing --------------------------------------------------------


def watch_children(monkeypatch: pytest.MonkeyPatch) -> list[int]:
    """Record the child pids that `abort` finds, to check them afterwards."""
    seen: list[int] = []
    real = ServerProcess.children

    def spy(self: ServerProcess) -> list[int]:
        found = real(self)
        seen.extend(found)
        return found

    monkeypatch.setattr(ServerProcess, "children", spy)
    return seen


def assert_nothing_left(server: ServerProcess, kids: list[int]) -> None:
    assert server.proc is not None
    assert server.proc.poll() is not None, "the child still runs"
    assert not pid_alive(server.proc.pid)
    for pid in kids:
        assert not pid_alive(pid), f"a fake robot (pid {pid}) is left"
    assert server._err_file is None, "the log file is still open"


def test_a_start_with_no_token_leaves_nothing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    kids = watch_children(monkeypatch)
    bare = tmp_path / "ui"
    write_build(bare, sha=checkout_schema_sha256(), tokens=1)
    (bare / "index.html").write_text("<html>no placeholder</html>", encoding="utf-8")
    server = ServerProcess(tmp_path / "run", ui_dir=bare, robots=("cr3",))  # a plain 503 page
    with pytest.raises(RuntimeError, match="no token"):
        server.start()
    assert kids, "the server had a fake robot when the start failed"
    assert_nothing_left(server, kids)


def test_a_start_that_does_not_listen_in_time_leaves_nothing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    kids = watch_children(monkeypatch)
    server = ServerProcess(tmp_path / "run", robots=("cr3",))
    with pytest.raises(RuntimeError, match="did not listen"):
        server.start(listen_timeout_s=0.001)
    assert_nothing_left(server, kids)


def test_a_server_that_ends_at_start_leaves_nothing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    kids = watch_children(monkeypatch)
    port = free_port()
    with socket.socket() as blocker:  # the port is held, so the server ends with "in use"
        blocker.bind(("127.0.0.1", port))
        blocker.listen(1)
        server = ServerProcess(tmp_path / "run", port=port, robots=("cr3",))
        with pytest.raises(RuntimeError, match="ended at start"):
            server.start()
    assert_nothing_left(server, kids)


def test_any_other_exception_in_a_start_leaves_nothing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    kids = watch_children(monkeypatch)

    def boom(*_args: object) -> str:
        raise KeyError("a failure of the harness's own")

    monkeypatch.setattr(ServerProcess, "_fetch_token", boom)
    server = ServerProcess(tmp_path / "run", ui_dir=None, robots=("cr3",))
    with pytest.raises(KeyError):
        server.start()
    assert_nothing_left(server, kids)


def test_a_child_that_cannot_be_created_closes_the_log_file(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    server = ServerProcess(tmp_path / "run")
    monkeypatch.setattr(ServerProcess, "argv", lambda _self: [str(tmp_path / "no-such-program")])
    with pytest.raises(OSError, match="no-such-program"):
        server.start()
    assert server.proc is None
    assert server._err_file is None
