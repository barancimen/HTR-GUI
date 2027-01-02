"""Keeps other websites away from the app.

The app has no login, and any page that is open in the user's browser can send
requests to it. The browser says where a request comes from. A website whose
name was pointed at this machine gives itself away by the name in Host. Tools
such as curl send no such headers and are let through.
"""

import ipaddress
import os
import re
import socket

from fastapi.responses import JSONResponse, PlainTextResponse
from starlette.datastructures import Headers

from . import config

READING = ("GET", "HEAD", "OPTIONS")


def host_name(host: str) -> str | None:
    """The name or address in a Host header, without the port."""
    match = re.fullmatch(r"(?:\[([^\[\]]+)\]|([^:\[\]]+))(?::\d*)?", host.strip())
    return match and (match[1] or match[2]).lower().removesuffix(".")


def _is_allowed(name: str) -> bool:
    try:
        ipaddress.ip_address(name)
        return True
    except ValueError:
        pass
    own = socket.gethostname().lower()
    short = own.split(".")[0]
    listed = [config.host(), *os.environ.get("HTR_ALLOWED_HOSTS", "").split(",")]
    # "testserver" is what the client of the tests calls the app.
    return name in {"localhost", "testserver", own, short, f"{short}.local",
                    *(host_name(entry) for entry in listed)}


def _refusal(method: str, path: str, headers: Headers) -> str | None:
    """Why a request is refused, or None."""
    host = headers.get("host")
    if host is not None:
        name = host_name(host)
        if name is None or not _is_allowed(name):
            return (f'The app does not answer under the name "{name or host}". If it is the right name, add it '
                    "to the variable HTR_ALLOWED_HOSTS and start the app again.")
    if not path.startswith("/api/"):
        return None
    origin = headers.get("origin")
    if (headers.get("sec-fetch-site", "none") not in ("same-origin", "none")
            or method not in READING and origin is not None
            and origin.partition("://")[2].lower() != (host or "").lower()):
        return "The app refuses requests from other websites. Open the app itself and try again."
    return None


class Guard:
    """The middleware that refuses such requests."""

    def __init__(self, app) -> None:
        self.app = app

    async def __call__(self, scope, receive, send) -> None:
        app = self.app
        if scope["type"] == "http":
            message = _refusal(scope["method"], scope["path"], Headers(scope=scope))
            if message:
                app = (JSONResponse({"detail": message}, 403) if scope["path"].startswith("/api/")
                       else PlainTextResponse(message, 403))
        await app(scope, receive, send)
