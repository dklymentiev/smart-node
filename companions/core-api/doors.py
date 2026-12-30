"""Which application answers a connection is decided by the socket it came through.

The guests' socket reaches guest_app and nothing else; every other door reaches main. The
socket is the kernel's word, not the caller's, and when it cannot be read the connection
is refused: a guest must never fall through to the whole of core-api.
"""
import logging
import os
import socket

from starlette.responses import JSONResponse

from guest_app import app as guest_app
from main import app as main_app

log = logging.getLogger("core-api.doors")
GUEST_UDS = os.environ.get("CORE_API_GUEST_UDS", "")


async def app(scope, receive, send):
    if scope["type"] == "lifespan" or not GUEST_UDS:
        return await main_app(scope, receive, send)
    try:
        # uvicorn's protocol object owns `receive`, as in auth.peer_credentials
        sock = receive.__self__.transport.get_extra_info("socket")
        through = sock.getsockname() if sock.family == socket.AF_UNIX else ""
    except Exception as e:  # noqa: BLE001 -- not knowing the door is a refusal
        log.error("the socket of a connection cannot be read: %r", e)
        return await JSONResponse({"detail": "Not available"}, 503)(scope, receive, send)
    return await (guest_app if through == GUEST_UDS else main_app)(scope, receive, send)
