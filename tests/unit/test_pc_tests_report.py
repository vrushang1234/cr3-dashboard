"""The bench run's report, tested through the tool's functions (M7 section 11.2, T7.6).

The runs of the tool over stand-in suites (every row of the report, the zip, set-up failing, the
tool crashing, an empty run, the real 200-failure run) are in
`tests/integration/test_pc_tests_report_run.py`. Here: the scrubber as a property test over
generated
texts, the size bound with the budget loop, the zip's 50 MB limit and the verdict.

Proven by breaking the product (each break made, seen to fail, reverted):

* the scrubber: one replacement removed from `Scrubber.text` (the IPv6 line, and the host name
  line, one at a time): `test_a_text_full_of_private_things_comes_out_with_none_of_them` fails;
* the size bound: the `while True` loop of `write_results` made to stop after one pass
  (`break` unconditionally): `test_200_failures_with_300_kb_of_output_stay_under_the_bound` fails.
"""

from __future__ import annotations

import functools
import getpass
import os
import re
import socket
import sys
import zipfile
from pathlib import Path

import pytest
from hypothesis import given, settings
from hypothesis import strategies as st

REPO_ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(REPO_ROOT / "scripts"))

import pc_tests as tool  # noqa: E402

# ------------------------------------------------------------------ the scrubber

INVENTED_ROOT = "D:\\work\\cr3-checkout"  # a Windows checkout, as on the bench PC
INVENTED_HOME = "C:\\Users\\zorbquux"
INVENTED_USER = "zorbquux"
INVENTED_HOST = "frobnitz-pc"
OTHER_USERS = ["Mallory_Q", "qwertyperson", "A1b2c3"]


def _build_scrubber(name: str, host: str, home: str) -> tool.Scrubber:
    with pytest.MonkeyPatch.context() as patch:
        patch.setenv("HOME", home)
        patch.setenv("USER", name)
        patch.setenv("LOGNAME", name)
        patch.setenv("HOSTNAME", host)
        patch.delenv("USERNAME", raising=False)
        patch.delenv("USERPROFILE", raising=False)
        patch.delenv("COMPUTERNAME", raising=False)
        patch.setattr(socket, "gethostname", lambda: host)
        patch.setattr(tool.platform, "node", lambda: host)
        patch.setattr(tool.getpass, "getuser", lambda: name)
        patch.setattr(Path, "home", classmethod(lambda cls: cls(home)))
        return tool.Scrubber(root=Path(INVENTED_ROOT))


@functools.cache
def invented() -> tool.Scrubber:
    """A scrubber for an invented checkout, home, account and machine."""
    return _build_scrubber(INVENTED_USER, INVENTED_HOST, INVENTED_HOME)


@pytest.fixture
def scrubber() -> tool.Scrubber:
    return invented()


octet = st.integers(min_value=0, max_value=255)
private_or_public_ipv4 = st.tuples(octet, octet, octet, octet).filter(
    lambda t: t[0] not in (127, 0)
)
ipv4_text = private_or_public_ipv4.map(lambda t: ".".join(map(str, t)))
loopback_text = st.sampled_from(["127.0.0.1", "127.0.1.1", "127.255.255.254", "0.0.0.0"])
group = st.integers(min_value=0, max_value=0xFFFF).map(lambda n: f"{n:x}")
ipv6_full = st.lists(group, min_size=8, max_size=8).map(":".join)
ipv6_link_local = st.lists(group, min_size=1, max_size=4).map(lambda g: "fe80::" + ":".join(g))
mac = st.tuples(*[st.integers(0, 255)] * 6).flatmap(
    lambda t: st.sampled_from([":", "-"]).map(lambda sep: sep.join(f"{b:02x}" for b in t))
)
other_user_names = st.sampled_from(OTHER_USERS)
tail = st.sampled_from(["", "\\file.txt", "/file.txt", "\\\\deep\\\\x", "/a/b/c.py"])
other_folders = st.one_of(
    st.tuples(other_user_names, tail).map(lambda t: (t[0], f"C:\\Users\\{t[0]}{t[1]}")),
    st.tuples(other_user_names, tail).map(lambda t: (t[0], f"c:/Users/{t[0]}{t[1]}")),
    st.tuples(other_user_names, tail).map(lambda t: (t[0], f"C:\\\\Users\\\\{t[0]}{t[1]}")),
    st.tuples(other_user_names, tail).map(lambda t: (t[0], f"/home/{t[0]}{t[1]}")),
    st.tuples(other_user_names, tail).map(lambda t: (t[0], f"/Users/{t[0]}{t[1]}")),
    st.sampled_from(["MALLOR~1", "QWERTY~2", "ZORBQU~1"]).map(
        lambda n: (n, f"C:\\Users\\{n}\\AppData")
    ),
)
checkout_paths = st.sampled_from(
    [
        INVENTED_ROOT,
        INVENTED_ROOT + "\\scripts\\y.py",
        INVENTED_ROOT.replace("\\", "/") + "/tests/unit/x.py",
        INVENTED_ROOT.replace("\\", "\\\\") + "\\\\z.py",
    ]
)
home_paths = st.sampled_from(
    [
        INVENTED_HOME,
        INVENTED_HOME + "\\.config\\x",
        INVENTED_HOME.replace("\\", "/") + "/.config/x",
        INVENTED_HOME.replace("\\", "\\\\") + "\\\\x",
        "/home/zorbquux/.config/x",
    ]
)
filler = st.text(alphabet="abcdefghij klmnop.,:;=()[]'\"-_\n", max_size=30)


