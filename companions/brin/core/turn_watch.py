"""Watch a chat turn that outlived the sync window (202) to its end.

The gateway answers 202 when a turn runs past the sync window; the turn ends in
the background. A message queued behind a context handoff can then find its
session retired: the gateway drops it and lists its bus id as undelivered (D1,
docs/chat-contract.md). This watch sends it again once, through the caller's usual
path (a clean session, the same text), and says "not delivered" when that
fails too. Never silence.
"""
import asyncio
import time
from typing import Any, Awaitable, Callable, Dict, Optional


async def watch_turn(desk_id: str, bus_id: Optional[int],
                     read: Callable[[], Awaitable[Optional[Dict[str, Any]]]],
                     resend: Callable[[], Awaitable[bool]], *, until: float,
                     sleep: Callable[[float], Awaitable[Any]] = asyncio.sleep,
                     step: float = 5.0, misses_max: int = 6) -> str:
    """How the turn ended: "ended", "resent" (sent again and ended),
    "not-delivered", "unknown" (the gateway stopped answering) or "timeout".

    read(): the gateway's desks in progress, {"desks": [...], "undelivered": [...]},
    or None when it could not be read. resend(): True when the message was
    taken again."""
    resent = False
    misses = 0
    while time.monotonic() < until:
        await sleep(step)
        state = await read()
        if state is None:
            misses += 1
            if misses < misses_max:
                continue
            return "unknown"
        misses = 0
        if any(d.get("desk_id") == desk_id for d in state.get("desks") or []):
            continue
        if bus_id is not None and bus_id in (state.get("undelivered") or []):
            if resent:
                return "not-delivered"
            resent = True
            if not await resend():
                return "not-delivered"
            continue
        return "resent" if resent else "ended"
    return "timeout"
