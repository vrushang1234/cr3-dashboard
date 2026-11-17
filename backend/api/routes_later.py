"""Routes of later phases: registered, in the schema, and answered ``not_implemented``.

Each passes the checks 1 to 3 (in the middleware) and 4 (the robot id) of ``session.md`` 1 and
then answers ``501`` with the phase (``api.md`` 3). Nothing else happens: the body is not read.
"""

from collections.abc import Awaitable, Callable

from fastapi import Request
from starlette.responses import Response

from backend.api.middleware import ApiError
from backend.api.routes_server import require_robot
from backend.api.schema import Route

__all__ = ["not_implemented_handler"]


def not_implemented_handler(route: Route) -> Callable[[Request], Awaitable[Response]]:
    """The handler of a route this build does not implement."""
    phase = route.phase
    robot_scoped = "{id}" in route.path

    async def handler(request: Request) -> Response:
        robot_id = require_robot(request) if robot_scoped else None
        raise ApiError(
            "not_implemented",
            f"This function arrives with Phase {phase}.",
            robot_id=robot_id,
            details={"phase": phase},
        )

    return handler
