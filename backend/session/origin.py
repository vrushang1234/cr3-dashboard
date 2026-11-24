"""Browser-origin protection as pure functions (``session.md`` 2)."""

from __future__ import annotations

import hmac
import secrets
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Final, Literal

TOKEN_PLACEHOLDER: Final = "__CR3_SESSION_TOKEN__"

_HEALTH_PATH: Final = "/api/v1/health"
_API_PREFIX: Final = "/api/"


def new_token() -> str:
    """A fresh per-start token."""
    return secrets.token_urlsafe(32)


def token_matches(expected: str, offered: object) -> bool:
    """Constant-time comparison; a missing token never matches, nor one that is not a string
    or cannot be encoded (a lone surrogate from a JSON ``hello``)."""
    if not isinstance(offered, str):
        return False
    try:
        offered_bytes = offered.encode("utf-8")
    except UnicodeEncodeError:
        return False
    return hmac.compare_digest(expected.encode("utf-8"), offered_bytes)


@dataclass(frozen=True, slots=True)
class OriginVerdict:
    """Result of the Host / Origin / Sec-Fetch-Site barrier."""

    allowed: bool
    code: Literal["bad_host", "bad_origin"] | None


_ALLOWED: Final = OriginVerdict(allowed=True, code=None)
_BAD_HOST: Final = OriginVerdict(allowed=False, code="bad_host")
_BAD_ORIGIN: Final = OriginVerdict(allowed=False, code="bad_origin")


def check_origin(*, method: str, headers: Mapping[str, str], port: int) -> OriginVerdict:
    """Apply the Host, Origin and Sec-Fetch-Site rules. Header names are case-insensitive."""
    lowered = {name.lower(): value for name, value in headers.items()}
    verb = method.upper()
    if verb == "OPTIONS":
        return _BAD_ORIGIN
    host = lowered.get("host")
    if host is None or host.lower() not in (f"127.0.0.1:{port}", f"localhost:{port}"):
        return _BAD_HOST
    origin = lowered.get("origin")
    if origin is not None and origin not in (
        f"http://127.0.0.1:{port}",
        f"http://localhost:{port}",
    ):
        return _BAD_ORIGIN
    fetch_site = lowered.get("sec-fetch-site")
    if fetch_site is not None and not (
        fetch_site == "same-origin" or (fetch_site == "none" and verb == "GET")
    ):
        return _BAD_ORIGIN
    return _ALLOWED


def needs_token(*, method: str, path: str) -> bool:
    """False only for ``GET /api/v1/health`` and for paths outside ``/api/``."""
    if not path.startswith(_API_PREFIX):
        return False
    return not (method.upper() == "GET" and path == _HEALTH_PATH)


def security_headers(*, port: int, is_index: bool, is_hashed_asset: bool) -> Mapping[str, str]:
    """Response headers. The four fixed ones always; cache and CSP headers where specified."""
    headers = {
        "X-Content-Type-Options": "nosniff",
        "Referrer-Policy": "no-referrer",
        "Cross-Origin-Resource-Policy": "same-origin",
        "X-Frame-Options": "DENY",
    }
    if is_index:
        headers["Cache-Control"] = "no-store"
        headers["Content-Security-Policy"] = "; ".join(
            (
                "default-src 'self'",
                "script-src 'self'",
                "style-src 'self' 'unsafe-inline'",
                "img-src 'self' data: blob:",
                "worker-src 'self' blob:",
                f"connect-src 'self' ws://127.0.0.1:{port} ws://localhost:{port}",
                "frame-ancestors 'none'",
                "base-uri 'none'",
                "form-action 'none'",
            )
        )
    elif is_hashed_asset:
        headers["Cache-Control"] = "public, max-age=31536000, immutable"
    return headers
