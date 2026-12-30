"""The calls of guests, and nothing else.

An application of its own, served on a unix socket of its own (doors.py): the page for
guests is the one process of the node that strangers reach, and from its socket the rest
of core-api does not exist. No call takes the id of a person, an agent or a chat: all of
it is found by the personal key.
"""
import asyncio
import json
import logging
import time
import uuid

import httpx
from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import JSONResponse, StreamingResponse
from pydantic import BaseModel
from starlette.concurrency import run_in_threadpool

import event_stream
from db import cursor
from lib import guests

log = logging.getLogger("core-api.guest")

CLOSED = "This link does not work any more."     # one answer, whatever the reason
LIMIT = {"minute": "Too fast. Please wait a minute.", "day": "That is all for today. Please come back tomorrow."}
LARGEST_BODY, STREAMS_PER_GUEST, READS_PER_GUEST, LOOK_AGAIN_S = 64_000, 4, 2, 5.0

app = FastAPI(docs_url=None, redoc_url=None, openapi_url=None)
SAID = {"type": "guest.said"}
_open: dict[int, int] = {}      # guest: open live connections
_reading: dict[str, int] = {}   # key: reads under way; the threads are shared with the whole node


class SmallBodies:
    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope["type"] == "http" and scope["method"] not in ("GET", "HEAD"):
            size = dict(scope["headers"]).get(b"content-length", b"")
            if not size.isdigit() or int(size) > LARGEST_BODY:
                return await JSONResponse({"detail": "The message is too long."}, 413)(scope, receive, send)
        await self.app(scope, receive, send)


app.add_middleware(SmallBodies)


class Enter(BaseModel):
    link: str
    name: str | None = None


class Say(BaseModel):
    text: str = ""
    new: bool = False               # begin another chat with the same agent
    id: uuid.UUID | None = None     # the page's own id: the same message sent twice is one


def _key(request: Request) -> str:
    kind, _, key = request.headers.get("authorization", "").partition(" ")
    return key.strip() if kind.lower() == "bearer" else ""


def _guest(cur, key: str) -> dict:
    guest = guests.holder(cur, key) if key else None
    if guest is None:
        raise HTTPException(403, CLOSED)
    return guest


@app.post("/api/guest/enter", status_code=201)
def enter(body: Enter):
    with cursor(commit=True) as cur:
        got = guests.enter(cur, body.link, body.name)
    if got is None:
        raise HTTPException(403, CLOSED)
    return got


@app.post("/api/guest/messages", status_code=202)
async def say(body: Say, request: Request):
    guest = await run_in_threadpool(_say, body, _key(request))
    # the open page shows it as taken now; the journal speaks only when the agent answers
    for q in list(event_stream._subscribers.get((guest["tenant_id"], guest["user_id"]), ())):
        if not q.full():
            q.put_nowait(SAID)
    return {"chat": guest["chat"]}


def _say(body: Say, key: str) -> dict:
    text = body.text.strip()
    if not text and not body.new:
        raise HTTPException(422, "Write something first.")
    with cursor(commit=True) as cur:
        guest = _guest(cur, key)
        if len(text) > guest["message_length"]:
            raise HTTPException(422, f"A message is at most {guest['message_length']} letters.")
        # beginning a chat counts as a message: otherwise it is a row in the owner's base for free
        limit = guests.count(cur, guest)
        if body.new and not limit:
            guest["chat"] = guests.new_chat(cur, guest["tenant_id"], guest["user_id"], guest["slug"], guest["name"])
            cur.execute("UPDATE sn_config.guest_keys SET desk_id = %s WHERE id = %s", (guest["chat"], guest["id"]))
    if limit:
        raise HTTPException(429, LIMIT[limit])
    if text:
        try:
            r = guests.ask_brin("/api/message", {
                "message": text, "agent": guest["slug"], "channel": "web-chat", "stream": False, "wait_seconds": 1,
                "client_turn_id": str(body.id) if body.id else None,
                "context": {"user_id": "desk:" + guest["chat"], "studio_user": guest["handle"]}})
        except httpx.HTTPError as e:
            log.warning("a guest's message did not reach brin: %s", type(e).__name__)
            raise HTTPException(502, "It did not get through. Please send it again.") from None
        if r.status_code == 403:
            raise HTTPException(403, CLOSED)
        if r.status_code >= 400:
            log.warning("brin answered %s to a guest's message", r.status_code)
            raise HTTPException(502, "It did not get through. Please send it again.")
    return guest


def _look(key: str) -> dict:
    """The guest's own chat, as they may see it."""
    from routes.desks import desk_rows
    with cursor() as cur:
        guest = _guest(cur, key)
        cur.execute(f"SELECT {guests.WAITING} OR {guests.ON_THE_WAY} AS waiting FROM sn_core.desks d WHERE d.id = %s", (guest["chat"],))
        waiting = cur.fetchone()["waiting"]
        # asked first: an answer that comes in between is then in the words, never "done" without its words
        rows = desk_rows(cur, guest["chat"], guest["tenant_id"])
    return {"agent": guest["title"], "chat": guest["chat"], "waiting": waiting, "messages": [
        {"mine": r["role"] == "user", "text": r["content"],
         **({"checking": True} if r.get("checking") else {}),
         **({"id": r["client_turn_id"]} if r.get("client_turn_id") else {})}
        for r in rows if not r.get("silent")]}


@app.get("/api/guest/messages")
async def messages(request: Request):
    """The chat as it is now; with Accept: text/event-stream, again each time it changes."""
    key = _key(request)
    if _reading.get(key, 0) >= READS_PER_GUEST:
        raise HTTPException(429, "Too fast. Please wait a moment.")
    _reading[key] = _reading.get(key, 0) + 1
    try:
        now = await run_in_threadpool(_look, key)
    finally:
        _reading[key] -= 1
        if not _reading[key]:
            del _reading[key]
    if "text/event-stream" not in request.headers.get("accept", ""):
        return now
    who = await run_in_threadpool(_who, key)
    if _open.get(who[1], 0) >= STREAMS_PER_GUEST:
        raise HTTPException(429, "This chat is open in too many windows.")

    async def lines():
        # counted here and not above: a page that went away before the first line never gets to `finally`
        _open[who[1]] = _open.get(who[1], 0) + 1
        q = event_stream.subscribe(*who)
        last, seen = None, now
        try:
            while True:
                yield ": here\n\n" if seen == last else f"data: {json.dumps(seen)}\n\n"
                last = seen
                await _something(q, seen["chat"])
                try:
                    seen = await run_in_threadpool(_look, key)
                except HTTPException:       # switched off, over, or the agent takes no strangers now
                    yield "event: closed\ndata: {}\n\n"
                    return
        finally:
            event_stream.unsubscribe(*who, q)
            _open[who[1]] -= 1
            if not _open[who[1]]:
                del _open[who[1]]
    return StreamingResponse(lines(), media_type="text/event-stream",
                             headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"})


def _who(key: str) -> tuple[int, int]:
    with cursor() as cur:
        guest = _guest(cur, key)
        return guest["tenant_id"], guest["user_id"]


async def _something(q: asyncio.Queue, chat: str) -> None:
    """Until something happens in this chat, or it is time to ask whether the link still works.
    The stream also carries the agents' states, which are no guest's business."""
    until = time.monotonic() + LOOK_AGAIN_S
    while (left := until - time.monotonic()) > 0:
        try:
            ev = await asyncio.wait_for(q.get(), left)
        except asyncio.TimeoutError:
            return
        if ev is SAID or ev.get("desk") == chat or event_stream.lagged(q):
            return
