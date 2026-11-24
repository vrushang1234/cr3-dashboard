"""The built user interface (``tools.md`` 7, ``session.md`` 2, ``api.md`` 9).

``index.html`` carries the session token, substituted when it is served; every other file is
served as it is. Without a usable build every page answers ``503`` with a plain explanation.
"""

from typing import Final

from fastapi import Request
from starlette.responses import FileResponse, HTMLResponse, Response

from backend.api.middleware import INDEX_PATHS, ApiError
from backend.api.routes_server import context_of
from backend.session.origin import TOKEN_PLACEHOLDER

__all__ = ["serve_ui"]

_INDEX_NAME: Final = "index.html"

_MISMATCH_TEXT = (
    "The dashboard's user interface does not match this server. Close this window, run the "
    "update script, then start the dashboard again."
)
_MISSING_TEXT = (
    "The dashboard's user interface is missing. Close this window, run the update script, then "
    "start the dashboard again."
)


def _plain_page(text: str) -> Response:
    page = (
        '<!doctype html><html lang="en"><head><meta charset="utf-8">'
        "<title>CR3 dashboard</title></head><body><p>" + text + "</p></body></html>"
    )
    return HTMLResponse(page, status_code=503, headers={"Cache-Control": "no-store"})


async def serve_ui(request: Request) -> Response:
    """Every path that is not an API route or a WebSocket."""
    runtime = context_of(request).runtime
    if runtime.ui_state != "ok" or runtime.ui_build is None or runtime.index_html is None:
        return _plain_page(_MISMATCH_TEXT if runtime.ui_state == "mismatch" else _MISSING_TEXT)
    path = request.url.path
    if path in INDEX_PATHS:
        # The one branch that sends the page: with the token, and with the policy and
        # `no-store` that the middleware puts on exactly these paths (`session.md` 2).
        page = runtime.index_html.replace(TOKEN_PLACEHOLDER, runtime.token)
        return HTMLResponse(page)
    # Exactly one leading slash, and never `index.html` itself: `//index.html` and the like
    # would otherwise send the page without its headers (BOARD.md ruling 187(g)).
    name = path.removeprefix("/")
    if name.startswith("/") or name == _INDEX_NAME or name not in runtime.ui_files:
        raise ApiError("not_found", "There is no such file.")
    # Only names listed when the server started are served, so no path can leave the build.
    return FileResponse(runtime.ui_build.folder / name, headers={"Cache-Control": "no-cache"})