def build(*pieces: str) -> str:
    return " ".join(pieces)


@given(
    ips=st.lists(ipv4_text, min_size=1, max_size=3),
    ip6=st.lists(st.one_of(ipv6_full, ipv6_link_local), min_size=1, max_size=2),
    macs=st.lists(mac, min_size=1, max_size=2),
    others=st.lists(other_folders, min_size=1, max_size=3),
    root=checkout_paths,
    home=home_paths,
    before=filler,
    after=filler,
)
@settings(max_examples=150)
def test_a_text_full_of_private_things_comes_out_with_none_of_them(
    ips: list[str],
    ip6: list[str],
    macs: list[str],
    others: list[tuple[str, str]],
    root: str,
    home: str,
    before: str,
    after: str,
) -> None:
    """Every kind of private thing at once, among filler; none survives and every loopback does.

    Proven by breaking the product: one replacement removed from `Scrubber.text` (the IPv6 line,
    the MAC line, the host-name line, the home-folder loop, or the other-account pattern): the
    test fails on the thing no longer replaced.
    """
    text = build(
        before,
        root,
        home,
        *ips,
        *ip6,
        *macs,
        *(path for _name, path in others),
        f"user {INVENTED_USER} on {INVENTED_HOST}",
        f"(host={INVENTED_HOST}) [{INVENTED_USER}]",
        "127.0.0.1 and 127.9.9.9 and 0.0.0.0",
        after,
    )
    out = invented().text(text)
    assert INVENTED_ROOT not in out
    assert INVENTED_ROOT.replace("\\", "/") not in out
    assert INVENTED_ROOT.replace("\\", "\\\\") not in out
    assert INVENTED_HOME not in out
    assert INVENTED_HOME.replace("\\", "/") not in out
    assert INVENTED_HOME.replace("\\", "\\\\") not in out
    assert not re.search(rf"(?i)(?<![A-Za-z0-9_]){INVENTED_USER}(?![A-Za-z0-9_])", out)
    assert not re.search(rf"(?i)(?<![A-Za-z0-9_]){INVENTED_HOST}(?![A-Za-z0-9_])", out)
    for name, _path in others:
        assert name not in out, (name, out)
    for address in ips:
        assert address not in out, (address, out)
    for address in ip6:
        assert address not in out, (address, out)
    for address in macs:
        assert address.lower() not in out.lower(), (address, out)
    assert "127.0.0.1" in out
    assert "127.9.9.9" in out
    assert "0.0.0.0" in out


@given(address=loopback_text, around=st.sampled_from(["x{}y", "({})", "{}:8000", "http://{}/a"]))
def test_loopback_and_the_unspecified_address_are_kept(address: str, around: str) -> None:
    text = around.format(address)
    assert invented().text(text) == text


@given(ip=ipv4_text)
def test_a_public_or_private_address_is_replaced_with_its_marker(ip: str) -> None:
    assert invented().text(f"connect to {ip}:5000 failed") == "connect to <ip>:5000 failed"


def test_a_guard_refusal_says_what_was_tried_but_not_where(scrubber: tool.Scrubber) -> None:
    out = scrubber.text("NetworkGuardError: connect to 192.168.5.11:29999 refused")
    assert "192.168.5.11" not in out
    assert "connect" in out


@functools.cache
def _tom() -> tool.Scrubber:
    return _build_scrubber("tom", "benchbox", INVENTED_HOME)


