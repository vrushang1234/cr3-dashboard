"""Network guard for test runs: a connection to a non-loopback address fails at once.

The tests talk to fake robots and servers on localhost only. This guard makes sure that a test, or
the code under test, can never reach the real robot (or anything else on a network) by mistake.

It wraps `socket.socket.connect`, `connect_ex` and `sendto`, and the name lookups
`socket.getaddrinfo` and `socket.gethostbyname`. Loopback addresses (`127.0.0.0/8`, `::1`), the
unspecified address, `localhost` and Unix sockets pass. Anything else raises `NetworkGuardError`
before a single packet is sent, and the refusal is appended to the file named by the environment
variable `CR3_NET_GUARD_LOG`, when it is set, so that a run can still fail when the code under test
catches the error.

`NetworkGuardError` is a `RuntimeError`, not an `OSError`: code that treats connection failures as
"robot unreachable" must not turn it into an ordinary failure.

Covered: Python code in the process that installed it (`tests/conftest.py` does so in the pytest
process and in every pytest-xdist worker) and, through `tests/netguard_site/sitecustomize.py`,
every Python process that starts with the environment variables `CR3_NET_GUARD=1` and
`PYTHONPATH` containing `tests/netguard_site` (`conftest.py` sets both for the processes the tests
start). NOT covered: programs that are not Python (Node, Chrome, npm, git), code that uses the
private `_socket` module directly, and a Python process started with a cleared environment or
with `-S`/`-I` (these skip `sitecustomize`).
"""

from __future__ import annotations

import ipaddress
import os
import socket
from pathlib import Path
from typing import Any

__all__ = ["ENV_ENABLE", "ENV_LOG", "NetworkGuardError", "install", "is_local_host"]

ENV_ENABLE = "CR3_NET_GUARD"
ENV_LOG = "CR3_NET_GUARD_LOG"
_MARK = "_cr3_net_guard_installed"


class NetworkGuardError(RuntimeError):
    """A test run tried to reach an address that is not on this machine."""


def is_local_host(host: object) -> bool:
    """True for an address or name that stays on this machine."""
    if host is None:
        return True
    if isinstance(host, bytes):
        host = host.decode("ascii", "replace")
    if not isinstance(host, str):
        return False
    name = host.strip().rstrip(".").lower()
    if name in ("", "localhost"):
        return True
    try:
        address = ipaddress.ip_address(name.split("%", 1)[0])
    except ValueError:
        return False  # a name other than localhost would need a lookup on the network
    if isinstance(address, ipaddress.IPv6Address) and address.ipv4_mapped is not None:
        address = address.ipv4_mapped
    return address.is_loopback or address.is_unspecified


def _refuse(what: str, target: object) -> NetworkGuardError:
    text = (
        f"NETWORK GUARD: {what} {target!r} refused. Tests may only use loopback (127.0.0.1). "
        "Nothing was sent."
    )
    log = os.environ.get(ENV_LOG)
    if log:
        try:
            with Path(log).open("a", encoding="utf-8", newline="\n") as handle:
                handle.write(f"pid {os.getpid()}: {text}\n")
        except OSError:
            pass
    return NetworkGuardError(text)


def _check_address(sock: socket.socket, address: Any, what: str) -> None:
    if sock.family not in (socket.AF_INET, socket.AF_INET6):
        return  # Unix sockets and the like never leave the machine
    host = address[0] if isinstance(address, tuple) and address else address
    if not is_local_host(host):
        raise _refuse(what, address)


def install() -> None:
    """Install the guard in this process. Safe to call more than once."""
    if getattr(socket.socket, _MARK, False):
        return
    original_connect = socket.socket.connect
    original_connect_ex = socket.socket.connect_ex
    original_sendto = socket.socket.sendto
    original_getaddrinfo = socket.getaddrinfo
    original_gethostbyname = socket.gethostbyname

    def connect(self: socket.socket, address: Any) -> None:
        _check_address(self, address, "connect to")
        original_connect(self, address)

    def connect_ex(self: socket.socket, address: Any) -> int:
        _check_address(self, address, "connect to")
        return original_connect_ex(self, address)

    def sendto(self: socket.socket, data: Any, *args: Any) -> int:
        _check_address(self, args[-1], "send to")
        return original_sendto(self, data, *args)

    def getaddrinfo(host: Any, *args: Any, **kwargs: Any) -> Any:
        if not is_local_host(host):
            raise _refuse("name lookup of", host)
        return original_getaddrinfo(host, *args, **kwargs)

    def gethostbyname(host: str) -> str:
        if not is_local_host(host):
            raise _refuse("name lookup of", host)
        return original_gethostbyname(host)

    socket.socket.connect = connect  # type: ignore[method-assign]
    socket.socket.connect_ex = connect_ex  # type: ignore[method-assign]
    socket.socket.sendto = sendto  # type: ignore[method-assign]
    socket.getaddrinfo = getaddrinfo
    socket.gethostbyname = gethostbyname
    setattr(socket.socket, _MARK, True)
