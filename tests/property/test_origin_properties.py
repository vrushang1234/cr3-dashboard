"""No header combination with a foreign Host or Origin is allowed (session.md 2)."""

from __future__ import annotations

from hypothesis import given
from hypothesis import strategies as st

from backend.session.origin import check_origin

PORT = 8000
GOOD_HOSTS = {f"127.0.0.1:{PORT}", f"localhost:{PORT}"}
GOOD_ORIGINS = {f"http://127.0.0.1:{PORT}", f"http://localhost:{PORT}"}

text = st.text(alphabet=st.characters(min_codepoint=32, max_codepoint=126), min_size=0, max_size=40)
hosts = st.one_of(
    text,
    st.sampled_from(["127.0.0.1", "localhost", "evil.com:8000", f"localhost:{PORT}.evil.com"]),
    st.builds(lambda p: f"localhost:{p}", st.integers(0, 70000).filter(lambda p: p != PORT)),
    st.builds(
        lambda h: f"{h}:{PORT}", text.filter(lambda h: h.lower() not in {"127.0.0.1", "localhost"})
    ),
)
methods = st.sampled_from(["GET", "POST", "PUT", "DELETE", "PATCH", "HEAD", "OPTIONS"])
sites = st.one_of(
    st.none(), st.sampled_from(["same-origin", "none", "same-site", "cross-site"]), text
)


def is_good_host(value: str) -> bool:
    return value.lower() in GOOD_HOSTS


@given(host=hosts, method=methods, site=sites)
def test_a_foreign_host_is_never_allowed(host: str, method: str, site: str | None) -> None:
    if is_good_host(host):
        return
    headers = {"Host": host}
    if site is not None:
        headers["Sec-Fetch-Site"] = site
    assert check_origin(method=method, headers=headers, port=PORT).allowed is False


@given(origin=text, method=methods, host=st.sampled_from(sorted(GOOD_HOSTS)))
def test_a_foreign_origin_is_never_allowed(origin: str, method: str, host: str) -> None:
    if origin in GOOD_ORIGINS:
        return
    verdict = check_origin(method=method, headers={"Host": host, "Origin": origin}, port=PORT)
    assert verdict.allowed is False
    assert verdict.code == "bad_origin"


@given(
    host=st.sampled_from(sorted(GOOD_HOSTS)),
    origin=st.one_of(st.none(), st.sampled_from(sorted(GOOD_ORIGINS))),
    site=sites,
    method=methods,
)
def test_allowed_requests_have_all_three_headers_in_order(
    host: str, origin: str | None, site: str | None, method: str
) -> None:
    headers = {"Host": host}
    if origin is not None:
        headers["Origin"] = origin
    if site is not None:
        headers["Sec-Fetch-Site"] = site
    verdict = check_origin(method=method, headers=headers, port=PORT)
    expected = method != "OPTIONS" and (
        site is None or site == "same-origin" or (site == "none" and method == "GET")
    )
    assert verdict.allowed is expected
    assert (verdict.code is None) == expected