@functools.cache
def _al() -> tool.Scrubber:
    return _build_scrubber("al", "benchbox", INVENTED_HOME)


@given(
    prefix=st.text(alphabet="abcdefg", min_size=1, max_size=4), suffix=st.text("xyz", max_size=3)
)
def test_a_word_that_merely_contains_a_short_account_name_is_not_mangled(
    prefix: str, suffix: str
) -> None:
    """The account is `tom` here, three characters: `tomato`, `custom` and `atom` stay, and `tom`
    alone is replaced."""
    scrub = _tom()
    words = [
        f"{prefix}tom",
        f"tom{suffix or 'a'}",
        f"{prefix}tom{suffix or 'a'}",
        "tomato",
        "custom",
    ]
    text = " ".join(words)
    assert scrub.text(text) == text
    assert scrub.text("by tom, again") == "by <user>, again"
    assert scrub.text("on benchbox.") == "on <host>."
    assert scrub.text("xbenchbox benchboxes") == "xbenchbox benchboxes"


@given(word=st.sampled_from(["algorithm", "alpha", "al", "a", "calm", "tall"]))
def test_a_two_character_account_name_is_not_replaced_as_a_word(word: str) -> None:
    assert _al().text(f"the {word} is here") == f"the {word} is here"


def test_paths_become_relative_to_the_checkout_and_the_home_becomes_a_tilde(
    scrubber: tool.Scrubber,
) -> None:
    assert scrubber.text(f"{INVENTED_ROOT}/tests/unit/x.py:12") == "tests/unit/x.py:12"
    assert scrubber.text(f"File {INVENTED_HOME}/.cache/x") == "File ~/.cache/x"
    assert scrubber.text("C:\\Users\\Other_Person\\x") == "~user\\x"


def test_the_real_values_of_this_machine_are_removed() -> None:
    """The machine that runs the test: its checkout path, home, account and machine name, read at
    run time and never written into this file."""
    real = tool.Scrubber()
    host = socket.gethostname()
    pieces = [str(tool.ROOT) + "/x", str(Path.home()) + "/y", getpass.getuser(), host]
    out = real.text(" | ".join(pieces))
    assert str(tool.ROOT) not in out
    assert str(Path.home()) not in out
    if len(getpass.getuser()) >= 3:
        assert not re.search(rf"(?i)\b{re.escape(getpass.getuser())}\b", out)
    if len(host) >= 3:
        assert not re.search(rf"(?i)(?<![\w]){re.escape(host)}(?![\w])", out)
    assert "x" in out


# ------------------------------------------------------------------ the verdict


def _info(results: list[tool.StepResult], **kwargs: object) -> tool.RunInfo:
    base: dict[str, object] = {
        "results": results,
        "violations": [],
        "facts": [("System", "test")],
        "notes": [],
        "options": "(default)",
        "workers": 1,
        "total_s": 1.0,
        "outcome": "finished",
        "commit": "abc123",
    }
    base.update(kwargs)
    return tool.RunInfo(**base)  # type: ignore[arg-type]


def _step(
    passed: int = 0, failed: int = 0, skipped: int = 0, ok: bool | None = None
) -> tool.StepResult:
    step = tool.StepResult(name="Python tests", command="x", code=0 if not failed else 1)
    step.passed, step.failed, step.skipped = passed, failed, skipped
    step.ok = (failed == 0) if ok is None else ok
    return step


def test_a_run_in_which_nothing_passed_or_failed_is_not_passed() -> None:
    assert not tool.is_good(_info([_step(0, 0, 5)]))
    assert not tool.is_good(_info([]))
    assert "| PASSED |" not in tool.first_line(_info([_step(0, 0, 5)]))
    assert tool.is_good(_info([_step(3, 0, 1)]))
    assert "| PASSED |" in tool.first_line(_info([_step(3, 0, 1)]))


def test_a_guard_violation_or_an_unfinished_run_is_not_passed() -> None:
    assert not tool.is_good(_info([_step(3)], violations=["connect to <ip>"]))
    assert not tool.is_good(_info([_step(3)], outcome="crashed: boom"))
    assert "INTERRUPTED" in tool.first_line(_info([_step(3)], outcome="interrupted"))


# ------------------------------------------------------------------ the size bound


