"""The report's scrubber and the 8.3 short form of the account name (ruling 155(f), T7.16b).

Windows may write a long account name in a path as its short form, the first six characters, a
tilde and a digit (`LONGNA~1`). A report that uploaded such a path would name the account, so the
scrubber removes the short form wherever it stands, as a word, and leaves any other name that
merely contains `~1` alone. The account used here is invented and long (`longnameperson`).

Proven by breaking the product: the short forms taken out of the name set of the scrubber's
`_user_re` (the line `names | {short ...}` made `names`): four tests fail (the account's short
form stays in the text).
"""

from __future__ import annotations

import socket
import sys
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(REPO_ROOT / "scripts"))

import pc_tests as tool  # noqa: E402

ACCOUNT = "longnameperson"
HOME = "C:\\Users\\longnameperson"


@pytest.fixture(scope="module")
def scrubber() -> tool.Scrubber:
    with pytest.MonkeyPatch.context() as patch:
        patch.setenv("HOME", HOME)
        patch.setenv("USER", ACCOUNT)
        patch.setenv("LOGNAME", ACCOUNT)
        patch.setenv("HOSTNAME", "benchbox")
        patch.delenv("USERNAME", raising=False)
        patch.delenv("USERPROFILE", raising=False)
        patch.delenv("COMPUTERNAME", raising=False)
        patch.setattr(socket, "gethostname", lambda: "benchbox")
        patch.setattr(tool.platform, "node", lambda: "benchbox")
        patch.setattr(tool.getpass, "getuser", lambda: ACCOUNT)
        patch.setattr(Path, "home", classmethod(lambda cls: cls(HOME)))
        return tool.Scrubber(root=Path("D:\\work\\cr3-checkout"))


@pytest.mark.parametrize(
    "text",
    [
        "C:\\Users\\LONGNA~1\\x",
        "D:\\Profiles\\LONGNA~1\\x",
        "d:/profiles/longna~1/x",
        "C:\\\\Users\\\\LONGNA~1\\\\x",
        'File "D:\\Profiles\\LONGNA~2\\AppData\\y.py", line 3',
    ],
)
def test_the_short_form_of_the_account_name_is_removed(scrubber: tool.Scrubber, text: str) -> None:
    out = scrubber.text(text)
    assert "LONGNA" not in out.upper(), out
    assert "~1" not in out, out
    assert "~2" not in out, out


def test_the_short_form_inside_a_path_under_another_folder_becomes_the_user_marker(
    scrubber: tool.Scrubber,
) -> None:
    assert scrubber.text("D:\\Profiles\\LONGNA~1\\x") == "D:\\Profiles\\<user>\\x"


@pytest.mark.parametrize(
    "text",
    [
        "C:\\PROGRA~1\\Python",
        "D:\\data\\REPORT~1.TXT",
        "C:\\Windows\\SYSTEM~1\\x",
        "see MYFILE~1 and OTHERN~1",
        "C:\\Users\\SOMEON~1",  # another account's short form: the generic Users rule, not this one
    ],
)
def test_a_path_that_merely_contains_a_tilde_and_a_digit_in_another_name_is_left_alone(
    scrubber: tool.Scrubber, text: str
) -> None:
    out = scrubber.text(text)
    if text.startswith("C:\\Users\\"):
        assert out == "~user"  # the existing rule for any other account's folder
    else:
        assert out == text
