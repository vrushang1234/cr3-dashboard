"""T2.3 criteria 1 and 2: browser-origin protection as a table of header combinations (session.md 2)."""  # noqa: E501

from __future__ import annotations

import pytest

from backend.session.origin import (
    TOKEN_PLACEHOLDER,
    check_origin,
    needs_token,
    new_token,
    security_headers,
    token_matches,
)

PORT = 8000
GOOD_HOSTS = [f"127.0.0.1:{PORT}", f"localhost:{PORT}", f"LOCALHOST:{PORT}", f"LocalHost:{PORT}"]
GOOD_ORIGINS = [f"http://127.0.0.1:{PORT}", f"http://localhost:{PORT}"]


def check(method: str = "GET", port: int = PORT, **headers: str) -> tuple[bool, str | None]:
    verdict = check_origin(
        method=method, headers={k.replace("_", "-"): v for k, v in headers.items()}, port=port
    )
    return verdict.allowed, verdict.code


# -- Host -----------------------------------------------------------------------------------------


@pytest.mark.parametrize("host", GOOD_HOSTS)
def test_good_host_alone_passes(host: str) -> None:
    assert check(Host=host) == (True, None)


@pytest.mark.parametrize(
    "host",
    [
        "evil.com",
        f"evil.com:{PORT}",
        "127.0.0.1",
        "localhost",
        f"127.0.0.1:{PORT + 1}",
        f"localhost:{PORT + 1}",
        f"127.0.0.1.evil.com:{PORT}",
        f"localhost.evil.com:{PORT}",
        f"evil.com.localhost:{PORT}",
        f"[::1]:{PORT}",
        f"0.0.0.0:{PORT}",
        f"127.0.0.2:{PORT}",
        f"127.0.0.1:{PORT}:1",
        f"127.0.0.1:0{PORT}",
        f"@127.0.0.1:{PORT}",
        f"127.0.0.1:{PORT} ",
        "",
        ":8000",
    ],
)
def test_bad_host_is_refused(host: str) -> None:
    assert check(Host=host) == (False, "bad_host")


def test_missing_host_is_refused() -> None:
    assert check_origin(method="GET", headers={}, port=PORT).allowed is False
    assert (
        check_origin(method="GET", headers={"Origin": f"http://localhost:{PORT}"}, port=PORT).code
        == "bad_host"
    )


def test_the_port_is_the_servers_own() -> None:
    assert check(port=9001, Host="localhost:9001") == (True, None)
    assert check(port=9001, Host="localhost:8000") == (False, "bad_host")
    assert check(port=9001, Host="localhost:9001", Origin="http://localhost:8000") == (
        False,
        "bad_origin",
    )


# -- Origin ---------------------------------------------------------------------------------------


@pytest.mark.parametrize("origin", GOOD_ORIGINS)
@pytest.mark.parametrize("host", GOOD_HOSTS[:2])
def test_good_origin_passes(host: str, origin: str) -> None:
    assert check(Host=host, Origin=origin) == (True, None)


@pytest.mark.parametrize(
    "origin",
    [
        "null",
        "",
        "http://evil.com",
        f"http://evil.com:{PORT}",
        f"https://localhost:{PORT}",
        f"https://127.0.0.1:{PORT}",
        f"http://localhost:{PORT + 1}",
        "http://localhost",
        "http://127.0.0.1",
        f"http://localhost:{PORT}/",
        f"http://localhost:{PORT}/path",
        f"http://localhost.evil.com:{PORT}",
        f"http://127.0.0.1.evil.com:{PORT}",
        f"ws://localhost:{PORT}",
        f"file://localhost:{PORT}",
        f"http://[::1]:{PORT}",
    ],
)
def test_bad_origin_is_refused_when_present(origin: str) -> None:
    assert check(Host=f"localhost:{PORT}", Origin=origin) == (False, "bad_origin")


def test_no_origin_header_still_passes_this_barrier() -> None:
    assert check("POST", Host=f"localhost:{PORT}") == (True, None)  # a script; the token is next


# -- Sec-Fetch-Site -------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("method", "site", "allowed"),
    [
        ("GET", "same-origin", True),
        ("POST", "same-origin", True),
        ("PUT", "same-origin", True),
        ("DELETE", "same-origin", True),
        ("GET", "none", True),
        ("POST", "none", False),
        ("PUT", "none", False),
        ("DELETE", "none", False),
        ("GET", "same-site", False),
        ("POST", "same-site", False),
        ("GET", "cross-site", False),
        ("POST", "cross-site", False),
        ("GET", "", False),
        ("GET", "bogus", False),
    ],
)
def test_sec_fetch_site(method: str, site: str, allowed: bool) -> None:
    result = check(method, Host=f"localhost:{PORT}", Sec_Fetch_Site=site)
    assert result == ((True, None) if allowed else (False, "bad_origin"))


def test_sec_fetch_site_is_checked_together_with_origin() -> None:
    host = f"localhost:{PORT}"
    assert check(Host=host, Origin=f"http://localhost:{PORT}", Sec_Fetch_Site="same-origin") == (
        True,
        None,
    )
    assert check(Host=host, Origin=f"http://localhost:{PORT}", Sec_Fetch_Site="cross-site") == (
        False,
        "bad_origin",
    )
    assert check(Host=host, Origin="http://evil.com", Sec_Fetch_Site="same-origin") == (
        False,
        "bad_origin",
    )


def test_bad_host_wins_over_bad_origin() -> None:
    assert check(Host="evil.com", Origin="http://evil.com") == (False, "bad_host")


# -- header names, methods ------------------------------------------------------------------------