def _failure(index: int, kilobytes: int = 300) -> tool.Failure:
    big = "q" * (kilobytes * 1000)
    return tool.Failure(
        name=f"tests/test_big.py::test_{index}",
        text=big,
        nodeid=f"tests/test_big.py::test_{index}",
        duration_s=1.5,
        sections=[
            ("process stalls during this test", big),
            ("server log (last 200 lines)", big),
            ("fake robot record (last 100 entries)", big),
            ("second server log", big),
            ("second fake robot record", big),
            ("Captured stdout call", big),
            ("Captured log call", big),
        ],
        again="failed again alone",
        again_text=big,
    )


def test_200_failures_with_300_kb_of_output_stay_under_the_bound(tmp_path: Path) -> None:
    """The report of 200 failing tests, each with 300 KB in every section, is under 15 MB and
    names every test; each failure still has its stall section.

    Proven by breaking the product: the loop in `write_results` that halves every failure's share
    made to stop after its first pass (`break` first): the file is then about 23 MB.
    """
    step = _step(0, 200, 0)
    step.failures = [_failure(i) for i in range(200)]
    step.python_pytest = True
    path = tool.write_results(_info([step]), folder=tmp_path)
    size = path.stat().st_size
    assert size < 15_000_000, size
    text = path.read_text(encoding="utf-8")
    assert text.splitlines()[0].count("failed 200") == 1
    headings = re.findall(r"^--- \[FAILED AGAIN ALONE\] .*?test_(\d+)$", text, re.M)
    assert sorted(map(int, headings)) == list(range(200))
    assert text.count("process stalls during this test") >= 200


def test_one_failure_of_a_million_characters_is_cut_but_keeps_its_stall_section() -> None:
    failure = _failure(0, kilobytes=1000)
    step = _step(0, 1, 0)
    step.failures = [failure]
    text = tool.build_report(_info([step]))
    assert len(text) < 400_000
    assert "process stalls during this test" in text
    assert "Run it again alone:" in text


# ------------------------------------------------------------------ the zip


def test_the_zip_holds_at_most_50_mb_and_says_what_it_left_out(tmp_path: Path) -> None:
    work = tmp_path / "work"
    (work / "attach").mkdir(parents=True)
    for index in range(60):  # 60 MB that does not compress
        (work / "attach" / f"blob-{index:02d}.bin").write_bytes(os.urandom(1_000_000))
    (work / "attach" / "note.txt").write_text("small text member\n", encoding="utf-8")
    step = _step(0, 1, 0)
    step.failures = [_failure(0, 1)]
    info = _info([step], work=work, started=tool.datetime.now().astimezone())
    path = tmp_path / "out.zip"
    note = tool.write_zip(path, info, tool.Scrubber())
    assert path.stat().st_size <= 50 * 2**20  # the data is held to 50,000,000 bytes
    with zipfile.ZipFile(path) as archive:
        total = sum(i.file_size for i in archive.infolist())
        assert total <= 50_000_000
        assert (
            "attached/note.txt" in archive.namelist()
            or "attached/blob-00.bin" in archive.namelist()
        )
    assert "Left out for size" in note
    assert "out.zip" in note


def test_the_zip_names_junit_records_attached_files_and_scrubs_the_text(
    tmp_path: Path, scrubber: tool.Scrubber
) -> None:
    work = tmp_path / "work"
    (work / "attach").mkdir(parents=True)
    (work / "records-0").mkdir()
    (work / "records-0" / "records-1.jsonl").write_text(
        '{"x": "10.1.2.3 and ' + INVENTED_ROOT + '/a.py"}\n', encoding="utf-8"
    )
    (work / "attach" / "log.txt").write_text(f"user {INVENTED_USER} 8.8.4.4\n", encoding="utf-8")
    junit = work / "pytest-0.xml"
    junit.write_text("<testsuite>192.168.1.9</testsuite>", encoding="utf-8")
    step = _step(0, 1, 0)
    step.junit = junit
    info = _info([step], work=work, started=tool.datetime.now().astimezone())
    path = tmp_path / "z.zip"
    tool.write_zip(path, info, scrubber)
    with zipfile.ZipFile(path) as archive:
        members = {n: archive.read(n).decode("utf-8") for n in archive.namelist()}
    assert set(members) == {
        "junit/pytest-0.xml",
        "records/records-0/records-1.jsonl",
        "attached/log.txt",
    }
    for text in members.values():
        assert not re.search(r"\d+\.\d+\.\d+\.\d+", text.replace("127.0.0.1", ""))
        assert INVENTED_USER not in text
        assert INVENTED_ROOT not in text