@pytest.mark.parametrize("spelling", ["host", "HOST", "Host", "hOsT"])
def test_header_names_are_compared_without_regard_to_case(spelling: str) -> None:
    assert check_origin(method="GET", headers={spelling: f"localhost:{PORT}"}, port=PORT).allowed
    assert not check_origin(method="GET", headers={spelling: "evil.com"}, port=PORT).allowed


@pytest.mark.parametrize("spelling", ["origin", "ORIGIN", "Origin"])
def test_origin_header_name_case(spelling: str) -> None:
    headers = {"Host": f"localhost:{PORT}", spelling: "http://evil.com"}
    assert check_origin(method="GET", headers=headers, port=PORT).code == "bad_origin"


@pytest.mark.parametrize("spelling", ["sec-fetch-site", "SEC-FETCH-SITE", "Sec-Fetch-Site"])
def test_sec_fetch_site_header_name_case(spelling: str) -> None:
    headers = {"Host": f"localhost:{PORT}", spelling: "cross-site"}
    assert check_origin(method="GET", headers=headers, port=PORT).code == "bad_origin"


@pytest.mark.parametrize("method", ["OPTIONS", "options", "Options"])
def test_options_is_always_refused(method: str) -> None:
    headers = {
        "Host": f"localhost:{PORT}",
        "Origin": f"http://localhost:{PORT}",
        "Sec-Fetch-Site": "same-origin",
    }
    verdict = check_origin(method=method, headers=headers, port=PORT)
    assert (verdict.allowed, verdict.code) == (False, "bad_origin")
    assert (
        check_origin(method=method, headers={"Host": f"localhost:{PORT}"}, port=PORT).code
        == "bad_origin"
    )


# -- tokens ---------------------------------------------------------------------------------------


def test_placeholder_text() -> None:
    assert TOKEN_PLACEHOLDER == "__CR3_SESSION_TOKEN__"


def test_new_token_is_long_urlsafe_and_different_each_time() -> None:
    tokens = {new_token() for _ in range(50)}
    assert len(tokens) == 50
    for token in tokens:
        assert len(token) >= 43  # secrets.token_urlsafe(32)
        assert all(c.isalnum() or c in "-_" for c in token)


def test_token_matches() -> None:
    token = new_token()
    assert token_matches(token, token) is True
    assert token_matches(token, None) is False
    assert token_matches(token, "") is False
    assert token_matches(token, token[:-1]) is False
    assert token_matches(token, token + "x") is False
    assert token_matches(token, token.swapcase()) is False
    assert token_matches(token, "é" * 10) is False  # non-ASCII must not raise
    assert token_matches(token, " " + token) is False


# -- needs_token ----------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("method", "path", "needed"),
    [
        ("GET", "/api/v1/health", False),
        ("POST", "/api/v1/health", True),
        ("GET", "/api/v1/robots", True),
        ("GET", "/api/v1/robots/cr3/state", True),
        ("POST", "/api/v1/robots/cr3/stop", True),
        ("DELETE", "/api/v1/robots/cr3/recordings/x.csv", True),
        ("GET", "/api/", True),
        ("GET", "/api/v1/bootstrap", True),
        ("GET", "/", False),
        ("GET", "/index.html", False),
        ("GET", "/assets/index-abc123.js", False),
        ("GET", "/favicon.svg", False),
        ("GET", "/ws/telemetry", False),
        ("GET", "/apix/y", False),
        ("HEAD", "/", False),
    ],
)
def test_needs_token(method: str, path: str, needed: bool) -> None:
    assert needs_token(method=method, path=path) is needed


# -- response headers -----------------------------------------------------------------------------

ALWAYS = {
    "x-content-type-options": "nosniff",
    "referrer-policy": "no-referrer",
    "cross-origin-resource-policy": "same-origin",
    "x-frame-options": "DENY",
}


def headers_of(
    *, is_index: bool = False, is_hashed_asset: bool = False, port: int = PORT
) -> dict[str, str]:
    return {
        k.lower(): v
        for k, v in security_headers(
            port=port, is_index=is_index, is_hashed_asset=is_hashed_asset
        ).items()
    }


def test_headers_on_every_response() -> None:
    for kwargs in ({}, {"is_index": True}, {"is_hashed_asset": True}):
        got = headers_of(**kwargs)  # type: ignore[arg-type]
        for name, value in ALWAYS.items():
            assert got[name] == value


def test_no_cross_origin_sharing_header_is_ever_sent() -> None:
    for kwargs in ({}, {"is_index": True}, {"is_hashed_asset": True}):
        assert not [k for k in headers_of(**kwargs) if k.startswith("access-control")]  # type: ignore[arg-type]


def test_index_headers() -> None:
    got = headers_of(is_index=True, port=8123)
    assert got["cache-control"] == "no-store"
    directives = [d.strip() for d in got["content-security-policy"].split(";") if d.strip()]
    assert directives == [
        "default-src 'self'",
        "script-src 'self'",
        "style-src 'self' 'unsafe-inline'",
        "img-src 'self' data: blob:",
        "worker-src 'self' blob:",
        "connect-src 'self' ws://127.0.0.1:8123 ws://localhost:8123",
        "frame-ancestors 'none'",
        "base-uri 'none'",
        "form-action 'none'",
    ]


def test_csp_only_on_the_index() -> None:
    assert "content-security-policy" not in headers_of()
    assert "content-security-policy" not in headers_of(is_hashed_asset=True)


def test_hashed_assets_are_cached_for_a_year() -> None:
    assert (
        headers_of(is_hashed_asset=True)["cache-control"] == "public, max-age=31536000, immutable"
    )


def test_other_static_files_are_not_cached() -> None:
    # session.md 2 says "everything else static with no-cache" without saying whether this function
    # or the static route adds it; if this function sends a Cache-Control it must be that one.
    assert headers_of().get("cache-control", "no-cache") == "no-cache"
