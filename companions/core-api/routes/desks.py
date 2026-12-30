"""Studio desks -- a desk is a user-owned CONTAINER of items (chats, documents,
images, ... that the user gathers into one workspace). This is the desk
container CRUD; the polymorphic contents (desk_item) and artifact storage land
in later phases.

  GET    /api/desks              list the caller's own active desks (newest first)
  GET    /api/desks/unread       what is new in each of them since it was last read
  POST   /api/desks              create a desk (owner = caller, tenant = caller)
  PATCH  /api/desks/{id}         rename a desk, open or close its Studio tab, mark it read
  DELETE /api/desks/{id}         delete one of the caller's own desks
  PUT    /api/desks/{id}/ensure  upsert a desk by known UUID (trusted-internal; brin)
  POST   /api/desks/{id}/mentions  @name in a chat: a message on the bus for that agent
  GET    /api/desks/{id}/waiting   colleagues still working on a mention from this chat

The /ensure endpoint is called by brin when a desk turn starts so that
conversations that pre-date the UI desk-create path appear in the listing.
It is trusted-internal only (loopback / docker0) and resolves the owner from
the studio_user body field rather than from the authenticated principal.
"""

import email.utils
import hashlib
import ipaddress
import logging
import os
import re
import shutil
import urllib.parse
import uuid
from datetime import datetime, timedelta
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from fastapi.responses import FileResponse
from pydantic import BaseModel, Field

from psycopg2.extras import Json

import attachment_scan
from auth import DOCKER0_NET, Principal, get_principal
from db import cursor
from events_emit import emit
from lib import turn_failures
from lib.owner_alert import NODE_DOMAIN
from lib.silence import SILENCE, is_silence
from permissions import check_permission, requires

log = logging.getLogger("core-api.desks")

router = APIRouter(prefix="/api/desks", tags=["desks"])


def _trusted_caller(request: Request) -> bool:
    """True when the HTTP caller is on loopback or the docker0 network."""
    client_ip = (request.client.host if request.client else "") or ""
    try:
        ip = ipaddress.ip_address(client_ip)
    except ValueError:
        return False
    return ip.is_loopback or ip in DOCKER0_NET


class DeskCreate(BaseModel):
    title: str = Field(default="Untitled desk", max_length=200)
    agent_slug: str | None = None


def _desk_object(request: Request) -> str:
    """The desk a route acts on, as the object of its permission."""
    return f"desk:{request.path_params['desk_id']}"


def _row(r) -> dict:
    return {
        "id": str(r["id"]),
        "title": r["title"],
        "status": r["status"],
        "metadata": r["metadata"] or {},
        "created_at": r["created_at"],
        "updated_at": r["updated_at"],
        "message_count": (r.get("message_count") or 0),
        "last_message": r.get("last_message"),
        "last_message_at": r.get("last_message_at"),
    }


#: A chat row the person took back is not in the chat: the person's message whose
#: turn was cancelled before the agent read it (the cancelled mark is on the
#: answer row, which says what it answered), and that answer row itself. One
#: fragment for every reader over `m`; list_desks counted taken-back messages
#: while the history hid them (code review, 2026-11-27).
NOT_TAKEN_BACK = (
    " AND COALESCE(m.metadata->>'turn_state', '') <> 'cancelled' "
    " AND NOT (m.channel_type = 'web-chat' AND m.direction = 'inbound' AND EXISTS ("
    "   SELECT 1 FROM sn_core.messages c WHERE c.thread_id = m.thread_id "
    "     AND c.channel_type = 'web-chat' AND c.metadata->>'answering' = m.id::text "
    "     AND c.metadata->>'turn_state' = 'cancelled')) ")


# desks.read is decided on the role axis only. Which desks a caller sees, and
# whose desk a caller may read by id, is each handler's own scope below.
@router.get("")
def list_desks(principal: Principal = Depends(requires("desks.read"))):
    """The caller's own active desks, newest first.

    The counts and the last message read the same rows as the history: the
    chat's person and agent turns on the bus. A count that read other
    rows than the history listed chats as blank that were not, and New chat took
    a chat with messages for a blank one (tester, 2026-10-30)."""
    with cursor() as cur:
        # One pass over the chats' turns on the bus, then a join per desk. The count and the
        # last message used to be three subqueries per desk: 2.5 s for 400 desks, and New chat
        # waits for this list. A message the person took back is not counted.
        cur.execute(
            "WITH msgs AS ( "
            "  SELECT substring(m.thread_id from '^desk:([0-9a-f-]{36})$') AS desk_id, m.tenant_id, "
            "         m.received_at AS created_at, CASE m.direction WHEN 'inbound' THEN 0 ELSE 1 END AS seq, "
            "         m.content "
            "  FROM sn_core.messages m "
            "  WHERE m.channel_type = 'web-chat' AND m.metadata->>'source' = 'web-chat' "
            "    AND m.thread_id LIKE 'desk:%%' " + NOT_TAKEN_BACK + "), "
            "cnt AS (SELECT desk_id, tenant_id, count(*) AS message_count FROM msgs GROUP BY 1, 2), "
            "lastm AS (SELECT DISTINCT ON (desk_id, tenant_id) desk_id, tenant_id, "
            "                 left(content, 200) AS last_message, created_at AS last_message_at "
            "          FROM msgs ORDER BY desk_id, tenant_id, created_at DESC, seq DESC) "
            "SELECT d.id, d.title, d.status, d.metadata, d.created_at, d.updated_at, "
            "  COALESCE(c.message_count, 0) AS message_count, l.last_message, l.last_message_at "
            "FROM sn_core.desks d "
            "LEFT JOIN cnt c ON c.desk_id = d.id::text AND c.tenant_id = d.tenant_id "
            "LEFT JOIN lastm l ON l.desk_id = d.id::text AND l.tenant_id = d.tenant_id "
            "WHERE d.tenant_id = %s AND d.owner_user_id = %s AND d.status = 'active' "
            "ORDER BY d.updated_at DESC",
            (principal.tenant_id, principal.user_id),
        )
        rows = cur.fetchall()
    return {"desks": [_row(r) for r in rows]}


# What a desk shows from others, by time: the same rows as /history (the chat
# agent's answers on the bus, relays routed to the desk, and what an agent wrote
# to it on the bus), less what the Studio never draws: the action-claim guard's
# scaffolding and a deliberate NO_REPLY, bare or relayed. The owner's own turns
# are never new to the owner.
_SHOWN_FROM_OTHERS = (
    "SELECT m.received_at AS ts, m.content AS content, m.sender AS author "
    "  FROM sn_core.messages m "
    "  WHERE m.thread_id = 'desk:' || d.id::text AND m.channel_type = 'web-chat' "
    "    AND m.metadata->>'source' = 'web-chat' AND m.direction = 'outbound' "
    "    AND COALESCE(m.metadata->>'turn_state', '') <> 'cancelled' "
    "    AND NOT m.metadata ? 'report' "
    "    AND m.tenant_id = d.tenant_id "
    "UNION ALL "
    "SELECT msg.received_at, msg.content, "
    "       COALESCE(msg.provenance_chain->>'answered_by', msg.sender) "
    "  FROM sn_core.messages msg "
    "  JOIN sn_core.message_state mst ON mst.message_id = msg.id "
    "  WHERE msg.recipient = 'desk:' || d.id::text AND mst.status = 'processed' "
    "    AND msg.direction = 'inbound' AND msg.channel_type = 'internal' "
    "    AND msg.tenant_id = d.tenant_id "
    "UNION ALL "
    "SELECT msg.received_at, msg.content, msg.sender FROM sn_core.messages msg "
    "  WHERE msg.thread_id = 'desk:' || d.id::text AND msg.direction = 'outbound' "
    "    AND msg.channel_type = 'web-chat' "
    "    AND COALESCE(msg.metadata->>'source', '') <> 'web-chat' "
    "    AND msg.tenant_id = d.tenant_id"
)
#: A colleague's answer relayed into a chat before 1.15.0 began with its
#: name, "Answer from nora: ...". The node now records who answered on the row
#: (provenance answered_by); an old row's line is read here, once, for every
#: reader: the history, the tail, the card, the unread list (code review,
#: 2026-11-27: the pattern stood in six places, four of them in the Studio).
_RELAY_LINE = r"\s*Answer from ([A-Za-z0-9][A-Za-z0-9._-]{0,63}):\s*"
_RELAY_PREFIX = re.compile("^" + _RELAY_LINE)


def relayed(author, text):
    """Who wrote a chat row and its words: an old relay loses its "Answer from
    <name>:" line, and names that colleague when the row has no record of who
    answered (its sender is the system)."""
    m = _RELAY_PREFIX.match(text or "")
    if not m:
        return author, text
    return (m.group(1).lower() if author == "system" else author), text[m.end():]


# An agent's deliberate silence (lib/silence.py) is never drawn, never news. The
# node says so (desk_rows `silent`, the unread count); the Studio read it out of
# a bubble's text, where the copy menu's words hid it and "NO_REPLY" was drawn
# as a message (2026-11-27).
_NOT_DRAWN = (
    "q.content !~ '^\\s*\\[SYSTEM CHECK\\]' "
    "AND q.content !~* '^(" + _RELAY_LINE + ")?" + SILENCE + "$' "
    "AND q.content ~ '\\S'"
)


# Declared before the /{desk_id} routes, so "unread" is never read as an id.
@router.get("/unread")
def desks_unread(principal: Principal = Depends(requires("desks.read"))):
    """For each of the caller's active desks: how many messages from others came
    after metadata.read_upto, and the newest of them (when, and its start).

    A desk with no read_upto has never been read here, and a desk from before
    read tracking would otherwise show its whole history as new: it counts 0
    until it is first read (read_upto is null: the Studio marks it when shown).
    New desks start read (see create and ensure)."""
    with cursor() as cur:
        cur.execute(
            "SELECT d.id, COALESCE(a.n, 0) AS unread, a.last_at, a.last_text, a.last_author, "
            "       d.metadata->>'read_upto' AS read_upto "
            "FROM sn_core.desks d "
            "LEFT JOIN LATERAL ("
            "  SELECT count(*) FILTER (WHERE q.ts > (d.metadata->>'read_upto')::timestamptz) AS n, "
            "         max(q.ts) AS last_at, "
            "         (array_agg(left(q.content, 200) ORDER BY q.ts DESC))[1] AS last_text, "
            "         (array_agg(q.author ORDER BY q.ts DESC))[1] AS last_author "
            f"  FROM ({_SHOWN_FROM_OTHERS}) q WHERE {_NOT_DRAWN}"
            ") a ON true "
            "WHERE d.tenant_id = %s AND d.owner_user_id = %s AND d.status = 'active'",
            (principal.tenant_id, principal.user_id),
        )
        rows = cur.fetchall()
    out = []
    for r in rows:
        author, text = (relayed(r["last_author"], r["last_text"])
                        if r["last_text"] is not None else (None, None))
        out.append({"id": str(r["id"]), "unread": int(r["unread"] or 0),
                    "last_at": r["last_at"], "last_text": text, "last_author": author,
                    "read_upto": r["read_upto"]})
    return {"desks": out}


@router.post("", status_code=201, dependencies=[Depends(requires("desks.create"))])
def create_desk(payload: DeskCreate, principal: Principal = Depends(get_principal)):
    """Create a desk owned by the caller. Title defaults to 'Untitled desk'."""
    title = (payload.title or "").strip() or "Untitled desk"
    with cursor(commit=True) as cur:
        cur.execute(
            "INSERT INTO sn_core.desks (tenant_id, owner_user_id, title, metadata) "
            "VALUES (%s, %s, %s, jsonb_build_object('agent', %s::text, 'read_upto', now())) "
            "RETURNING id, title, status, metadata, created_at, updated_at",
            (principal.tenant_id, principal.user_id, title, payload.agent_slug),
        )
        r = cur.fetchone()
        emit(cur, actor=f"user:{principal.username}", event_type="desk.created",
             entity_type="desk", entity_id=str(r["id"]),
             payload={"title": title, "agent": payload.agent_slug})
    return _row(r)


@router.delete("/{desk_id}", status_code=204, dependencies=[Depends(requires("desks.delete", object=_desk_object))])
def delete_desk(desk_id: str, principal: Principal = Depends(get_principal)):
    """Delete one of the caller's own desks. 404 if it is not theirs."""
    with cursor(commit=True) as cur:
        cur.execute("SELECT 1 FROM sn_core.desks WHERE id = %s AND metadata->>'system' = 'true'", (desk_id,))
        if cur.fetchone():
            raise HTTPException(409, "the System chat cannot be deleted")
        cur.execute(
            "DELETE FROM sn_core.desks "
            "WHERE id = %s AND tenant_id = %s AND owner_user_id = %s",
            (desk_id, principal.tenant_id, principal.user_id),
        )
        if cur.rowcount == 0:
            raise HTTPException(404, f"desk not found: {desk_id}")
        emit(cur, actor=f"user:{principal.username}", event_type="desk.deleted",
             entity_type="desk", entity_id=desk_id)
    # The attachment rows went with the desk (FK ON DELETE CASCADE);
    # the bytes go here, after the commit, so a failed delete never leaves rows
    # pointing at files that were already removed. A directory that will not go
    # is logged: the rows are gone either way, and the orphan is findable.
    try:
        shutil.rmtree(_desk_dir(desk_id))
    except FileNotFoundError:
        pass
    except OSError as e:
        log.warning("desk %s deleted but its attachment directory stayed: %s", desk_id, e)
    return None


class DeskEnsure(BaseModel):
    studio_user: str | None = None   # who writes: handle / email / 'owner'
    agent_slug: str | None = None    # agent that served this desk
    title: str | None = None         # first message or hint; defaults to 'Untitled chat'


@router.put("/{desk_id}/ensure", status_code=200, dependencies=[Depends(requires("desks.create"))])
def ensure_desk(desk_id: str, payload: DeskEnsure, request: Request):
    """Upsert a desk row by its known UUID.

    Called by brin at desk-turn start so conversations that pre-date the UI
    desk-create path appear in the chat listing. Trusted-internal only
    (loopback / docker0 network). The chat belongs to payload.studio_user.

    Returns {created: bool, desk: <desk row>, trust: full|standard|minimal}, or
    {admitted: false} when the node does not know the writer, or the agent takes no
    strangers and a guest is writing.
    """
    if not _trusted_caller(request):
        raise HTTPException(403, "ensure is an internal endpoint")

    title = (payload.title or "").strip() or "Untitled chat"
    agent = (payload.agent_slug or "").strip() or None
    ident = (payload.studio_user or "").strip()

    with cursor(commit=True) as cur:
        # Resolve the writer by handle or email.
        cur.execute(
            "SELECT u.id, COALESCE(u.tenant_id, 1) AS tenant_id "
            "FROM sn_config.users u "
            "WHERE u.active AND u.archived_at IS NULL "
            "  AND (u.handle = %s OR u.email = %s "
            "       OR (u.role = 'super-admin' AND %s = 'owner')) "
            "ORDER BY u.id LIMIT 1",
            (ident.lower(), ident, ident),
        )
        user_row = cur.fetchone()
        # A name nobody has, or none at all, is refused: it was taken for the owner's
        # before, and the chat became the owner's.
        if user_row is None:
            emit(cur, actor="component:brin", event_type="message.blocked", entity_type="desk", entity_id=desk_id,
                 payload={"from": ident, "to": agent, "channel": "web-chat", "reason": "unknown writer"})
            return {"created": False, "admitted": False, "reason": "unknown_writer"}
        writer = user_row["id"]
        # The same door as mail's: a guest does not wake an agent that takes no strangers.
        cur.execute("SELECT 1 FROM sn_config.agents WHERE slug = %s AND NOT accepts_strangers "
                    "AND sn_core.role_trust(%s) = 'minimal'", (agent, writer))
        if cur.fetchone():
            emit(cur, actor=f"user:{ident}", event_type="message.blocked", entity_type="desk", entity_id=desk_id,
                 payload={"from": ident, "to": agent, "channel": "web-chat",
                          "reason": f"agent {agent} does not accept strangers"})
            return {"created": False, "admitted": False}
        owner_id = user_row["id"]
        tenant_id = user_row["tenant_id"]

        cur.execute(
            "INSERT INTO sn_core.desks (id, tenant_id, owner_user_id, title, metadata) "
            "VALUES (%s::uuid, %s, %s, %s, "
            "        CASE WHEN %s IS NOT NULL THEN jsonb_build_object('agent', %s) "
            "             ELSE '{}'::jsonb END || jsonb_build_object('read_upto', now())) "
            "ON CONFLICT (id) DO NOTHING "
            "RETURNING id, title, status, metadata, created_at, updated_at",
            (desk_id, tenant_id, owner_id, title, agent, agent),
        )
        r = cur.fetchone()
        if r is not None:
            # Newly inserted row.
            emit(cur, actor=f"user:{ident}", event_type="desk.created",
                 entity_type="desk", entity_id=desk_id,
                 payload={"title": title, "agent": agent, "via": "ensure"})
            log.info("desk.created (ensure): id=%s agent=%s user=%s", desk_id, agent, ident)
            return {"created": True, "desk": _row(r), "trust": _desk_trust(cur, desk_id, writer)}

        # Row already existed; fetch it for the caller.
        cur.execute(
            "SELECT id, title, status, metadata, created_at, updated_at "
            "FROM sn_core.desks WHERE id = %s::uuid",
            (desk_id,),
        )
        existing = cur.fetchone()
        if existing is None:
            raise HTTPException(500, f"desk {desk_id} vanished between insert and select")
        trust = _desk_trust(cur, desk_id, writer)
    return {"created": False, "desk": _row(existing), "trust": trust}


def _desk_trust(cur, desk_id: str, writer) -> str:
    """The lower of the two: an administrator writing in a guest's chat has the
    guest's words in the same turn."""
    cur.execute("SELECT sn_core.lower_trust(sn_core.role_trust(%s), "
                "       sn_core.role_trust(d.owner_user_id)) AS trust "
                "FROM sn_core.desks d WHERE d.id = %s::uuid", (writer, desk_id))
    return cur.fetchone()["trust"]


# A bus row that is the agent's answer to a reminder coming due: it replies to
# the reminder's message, itself or through the system relay that carried it
# into the chat. The chat marks it, so a reminder does not read as a stray text.
_ANSWERS_A_REMINDER = (
    "(msg.metadata->>'source' = 'reminder' OR "   # the reminder itself, written by the clock
    "EXISTS (SELECT 1 FROM sn_core.messages ans "
    "  JOIN sn_core.messages due ON due.id::text = ans.metadata->>'reply_to_message_id' "
    "  WHERE ans.id::text IN (msg.id::text, msg.metadata->>'relay_of') "
    "    AND due.metadata->>'source' = 'reminder')) AS reminder"
)


@router.get("/{desk_id}/history", dependencies=[Depends(requires("desks.read"))])
def desk_history(desk_id: str, principal: Principal = Depends(get_principal),
                 after: Annotated[datetime | None, Query()] = None):
    """Conversation history for a desk, oldest first, read from the bus
    (sn_core.messages) alone. Tenant-scoped. Empty list if the desk never chatted.

    One stream: every chat turn is on the bus since step
    1, so the chat is not glued from the gateway transcript (the model's working
    memory) and the bus any more. What the Studio shows is what the node holds,
    and the same rows are what agents are shown.

    `after` (a created_at the page already has) returns only what came later,
    so a page told by the live stream that its chat changed reads the new
    messages, not the whole chat again."""
    manager = check_permission(principal, "limits.write").allowed
    with cursor() as cur:
        cur.execute("SELECT debug FROM sn_config.node_control WHERE id = true")
        node = cur.fetchone()
        return {"desk_id": desk_id, "messages": desk_rows(
            cur, desk_id, principal.tenant_id, after, manager=manager, debug=bool(node and node["debug"]))}


def _read_by(message_id: str) -> str:
    """Who was given the person's message `message_id` (an SQL column) and
    when: [{"agent", "at"}], recorded once at the moment (lib/chat_reads.py)."""
    return ("(SELECT COALESCE(jsonb_agg(jsonb_build_object('agent', r.agent, 'at', r.read_at) "
            "ORDER BY r.agent), '[]'::jsonb) FROM sn_core.message_reads r "
            f"WHERE r.message_id = {message_id})")


#: A chat row from before 1.15.0 and its transcript twin (the same message
#: in the agent's session) were written apart: the twin is the one this close
#: in time whose text starts the same, this many characters of it.
_TWIN_WINDOW = "10 minutes"
_TWIN_CHARS = 40


def desk_rows(cur, desk_id: str, tenant_id, after=None, manager=False, debug=False) -> list[dict]:
    """The chat's rows as desk_history returns them, read on the caller's
    connection: a caller inside a transaction sees what it has just written
    (the @call that asks for the card), and nobody has to invent a principal
    to read a chat it already holds (code review, 2026-11-27)."""

    conv = f"desk:{desk_id}"
    conv_suffix = f"%:{conv}"
    # Four kinds of row, all on sn_core.messages:
    #  (1) the person's messages and the chat agent's answers (channel web-chat,
    #      source web-chat): the person's row is written when it is sent, the
    #      answer when the turn ends. A message the person took back
    #      while it waited ("cancelled") is not shown, nor its end. message_id is
    #      the bus id. An answer's tools and stop mark are on its row; for
    #      answers written before 1.15.0, from the transcript row of the same
    #      answer.
    #  (2) proactive relays: a colleague's answer routed back to this desk as an
    #      internal message (recipient = desk:<id>), reminders, system lines.
    #  (3) what the agent wrote TO this desk on the bus instead of in a turn: an
    #      inbox_reply to a web-chat message, or anything else it originated
    #      while nobody was mid-sentence (source is not web-chat).
    #  (4) a reply the person sent to ONE colleague in this chat (POST /mentions
    #      with direct): its bus row is the person's turn.
    #  An agent's mail to a colleague from a turn in this chat is its @call in
    #  the chat (a row of kind 2, routes/messages.py _speaks_in_chat).
    cur.execute(
        "SELECT role, content, ts, partial, message_id, reminder, tools, from_system, author, kind, read_by, client_turn_id, report, failure, trouble, checking FROM ("
        "  SELECT CASE m.direction WHEN 'inbound' THEN 'user' ELSE 'assistant' END AS role, "
        "         m.content AS content, m.id AS message_id, "
        "         COALESCE(tw.created_at, m.received_at) AS ts, "
        "         CASE m.direction WHEN 'inbound' THEN 0 ELSE 1 END AS seq, "
        "         (COALESCE(m.metadata->>'turn_state', '') = 'stopped' "
        "          OR COALESCE(tw.is_partial, false)) AS partial, false AS reminder, "
        "         CASE WHEN m.metadata ? 'tools' THEN m.metadata->'tools' ELSE tw.tool_calls END AS tools, "
        "         false AS from_system, "
        "         CASE m.direction WHEN 'inbound' THEN 'person' ELSE m.sender END AS author, "
        "         'turn' AS kind, "
        #  Read, as in a messenger: the agents that were given this
        #  message of the person's and when, as recorded at the moment of
        #  handing (sn_core.message_reads, lib/chat_reads.py).
        "         CASE WHEN m.direction = 'inbound' THEN " + _read_by("m.id") + " END AS read_by, "
        "         m.metadata->>'client_turn_id' AS client_turn_id, m.metadata ? 'report' AS report, "
        #  a row from before the codes has none: it is a failure all the same
        "         CASE WHEN m.metadata->>'turn_state' = 'errored' "
        "              THEN COALESCE(m.metadata->'failure', '{}'::jsonb) END AS failure, "
        "         m.metadata->>'trouble' AS trouble, false AS checking "
        "  FROM sn_core.messages m "
        #  A row written before 1.15.0 is completed by its transcript twin,
        #  the same message in the agent's session: an answer had no tools on
        #  its row (and a backfilled one no reliable turn_state), and the
        #  person's row was written with the answer, at the answer's time, so
        #  a message sent while the agent worked sorted after that answer.
        #  The twin has the real time. A row recorded when sent (at_send)
        #  or backfilled with its time keeps its own.
        "  LEFT JOIN LATERAL ("
        "    SELECT t.tool_calls, t.is_partial, t.created_at FROM sn_core.ai_session_messages t "
        "    JOIN sn_core.ai_sessions ts ON ts.id = t.session_id "
        "    WHERE ((m.direction = 'outbound' AND NOT (m.metadata ? 'tools') AND t.role = 'assistant') "
        "        OR (m.direction = 'inbound' AND NOT (m.metadata ? 'at_send') "
        "            AND NOT (m.metadata ? 'backfilled') AND t.role = 'user')) "
        "      AND (ts.metadata->>'conversation' = %(conv)s "
        "           OR ts.metadata->>'conversation' LIKE %(conv_suffix)s) "
        "      AND t.created_at BETWEEN m.received_at - %(twin_window)s::interval "
        "                           AND m.received_at + %(twin_window)s::interval "
        "      AND left(t.content, %(twin_chars)s) = left(m.content, %(twin_chars)s) "
        "    ORDER BY abs(extract(epoch FROM t.created_at - m.received_at)) LIMIT 1) tw ON true "
        #  `after` first, on each source (D8): a row's time is its own, or its
        #  twin's within the twin window; the cut below is the exact one.
        "  WHERE m.thread_id = %(conv)s AND m.channel_type = 'web-chat' "
        #  the delivery guard's "not delivered" is gone once a real end came
        "    AND NOT (m.metadata ? 'not_delivered' AND EXISTS (SELECT 1 FROM sn_core.messages o "
        "      WHERE o.channel_type = 'web-chat' AND o.direction = 'outbound' AND o.id <> m.id "
        "        AND o.metadata->>'answering' = m.metadata->>'answering')) "
        "    AND (%(after)s::timestamptz IS NULL OR m.received_at > %(after)s::timestamptz - %(twin_window)s::interval) "
        "    AND m.metadata->>'source' = 'web-chat' "
        "    AND m.tenant_id = %(tenant)s " + NOT_TAKEN_BACK + ""
        "  UNION ALL "
        "  SELECT 'assistant' AS role, msg.content AS content, NULL::bigint AS message_id, "
        "         msg.received_at AS ts, 2147483647 AS seq, false AS partial, " + _ANSWERS_A_REMINDER + ", "
        #  a reminder's own line is the system's; a relay is an agent's answer
        "         NULL::jsonb AS tools, msg.metadata->>'source' IN ('reminder', 'system-chat') AS from_system, "
        #  who answered, as the relay recorded it (never the text's own claim)
        "         COALESCE(msg.provenance_chain->>'answered_by', msg.sender) AS author, "
        "         'relay' AS kind, NULL::jsonb AS read_by, NULL AS client_turn_id, false AS report, NULL::jsonb AS failure, NULL AS trouble , "
        "         COALESCE(msg.metadata->>'still_working' = 'true', false) AS checking "
        "  FROM sn_core.messages msg "
        "  JOIN sn_core.message_state mst ON mst.message_id = msg.id "
        "  WHERE msg.recipient = %(conv)s "
        "    AND (%(after)s::timestamptz IS NULL OR msg.received_at > %(after)s::timestamptz) "
        #  only what the delivery layer passed. A row in 'new' is
        #  intent not yet decided; 'blocked' was refused and never shows.
        "    AND mst.status = 'processed' "
        "    AND msg.direction = 'inbound' "
        "    AND msg.channel_type = 'internal' "
        "    AND msg.tenant_id = %(tenant)s "
        "  UNION ALL "
        "  SELECT 'assistant' AS role, msg.content AS content, NULL::bigint AS message_id, "
        "         msg.received_at AS ts, 2147483647 AS seq, false AS partial, " + _ANSWERS_A_REMINDER + ", "
        "         NULL::jsonb AS tools, false AS from_system, msg.sender AS author, 'bus' AS kind, "
        "         NULL::jsonb AS read_by, NULL AS client_turn_id, false AS report, NULL::jsonb AS failure, NULL AS trouble, false AS checking "
        "  FROM sn_core.messages msg "
        "  WHERE msg.thread_id = %(conv)s "
        "    AND (%(after)s::timestamptz IS NULL OR msg.received_at > %(after)s::timestamptz) "
        "    AND msg.direction = 'outbound' "
        "    AND msg.channel_type = 'web-chat' "
        "    AND COALESCE(msg.metadata->>'source', '') <> 'web-chat' "
        "    AND msg.tenant_id = %(tenant)s "
        "  UNION ALL "
        #  its bus id is the message's id: the reads of every colleague it was
        #  sent to are recorded on it, and the Studio finds its bubble by it
        "  SELECT 'user' AS role, msg.metadata->>'text' AS content, msg.id AS message_id, "
        "         msg.received_at AS ts, 0 AS seq, false AS partial, false AS reminder, NULL::jsonb AS tools, false AS from_system, "
        "         'person' AS author, 'direct' AS kind, "
        "         " + _read_by("msg.id") + " AS read_by, msg.metadata->>'client_turn_id' AS client_turn_id, false AS report, NULL::jsonb AS failure, NULL AS trouble, false AS checking "
        "  FROM sn_core.messages msg "
        "  WHERE msg.metadata->>'kind' = 'chat' "
        "    AND msg.metadata->>'direct' = 'true' "
        "    AND msg.metadata->>'text' IS NOT NULL "
        "    AND msg.metadata->'origin'->>'conversation' = %(conv)s "
        "    AND (%(after)s::timestamptz IS NULL OR msg.received_at > %(after)s::timestamptz) "
        "    AND msg.tenant_id = %(tenant)s "
        ") q "
        "WHERE %(after)s::timestamptz IS NULL OR ts > %(after)s::timestamptz "
        "ORDER BY ts ASC, seq ASC, message_id ASC NULLS LAST",
        {"conv": conv, "conv_suffix": conv_suffix, "desk": desk_id, "tenant": tenant_id,
         "after": after, "twin_window": _TWIN_WINDOW, "twin_chars": _TWIN_CHARS},
    )
    rows = cur.fetchall()
    out = []
    for r in rows:
        content = r["content"] or ""
        # Internal scaffolding -- the action-claim guard re-prompt and its echo
        # are bus mechanics, never meant for the person in the chat.
        if content.startswith("[SYSTEM CHECK]"):
            continue
        if content.startswith("[MEMORY CONTEXT]"):
            # legacy: older turns concatenated a memory block before the message
            sep = content.rfind("\n\n")
            content = content[sep + 2:] if sep != -1 else content
        author = r["author"]
        if r["kind"] == "relay":
            author, content = relayed(author, content)
        item = {"role": r["role"], "content": content, "created_at": r["ts"],
                "author": author, "kind": r["kind"]}
        if r.get("read_by") is not None:
            # read_by stays the list of names; read_at says when each was given it
            item["read_by"] = [x["agent"] for x in r["read_by"]]
            item["read_at"] = {x["agent"]: x["at"] for x in r["read_by"]}
        if r.get("message_id") is not None:
            item["message_id"] = r["message_id"]
        if r.get("client_turn_id"):
            # the Studio's own id of a message it sent: its bubble is found by it
            item["client_turn_id"] = r["client_turn_id"]
        # A reply cut short by Stop: the Studio marks it, after a reload too.
        if r["partial"]:
            item["stopped"] = True
        if r["failure"] is not None and not r["report"]:
            item["failure"] = turn_failures.shown(r["failure"], manager=manager)
            item["content"] = content = item["failure"]["text"]
        # why, in debug mode and to a node manager only
        why = (r["failure"] or {}).get("reason"), r["trouble"]
        if debug and manager and any(why):
            item["debug"] = "; ".join(x for x in why if x)
        if r["role"] == "assistant" and not r["partial"] and (r["report"] or is_silence(content)):
            item["silent"] = True
        if r["reminder"]:
            item["reminder"] = True
        if r["from_system"]:
            item["system"] = True
        if r["checking"]:       # not words of the agent's: a page shows it as a state
            item["checking"] = True
        # The tools the agent really called this turn, by name; the chat words them
        # from the tools registry. What it did, next to what it said.
        if r["role"] == "assistant" and isinstance(r["tools"], list):
            # names on the bus row; {"name": ...} dicts from a transcript row
            names = [t if isinstance(t, str) else t.get("name") for t in r["tools"]
                     if isinstance(t, str) or (isinstance(t, dict) and t.get("name"))]
            if names:
                item["tools"] = names
        out.append(item)
    return out


#: How much of a chat's backlog one turn carries: the
#: newest rows, up to this many and this many characters. The rest is counted.
_TAIL_ROWS = 10
_TAIL_CHARS = 8000
#: How a turn ends when its model never read what it was given (the turn states
#: of routes/messages.py): taken back while queued, or died.
_TURN_NEVER_SEEN = ("cancelled", "errored")


def _person_of(login):
    """The chat's person as the agents in it are told: the desk owner's login."""
    return login or "the person"


def chat_tail(desk_id: str, agent: str) -> dict:
    """What arrived in the chat since `agent` last saw it, not as its own turn.

    The agent's mark is the seen_up_to of the latest person message given to it
    in this chat (written when the turn was sent); without one, its last answer.
    Rows after it are the chat's own (desk_history), less what reached the agent
    as a turn: the person's messages to it and its answers. Each keeps the sender
    the node recorded. `upto` is the newest row the chat had, seen or skipped:
    the mark the next message is given."""
    conv = f"desk:{desk_id}"
    with cursor() as cur:
        cur.execute(
            "SELECT d.tenant_id, d.owner_user_id, u.email AS owner_login FROM sn_core.desks d "
            "LEFT JOIN sn_config.users u ON u.id = d.owner_user_id WHERE d.id = %s::uuid",
            (desk_id,))
        d = cur.fetchone()
        if d is None:
            return {"rows": [], "omitted": 0, "upto": None}
        # Only a turn the model ran moves the mark: a message taken back, or
        # one whose turn died, never showed its tail, and showing it again is
        # harmless where losing it is not (code review, 2026-11-27).
        cur.execute(
            "SELECT max((m.metadata->>'seen_up_to')::timestamptz) AS mark FROM sn_core.messages m "
            "WHERE m.thread_id = %s AND m.channel_type = 'web-chat' AND m.direction = 'inbound' "
            "  AND m.recipient = %s AND m.metadata ? 'seen_up_to' "
            "  AND NOT EXISTS (SELECT 1 FROM sn_core.messages a WHERE a.thread_id = m.thread_id "
            "                    AND a.channel_type = 'web-chat' "
            "                    AND a.metadata->>'answering' = m.id::text "
            "                    AND a.metadata->>'turn_state' IN %s)",
            (conv, agent, _TURN_NEVER_SEEN))
        mark = cur.fetchone()["mark"]
        if mark is None:
            cur.execute(
                "SELECT max(received_at) AS mark FROM sn_core.messages "
                "WHERE thread_id = %s AND channel_type = 'web-chat' AND direction = 'outbound' "
                "  AND sender = %s AND metadata->>'source' = 'web-chat'", (conv, agent))
            mark = cur.fetchone()["mark"]
        rows = desk_rows(cur, desk_id, d["tenant_id"], after=mark)
    upto = max((r["created_at"] for r in rows), default=mark)
    news = [r for r in rows
            if not (r.get("kind") == "turn" and (r["role"] == "user" or r.get("author") == agent))]
    person = _person_of(d["owner_login"])
    picked, size = [], 0
    for r in reversed(news):
        text = r["content"] or ""
        if len(picked) >= _TAIL_ROWS or (picked and size + len(text) > _TAIL_CHARS):
            break
        author = r.get("author") or "system"
        picked.append({"author": person if author == "person" else author, "content": text,
                       "created_at": r["created_at"], "kind": r.get("kind"),
                       "system": bool(r.get("system"))})
        size += len(text)
    picked.reverse()
    as_text = lambda t: t.isoformat() if hasattr(t, "isoformat") else t
    for p in picked:
        p["created_at"] = as_text(p["created_at"])
    return {"rows": picked, "omitted": len(news) - len(picked), "upto": as_text(upto)}


def chat_so_far(cur, desk_id: str) -> list[dict]:
    """The last lines of the chat, for the wake in which its agent goes on after a
    colleague's answer by mail. That wake is a context of its own: with the letter
    alone the agent asked its colleague what the person wanted (a demo with
    a small model, 2026-12-24)."""
    cur.execute("SELECT d.tenant_id, u.email AS owner_login FROM sn_core.desks d "
                "LEFT JOIN sn_config.users u ON u.id = d.owner_user_id WHERE d.id::text = %s", (desk_id,))
    d = cur.fetchone()
    if d is None:
        return []
    picked, size = [], 0
    for r in reversed(desk_rows(cur, desk_id, d["tenant_id"])):
        if r.get("silent"):
            continue
        text = r["content"] or ""
        if len(picked) >= _TAIL_ROWS or (picked and size + len(text) > _TAIL_CHARS):
            break
        author = r.get("author") or "system"
        picked.append({"author": _person_of(d["owner_login"]) if author == "person" else author, "content": text})
        size += len(text)
    return picked[::-1]


#: How many of an agent's latest questions its turn in the chat is told about.
_QUESTIONS = 10


def questions_asked(desk_id: str, agent: str) -> list[dict]:
    """The agent's latest questions to colleagues from this chat and how each stands now, oldest
    first. The answer is given to a wake of its own, so the chat's session remembers every question
    as sent and never as answered. Whom, when and the state only: what a colleague wrote may be in
    confidence and does not come into the chat. A question waits until its answer was handed to the
    agent, as in sn_core.waits."""
    with cursor() as cur:
        cur.execute(
            "SELECT m.recipient AS to, m.received_at AS asked_at, CASE "
            "  WHEN r.unread OR (s.status IN ('new', 'routed', 'awaiting_reply') "
            "    AND NOT s.tags && ARRAY['held-recipient-stopped', 'unhandled']) THEN 'waiting' "
            "  WHEN r.unread IS NULL THEN 'closed without an answer' ELSE 'answered' END AS state "
            "FROM sn_core.messages m JOIN sn_core.message_state s ON s.message_id = m.id "
            "LEFT JOIN LATERAL (SELECT bool_or(rs.status = 'new' AND rs.handed_at IS NULL) AS unread "
            "  FROM sn_core.messages a JOIN sn_core.message_state rs ON rs.message_id = a.id "
            "  WHERE a.metadata->>'reply_to_message_id' = m.id::text AND a.direction = 'inbound') r ON true "
            "WHERE m.conversation = %s AND m.sender = %s AND m.channel_type = 'internal' "
            "  AND m.metadata->>'needs_reply' = 'true' ORDER BY m.id DESC LIMIT %s",
            (f"desk:{desk_id}", agent, _QUESTIONS))
        rows = cur.fetchall()
    return [{"to": r["to"], "asked_at": r["asked_at"].isoformat(), "state": r["state"]} for r in reversed(rows)]


@router.get("/{desk_id}/tail", dependencies=[Depends(requires("internal.desks.tail.read"))])
def desk_tail(desk_id: str, agent: Annotated[str, Query(min_length=1, max_length=64)]):
    """The chat's tail for its agent's next turn (chat_tail), and how the agent's own
    questions stand (questions_asked). A node service call: brin folds both into the
    turn; no person or agent holds it."""
    desk, slug = _as_uuid(desk_id, "desk"), agent.strip().lower()
    return {**chat_tail(desk, slug), "questions": questions_asked(desk, slug)}


class DeskMention(BaseModel):
    agent: str = Field(min_length=1, max_length=64)
    content: str = Field(min_length=1, max_length=20000)
    typed: str | None = Field(default=None, max_length=80)
    # Sent to the named colleagues ONLY: a reply to one of that agent's messages,
    # or a message that starts with @colleague. The chat's own agent never
    # receives it, and the chat shows it as the person's turn from this row
    # (desk_history), since no gateway turn carries it.
    direct: bool = False
    # Whether this row is that turn. One message to several colleagues is one
    # turn: the Studio marks the first row only (turn=false on the others).
    # Default: the same as direct.
    turn: bool | None = None
    # The Studio's id of the message, on the row that is its turn: the page
    # finds its bubble by it before it knows the row's id (read receipts).
    client_turn_id: str | None = Field(default=None, max_length=128)


#: Turns of the chat a mention carries, and how much of each.
_CARD_TURNS = 6
_CARD_TURN_CHARS = 300


# How agents ask each other from a chat (owner's decision, 2026-12-23): by internal
# mail, which the people in the chat do not see. @name brings a colleague into the
# chat, where everybody reads both: with a supervisor's permission.
AT_RULE = ("To ask a colleague something, use send_message: it is internal mail, nobody in "
           "this chat sees the question or the answer, and the answer wakes you to go on here. "
           "The person who waits is told that you are checking. "
           "Never write to a colleague in the text of the chat. @ and a name brings that "
           "colleague into this chat, where everyone sees all you both write: only when your "
           "supervisor or the owner of this node allowed it, for example to settle a conflict.")


def _shown(turns):
    """The turns of the chat a call's card shows: its latest _CARD_TURNS."""
    return turns[-_CARD_TURNS:]


def _card_carried(turns) -> list[int]:
    """The person's messages a card made of `turns` shows, by bus id: the
    colleague that takes the call has read them (lib/chat_reads.py). Kept with
    the call when it is written, so "read" is never worked out again from a
    copy of the card's rule."""
    return [int(t["message_id"]) for t in _shown(turns)
            if t.get("role") == "user" and t.get("message_id") is not None]


def _chat_card(desk, person, mentioned, turns):
    """What a mentioned colleague needs to know about the chat it was called
    into: who is in it, how long it is, and its latest turns. Carried in the
    mention itself, as the chat stood when the person wrote: given only the
    message, "@otto what do you think?" told the colleague nothing, and it had to
    guess whether to read the history."""
    chat_agent = desk["agent"] or "no agent"
    people = [person, chat_agent]
    lines = []
    for t in turns:
        if t.get("silent"):
            continue
        # who wrote it, as the node recorded it (desk_rows)
        author = t.get("author")
        who = person if t.get("role") == "user" or author == "person" else (author or chat_agent)
        if who not in people:
            people.append(who)
        lines.append((who, t.get("content") or ""))
    if mentioned not in people:
        people.append(mentioned)
    when = ""
    if turns:
        first, last = turns[0].get("created_at"), turns[-1].get("created_at")
        fmt = lambda x: x.strftime("%Y-%m-%d %H:%M") if hasattr(x, "strftime") else str(x)[:16]
        when = ", from %s to %s UTC" % (fmt(first), fmt(last))
    out = ["The chat \"%s\": %s's chat with %s." % ((desk["title"] or "untitled").strip(), person, chat_agent),
           "In it: %s." % ", ".join(people),
           "%d messages%s." % (len(turns), when)]
    if lines:
        out.append("Its latest turns, oldest first:")
        for who, content in _shown(lines):
            one = " ".join(content.split())
            if len(one) > _CARD_TURN_CHARS:
                one = one[:_CARD_TURN_CHARS] + "..."
            out.append("  %s: %s" % (who, one))
    return "\n".join(out)


# @name in a chat message, by the planner's rules (tracking mentions.py, the
# Studio's mentionCandidates): `@` not glued to a word, outside fenced code,
# quoted lines and inline code; five names at most.
_MENTION_RE = re.compile(r"(?<![\w@./-])@([A-Za-z0-9][A-Za-z0-9._-]{0,63})")
_MENTION_MAX = 5


def mention_names(text: str) -> list[str]:
    names, fenced = [], False
    for line in str(text or "").split("\n"):
        s = line.lstrip()
        if s.startswith("```") or s.startswith("~~~"):
            fenced = not fenced
            continue
        if fenced or s.startswith(">"):
            continue
        for m in _MENTION_RE.finditer(re.sub(r"`[^`]*`", "", line)):
            name = m.group(1).rstrip(".").lower()
            if name and name not in names:
                names.append(name)
    return names


def _edge_used(cur, conv: str, caller: str, called: str) -> bool:
    """True when `caller` already called `called` in this chat since the
    person last wrote there. Each direction wakes once
    per person message; a chain ends on an answer that calls nobody new."""
    cur.execute(
        "SELECT 1 FROM sn_core.messages m "
        "WHERE m.metadata->>'kind' = 'chat' AND m.metadata->>'reason' = 'mentioned' "
        "  AND m.metadata->'origin'->>'conversation' = %(conv)s "
        "  AND m.sender = %(caller)s AND m.recipient = %(called)s "
        "  AND NOT (m.metadata ? 'suppressed') "
        "  AND m.received_at > COALESCE(("
        "    SELECT max(p.received_at) FROM sn_core.messages p "
        "    WHERE (p.thread_id = %(conv)s AND p.channel_type = 'web-chat' AND p.direction = 'inbound') "
        "       OR (p.metadata->>'kind' = 'chat' AND p.metadata->>'reason' = 'mentioned' "
        "           AND p.metadata->'origin'->>'conversation' = %(conv)s "
        "           AND NOT (p.metadata ? 'by_agent'))), '-infinity'::timestamptz) "
        "LIMIT 1",
        {"conv": conv, "caller": caller, "called": called})
    return cur.fetchone() is not None


def _write_chat_call(cur, d, sender: str, agent: str, said: str, card: str, *,
                     typed: str, studio_user, source: str, by_agent: bool,
                     direct: bool = False, turn_text=None, suppressed: bool = False,
                     carried=(), client_turn_id=None, actor: str) -> int:
    """One @call in a chat on the bus: a row from `sender` to `agent` with the
    chat card, answered with inbox_reply and relayed back into the chat. The
    person's @name (mention_in_desk) and an agent's (mention_from_chat) are the
    same call and are written here, once (code review, 2026-11-27). A call the
    once-per-direction rule settles is written too, closed, and wakes nobody."""
    conv = f"desk:{d['id']}"
    head = ("%s wrote to you (%s) in the Studio chat \"%s\" (%s, the chat of %s). "
            "It was sent to you only; the chat's agent did not receive it. ") if direct else (
            "%s mentioned you (%s) in the Studio chat \"%s\" (%s, the chat of %s). ")
    body = (head + "Their message:\n\n%s\n\n%s\n\n"
            "If you need more of the conversation than this, call chat_history with this "
            "message's id: it returns the latest turns of that chat, and before=<index> "
            "gives older ones. Answer with inbox_reply on this message; the node posts "
            "your answer into that chat. Do not write into the chat any other way. "
            + AT_RULE) % (sender, typed, (d["title"] or "untitled").strip(), conv,
                          d["agent"] or "no agent", (said or "").strip(), card)
    meta = {"kind": "chat", "reason": "mentioned", "source": source,
            "desk_id": str(d["id"]), "desk_agent": d["agent"], "studio_user": studio_user,
            "typed": typed, "direct": direct,
            "origin": {"channel": "internal", "conversation": conv}}
    if by_agent:
        meta["by_agent"] = True
    if turn_text is not None:
        meta["text"] = turn_text
        if client_turn_id:
            meta["client_turn_id"] = client_turn_id
    # the person's messages its card shows (_card_carried): read when taken
    meta["carried"] = list(carried)
    if suppressed:
        meta["suppressed"] = "edge"
    ext = email.utils.make_msgid(domain=NODE_DOMAIN)
    cur.execute(
        "INSERT INTO sn_core.messages "
        "  (channel_type, channel_id, external_id, thread_id, direction, sender, "
        "   recipient, content, content_type, metadata, tenant_id) "
        "VALUES ('internal', %s, %s, %s, 'inbound', %s, %s, %s, 'text/plain', %s, %s) "
        "RETURNING id",
        (sender, ext, ext, sender, agent, body, Json(meta), d["tenant_id"]))
    mid = cur.fetchone()["id"]
    if suppressed:
        cur.execute("UPDATE sn_core.message_state SET status = 'processed', processed_at = now(), "
                    "updated_at = now() WHERE message_id = %s", (mid,))
    else:
        emit(cur, actor=actor, event_type="message.inbound", entity_type="message",
             entity_id=str(mid),
             payload={"from": sender, "to": agent, "channel": "internal", "kind": "chat",
                      "reason": "mentioned", "desk": conv, "direct": direct,
                      **({"by_agent": True} if by_agent else {}),
                      "preview": (said or "").strip()[:120]})
    return mid


def mention_from_chat(cur, desk_id: str, author: str, text: str, *,
                      turn_agent: str | None = None, skip=()) -> list[dict]:
    """@name in a message in a chat calls that agent there: one call
    per named agent, from `author` (_write_chat_call). What calls is what the
    chat shows: the @names in the message, the person's and an agent's alike.

    turn_agent set: the person's message (`author` is their login), given to
    that agent as its turn. That agent has it already and is not called. The
    person's message is where the once-per-direction count starts, so its
    calls all wake. The Studio used to make these calls itself, and the turn's
    agent, told only the text, called the same colleague again (2026-11-27).

    An agent's message: a direction already used since the person last wrote
    is written too, settled at once, and wakes nobody.

    Returns one {"id", "agent", "woken"} per agent called, so a caller can say
    what happened; a name that is no agent here is not in it."""
    person = turn_agent is not None
    has_it = (turn_agent if person else author) or ""
    # skip: who this message already wakes another way (an answer wakes its asker)
    out = {has_it.lower(), *(str(s).lower() for s in skip or ())}
    names = [n for n in mention_names(text) if n not in out][:_MENTION_MAX]
    if not names:
        return []
    cur.execute("SET LOCAL search_path TO sn_core, sn_config, public")
    cur.execute(
        "SELECT d.id, d.tenant_id, d.owner_user_id, d.title, d.metadata->>'agent' AS agent, "
        "       u.email AS owner_login, u.role AS owner_role "
        "FROM sn_core.desks d LEFT JOIN sn_config.users u ON u.id = d.owner_user_id "
        "WHERE d.id = %s::uuid", (desk_id,))
    d = cur.fetchone()
    # In a guest's chat a name calls nobody, the guest's or the agent's, who may only be
    # repeating it. The agent asks its colleagues by internal mail.
    if d is None or d["owner_role"] == "guest":
        return []
    conv = f"desk:{desk_id}"
    who = _person_of(d["owner_login"])
    out = []
    for name in names:
        agent = _active_agent(cur, name, d["tenant_id"])
        if agent is None:
            continue
        suppressed = not person and _edge_used(cur, conv, author, agent)
        turns = desk_rows(cur, desk_id, d["tenant_id"])
        card = _chat_card(d, who, agent, turns)
        mid = _write_chat_call(
            cur, d, author, agent, text, card, typed="@" + agent,
            studio_user=author if person else d["owner_login"],
            source="studio-chat" if person else "chat-agent", by_agent=not person,
            suppressed=suppressed, carried=_card_carried(turns),
            actor=f"user:{author}" if person else f"agent:{author}")
        out.append({"id": mid, "agent": agent, "woken": not suppressed})
    return out


def _active_agent(cur, name: str, tenant_id) -> str | None:
    """The slug of the enabled, unarchived agent called `name` here, or None."""
    cur.execute(
        "SELECT slug FROM sn_config.agents WHERE lower(slug) = %s AND enabled "
        "AND archived_at IS NULL AND (tenant_id IS NULL OR tenant_id = %s)",
        (name.lower(), tenant_id))
    a = cur.fetchone()
    return a["slug"] if a else None


@router.post("/{desk_id}/mentions", status_code=201)
def mention_in_desk(desk_id: str, payload: DeskMention,
                    principal: Principal = Depends(requires("messages.send"))):
    """@name written in a chat: one row on the message bus for the named agent.

    The same primitive as a mention in a task comment (sender, recipient, internal
    channel), with metadata.kind = 'chat' and an origin naming this desk. The agent
    is woken by the Runner like for any other message and answers with
    inbox_reply; the reply path relays that answer into this desk as the agent's
    own message. The chat's own agent is not asked to relay anything.

    Only the desk's owner may mention in it: the mention speaks with the owner's
    name, and the answer lands in the owner's chat. Anyone else gets the same 404
    as for a desk that does not exist. The chat's own agent cannot be mentioned
    (409): it already reads every message of its chat. Which @name in a message
    counts is Studio's decision (the first one outside quotes and code); this
    endpoint takes the one it is given and checks it names an active agent.

    direct=True: the Studio sends the text to the named colleagues only (a reply
    to one of this agent's messages, or a message that starts with @colleague),
    so this row is also the person's turn in the chat (desk_history reads it back
    as role 'user'), unless turn=false says another row of the same message is.

    Audit: metadata.kind = 'chat' AND metadata.reason = 'mentioned' on
    sn_core.messages is the cross-agent mention log.
    """
    desk_id = _as_uuid(desk_id, "desk")
    slug = payload.agent.strip().lower()
    with cursor(commit=True) as cur:
        # The seed-state trigger on sn_core.messages INSERTs into message_state
        # unqualified -> this connection needs sn_core on its search_path.
        cur.execute("SET LOCAL search_path TO sn_core, sn_config, public")
        cur.execute(
            "SELECT id, tenant_id, owner_user_id, title, metadata->>'agent' AS agent "
            "FROM sn_core.desks WHERE id = %s",
            (desk_id,),
        )
        d = cur.fetchone()
        if (d is None or d["tenant_id"] != principal.tenant_id
                or d["owner_user_id"] != principal.user_id):
            raise HTTPException(404, f"desk not found: {desk_id}")
        if slug == (d["agent"] or "").lower():
            raise HTTPException(409, f"'{slug}' is this chat's own agent")
        agent = _active_agent(cur, slug, d["tenant_id"])
        if agent is None:
            raise HTTPException(404, f"no active agent '{slug}'")
        typed = (payload.typed or "@" + slug).strip()
        turns = desk_rows(cur, desk_id, d["tenant_id"])
        card = _chat_card(d, principal.username, agent, turns)
        mid = _write_chat_call(
            cur, d, principal.username, agent, payload.content, card, typed=typed,
            studio_user=principal.username, source="studio-chat", by_agent=False,
            direct=bool(payload.direct),
            turn_text=(payload.content.strip() if payload.direct and payload.turn is not False
                       else None),
            carried=_card_carried(turns),
            client_turn_id=(payload.client_turn_id or "").strip() or None,
            actor=principal.actor_id or f"user:{principal.username}")
    log.info("desk %s: %s mentioned %s -> message %s", desk_id, principal.username, agent, mid)
    return {"message_id": mid, "agent": agent, "desk_id": desk_id}


#: A mention older than this is not shown as "being worked on": an agent that
#: never answered is a fact for the inbox and the journal, not a spinner.
_WAITING_WINDOW = "1 day"


@router.get("/{desk_id}/waiting", dependencies=[Depends(requires("desks.read"))])
def desk_waiting(desk_id: str, principal: Principal = Depends(get_principal)):
    """The colleagues a question from this chat is still waiting on.

    A chat mention (POST /mentions) is answered outside the chat's own turn, so
    the chat has no turn to show while the colleague works. This is that state,
    read from the bus: every mention from this desk whose row is not yet closed
    (and every answer to an agent's own @question here, which it goes on from)
    (the agent closes it by answering or dismissing it), newest first, one per
    agent, with what the agent is doing:

      working  the agent is busy and took that work after the mention arrived
      busy     the agent is busy with something it took before the mention
      queued   the agent is free and has not been woken for it yet

    The desk owner and the whole-node seats read it; anyone else gets the
    desk-not-found 404.
    """
    desk_id = _as_uuid(desk_id, "desk")
    with cursor() as cur:
        cur.execute("SELECT tenant_id, owner_user_id FROM sn_core.desks WHERE id = %s",
                    (desk_id,))
        d = cur.fetchone()
        if d is None or not (
                principal.role in _WHOLE_NODE_SEATS
                or (d["tenant_id"] == principal.tenant_id
                    and d["owner_user_id"] == principal.user_id)):
            raise HTTPException(404, f"desk not found: {desk_id}")
        cur.execute(
            "SELECT DISTINCT ON (m.recipient) m.id, m.recipient AS agent, m.received_at, "
            "       r.status AS runtime, r.updated_at AS runtime_since, "
            "       w.event_type AS wake, w.ts AS wake_at, w.payload AS wake_said "
            "FROM sn_core.messages m "
            "JOIN sn_core.message_state ms ON ms.message_id = m.id "
            "LEFT JOIN sn_core.agent_runtime r ON r.agent_slug = m.recipient "
            # the Runner's latest word on waking that agent since the call: a
            # wake that failed (the model provider refused) or gave
            # up is said in the chat, not left as "waiting to start"
            "LEFT JOIN LATERAL (SELECT e.event_type, e.ts, e.payload FROM sn_core.events e "
            "  WHERE e.entity_type = 'agent' AND e.entity_id = m.recipient "
            "    AND e.event_type IN ('agent.woken', 'agent.wake_failed', 'agent.broken') "
            "    AND e.ts >= m.received_at ORDER BY e.id DESC LIMIT 1) w ON true "
            # an open @call, or the answer to an agent's own @question here,
            # which wakes it to go on in this chat
            # and mail that asks a colleague on this chat's behalf: that it works on it is
            # shown, what was asked is not
            "WHERE ((m.metadata->>'kind' = 'chat' AND m.metadata->>'reason' = 'mentioned') "
            "       OR m.metadata->>'answers_your_chat_question' = 'true' "
            "       OR (m.metadata->>'source' = 'comm-send' AND m.metadata->>'needs_reply' = 'true' "
            "           AND NOT m.metadata ? 'reply_to_message_id')) "
            "  AND m.metadata->'origin'->>'conversation' = %s "
            # answered, but the answer not yet delivered into the chat: the
            # bubble stays until the text replaces it (it vanished
            # for the 1-2 s the delivery takes)
            "  AND (ms.status IN ('new', 'routed', 'awaiting_reply') "
            "       OR EXISTS (SELECT 1 FROM sn_core.messages a "
            "                  JOIN sn_core.messages rl ON rl.metadata->>'relay_of' = a.id::text "
            "                  JOIN sn_core.message_state rs ON rs.message_id = rl.id "
            "                  WHERE a.metadata->>'reply_to_message_id' = m.id::text "
            "                    AND rs.status IN ('new', 'routed'))) "
            "  AND m.received_at > now() - %s::interval "
            "  AND m.tenant_id = %s "
            "ORDER BY m.recipient, m.id DESC",
            (f"desk:{desk_id}", _WAITING_WINDOW, d["tenant_id"]),
        )
        rows = cur.fetchall() or []
    out = []
    for r in rows:
        busy = r["runtime"] == "busy"
        took_it = busy and r["runtime_since"] is not None and r["runtime_since"] >= r["received_at"]
        item = {
            "agent": r["agent"], "message_id": r["id"], "since": r["received_at"],
            "state": "working" if took_it else ("busy" if busy else "queued"),
            "working_since": r["runtime_since"] if took_it else None,
        }
        # not at work on it, and its last wake failed: say so, and when the
        # Runner tries again (none after it gave up, agent.broken)
        if not busy and r["wake"] in ("agent.wake_failed", "agent.broken"):
            said = r["wake_said"] or {}
            item["state"] = "failing"
            item["reason"] = said.get("reason") or said.get("error")
            retry = said.get("retry_in_seconds") if r["wake"] == "agent.wake_failed" else None
            item["retry_at"] = (r["wake_at"] + timedelta(seconds=int(retry))) if retry else None
        out.append(item)
    out.sort(key=lambda x: x["since"])
    return {"desk_id": desk_id, "waiting": out}


@router.get("/{desk_id}/sessions", dependencies=[Depends(requires("desks.read"))])
def desk_sessions(desk_id: str, principal: Principal = Depends(get_principal)):
    """Gateway sessions backing this desk (for inspection / sharing).

    Matches the same keys as /history: the bare 'desk:<id>' and the
    agent-prefixed '<agent>:desk:<id>' brin has written now. This one
    was left on the bare key, so it answered [] for every current desk, and the
    Studio Stop and Reload that read sessions[0] acted on nothing."""
    conv = f"desk:{desk_id}"
    with cursor() as cur:
        cur.execute(
            "SELECT s.id, a.slug AS agent, s.model, s.provider, s.is_opaque, s.status, "
            "s.created_at, s.last_activity_at, "
            "(SELECT count(*) FROM sn_core.ai_session_messages m WHERE m.session_id = s.id) AS messages "
            "FROM sn_core.ai_sessions s "
            "LEFT JOIN sn_config.agents a ON a.id = s.agent_id "
            "WHERE (s.metadata->>'conversation' = %s OR s.metadata->>'conversation' LIKE %s) "
            "  AND s.tenant_id = %s "
            "ORDER BY s.last_activity_at DESC NULLS LAST, s.created_at DESC",
            (conv, f"%:{conv}", principal.tenant_id),
        )
        rows = cur.fetchall() or []
    return {"desk_id": desk_id, "sessions": [
        {"id": str(r["id"]), "agent": r["agent"], "model": r["model"],
         "provider": r["provider"], "is_opaque": r["is_opaque"], "status": r["status"],
         "messages": r["messages"], "last_activity_at": r["last_activity_at"]}
        for r in rows]}


class DeskUpdate(BaseModel):
    title: str | None = Field(default=None, max_length=200)
    # whether the desk has a tab open in the Studio. Closing a tab is a view
    # state of the desk (metadata, like view_mode), NOT its removal: the owner ruled
    # that a chat is never deleted from the Studio and stays in the agent's history,
    # where the Studio lists it and can open its tab again.
    tab_open: bool | None = None
    # the desk is read up to this moment: the time of the newest message the
    # Studio has shown. A time, not "now", so an answer that lands while the mark
    # is on its way stays new. Never moves back, and never past the server's now.
    read_upto: datetime | None = None


@router.patch("/{desk_id}", dependencies=[Depends(requires("desks.update", object=_desk_object))])
def update_desk(desk_id: str, payload: DeskUpdate, principal: Principal = Depends(get_principal)):
    """Rename one of the caller's own desks, open or close its Studio tab, and/or
    mark it read up to a moment."""
    title = None
    if payload.title is not None:
        title = payload.title.strip()
        if not title:
            raise HTTPException(400, "title must not be blank")
    if title is None and payload.tab_open is None and payload.read_upto is None:
        raise HTTPException(400, "nothing to update: send title, tab_open and/or read_upto")
    with cursor(commit=True) as cur:
        # metadata is merged, never replaced: it also carries the desk's agent.
        cur.execute(
            "UPDATE sn_core.desks SET title = COALESCE(%s, title), "
            "  metadata = CASE WHEN %s::boolean IS NULL THEN metadata "
            "                  ELSE metadata || jsonb_build_object('tab_open', %s::boolean) END "
            "WHERE id = %s AND tenant_id = %s AND owner_user_id = %s "
            "RETURNING id, title, status, metadata, created_at, updated_at",
            (title, payload.tab_open, payload.tab_open, desk_id, principal.tenant_id, principal.user_id),
        )
        if payload.read_upto is not None:
            cur.execute(
                "UPDATE sn_core.desks SET metadata = metadata || jsonb_build_object('read_upto', "
                "  GREATEST(LEAST(%s::timestamptz, now()), "
                "           COALESCE((metadata->>'read_upto')::timestamptz, '-infinity'))) "
                "WHERE id = %s AND tenant_id = %s AND owner_user_id = %s "
                "RETURNING id, title, status, metadata, created_at, updated_at",
                (payload.read_upto, desk_id, principal.tenant_id, principal.user_id),
            )
        r = cur.fetchone()
        # A rename or a closed/reopened tab is news to the owner's other pages
        # (the live stream, event_stream.py); a moved read mark is not.
        if r and (title is not None or payload.tab_open is not None):
            emit(cur, actor=f"user:{principal.username}", event_type="desk.updated",
                 entity_type="desk", entity_id=str(r["id"]),
                 payload={k: v for k, v in (("title", title), ("tab_open", payload.tab_open)) if v is not None})
    if not r:
        raise HTTPException(404, f"desk not found: {desk_id}")
    return _row(r)


# ---------------------------------------------------------------------------
# A desk's attachments.
#
# The node's ONE attachment store, with the desk as the parent: a
# desk chat lives in gateway sessions, so it has no sn_core.messages row to
# hang a file from. The owner asked that a chat's files stay together and do
# not become a heap, and that cleanup is not left to memory: they live under
# desks/<desk_id>/ and leave with the desk. Limits are node configuration
#; these defaults are that ADR's per-file 25 MB, plus a
# per-desk ceiling.
# ---------------------------------------------------------------------------
_ATTACHMENT_DIR = os.environ.get("ATTACHMENT_DIR", "/srv/data/attachments")
_DESK_MAX_FILE = int(os.environ.get("SN_DESK_ATTACHMENT_MAX_BYTES", str(25 * 1024 * 1024)))
_DESK_MAX_TOTAL = int(os.environ.get("SN_DESK_ATTACHMENTS_MAX_BYTES", str(500 * 1024 * 1024)))
_WHOLE_NODE_SEATS = ("super-admin", "operator")
# Rendered in the browser (thumbnails); everything else is served as a download.
# The type is the one the bytes proved at upload, never the declared one.
_INLINE_TYPES = ("image/png", "image/jpeg", "image/gif", "image/webp")


def _desk_dir(desk_id: str) -> str:
    """The desk's directory. desk_id is parsed as a uuid before it touches a
    path, so no caller-supplied string is ever joined onto the store."""
    return os.path.join(_ATTACHMENT_DIR, "desks", str(uuid.UUID(str(desk_id))))


def _as_uuid(value: str, what: str) -> str:
    try:
        return str(uuid.UUID(str(value)))
    except ValueError:
        raise HTTPException(404, f"{what} not found: {value}")


def _desk_for(cur, desk_id: str, principal: Principal, write: bool):
    """The desk, if this principal may read its files (write=True: add or remove
    them). Only the owner writes. Reading adds the desk's own agent and the
    whole-node seats; the agent reaches this through the earlier change service proof.
    Anyone else gets the same 404 as for a desk that does not exist."""
    desk_id = _as_uuid(desk_id, "desk")
    cur.execute(
        "SELECT id, tenant_id, owner_user_id, metadata->>'agent' AS agent "
        "FROM sn_core.desks WHERE id = %s",
        (desk_id,),
    )
    d = cur.fetchone()
    if d is None:
        raise HTTPException(404, f"desk not found: {desk_id}")
    same_tenant = d["tenant_id"] == principal.tenant_id
    owner = same_tenant and d["owner_user_id"] == principal.user_id
    if write:
        allowed = owner
    else:
        allowed = (owner or principal.role in _WHOLE_NODE_SEATS
                   or (same_tenant and d["agent"] and d["agent"] == principal.username))
    if not allowed:
        raise HTTPException(404, f"desk not found: {desk_id}")
    return d


def _attachment_row(r) -> dict:
    return {
        "id": str(r["id"]),
        "filename": r["filename"],
        "content_type": r["content_type"],
        "size_bytes": r["size_bytes"],
        "status": r["status"],
        "scan_reason": r["scan_reason"],
        "created_at": r["created_at"],
    }


@router.post("/{desk_id}/attachments", status_code=201,
             dependencies=[Depends(requires("desks.attachments.write", object=_desk_object))])
async def upload_desk_attachment(desk_id: str, request: Request,
                                 principal: Principal = Depends(get_principal)):
    """Store one file the owner attached in the Studio chat.

    The body is the file's raw bytes; its name arrives percent-encoded in
    X-Filename and its declared type in Content-Type. The name is for display
    only: on disk the file is desks/<desk_id>/<uuid>.<type suffix>. The suffix
    comes from the proved/normalized content type, never from the display name.
    The scan stage
    (attachment_scan) runs before the row is written; in phase 1 it approves
    the owner's own upload and records why.
    """
    data = await request.body()
    if not data:
        raise HTTPException(400, "empty file")
    if len(data) > _DESK_MAX_FILE:
        raise HTTPException(413, f"file too large: {len(data)} bytes, the limit is {_DESK_MAX_FILE}")
    name = attachment_scan.safe_filename(urllib.parse.unquote(request.headers.get("x-filename", "")))
    declared = (request.headers.get("content-type") or "").split(";")[0].strip().lower()
    proved = attachment_scan.sniff_image_type(data[:16])
    # An image is served as the type its bytes prove. A file that claims to be an
    # image and is not stays opaque bytes: it is never rendered in a browser.
    if proved:
        ctype = proved
    elif declared.startswith("image/") or not declared:
        ctype = "application/octet-stream"
    else:
        ctype = declared
    verdict = attachment_scan.verdict(attachment_scan.DESK_OWNER, True)
    with cursor(commit=True) as cur:
        d = _desk_for(cur, desk_id, principal, write=True)
        return store_desk_file(cur, d, data, name, ctype, f"user:{principal.username}", verdict)


def store_desk_file(cur, d, data: bytes, name: str, ctype: str, actor: str, verdict) -> dict:
    """One file into a chat's files: the bytes on disk (temp then rename), the
    row, the event. The owner's upload and an agent's picture for its question
    (routes/hitl.py chat_picture) both store here."""
    status, reason = verdict
    aid = str(uuid.uuid4())
    digest = hashlib.sha256(data).hexdigest()
    did = str(d["id"])
    cur.execute(
        "SELECT COALESCE(sum(size_bytes), 0) AS total "
        "FROM sn_core.message_attachments WHERE desk_id = %s",
        (did,),
    )
    total = cur.fetchone()["total"]
    if total + len(data) > _DESK_MAX_TOTAL:
        raise HTTPException(413, f"this chat already holds {total} bytes of files; "
                                 f"the limit per chat is {_DESK_MAX_TOTAL}")
    ddir = _desk_dir(did)
    os.makedirs(ddir, mode=0o750, exist_ok=True)
    rel = os.path.join("desks", did, aid + attachment_scan.storage_suffix(ctype))
    path = os.path.join(_ATTACHMENT_DIR, rel)
    # Temp then rename: a crash mid-write leaves a .part, never a short file
    # under a name a row points at.
    tmp = path + ".part"
    with open(tmp, "wb") as fh:
        fh.write(data)
    os.replace(tmp, path)
    try:
        cur.execute(
            "INSERT INTO sn_core.message_attachments "
            "  (id, desk_id, tenant_id, channel_type, filename, content_type, size_bytes, "
            "   content_hash, storage_path, status, scan_reason, received_at) "
            "VALUES (%s, %s, %s, 'web-chat', %s, %s, %s, %s, %s, %s, %s, now()) "
            "RETURNING id, filename, content_type, size_bytes, status, scan_reason, created_at",
            (aid, did, d["tenant_id"], name, ctype, len(data), digest, rel, status, reason),
        )
        r = cur.fetchone()
        emit(cur, actor=actor, event_type="attachment.stored",
             entity_type="attachment", entity_id=aid,
             payload={"desk": did, "filename": name, "content_type": ctype,
                      "size_bytes": len(data), "status": status, "reason": reason})
    except Exception:
        # The bytes reached disk before the row. A row that failed must not
        # leave a file nothing points at.
        try:
            os.remove(path)
        except OSError:
            pass
        raise
    return _attachment_row(r)


@router.get("/{desk_id}/attachments", dependencies=[Depends(requires("desks.read"))])
def list_desk_attachments(desk_id: str, principal: Principal = Depends(get_principal)):
    """The files attached in this desk, oldest first."""
    with cursor() as cur:
        d = _desk_for(cur, desk_id, principal, write=False)
        cur.execute(
            "SELECT id, filename, content_type, size_bytes, status, scan_reason, created_at "
            "FROM sn_core.message_attachments WHERE desk_id = %s ORDER BY created_at",
            (str(d["id"]),),
        )
        rows = cur.fetchall() or []
    return {"desk_id": str(d["id"]), "attachments": [_attachment_row(r) for r in rows]}


@router.get("/{desk_id}/attachments/{attachment_id}/content",
            dependencies=[Depends(requires("desks.read"))])
def desk_attachment_content(desk_id: str, attachment_id: str,
                            principal: Principal = Depends(get_principal)):
    """The file's bytes. Only an approved file is served.
    A proved image renders inline, for the thumbnails in the thread; anything
    else is a download, so no uploaded file ever runs as a page."""
    aid = _as_uuid(attachment_id, "attachment")
    with cursor() as cur:
        d = _desk_for(cur, desk_id, principal, write=False)
        cur.execute(
            "SELECT filename, content_type, storage_path, status "
            "FROM sn_core.message_attachments WHERE id = %s AND desk_id = %s",
            (aid, str(d["id"])),
        )
        r = cur.fetchone()
    if r is None:
        raise HTTPException(404, f"attachment not found: {aid}")
    if r["status"] != attachment_scan.APPROVED:
        raise HTTPException(403, f"attachment is {r['status']}, not approved")
    path = os.path.join(_ATTACHMENT_DIR, r["storage_path"] or "")
    if not r["storage_path"] or not os.path.isfile(path):
        raise HTTPException(404, "attachment bytes are not on disk")
    ctype = r["content_type"] or "application/octet-stream"
    disposition = "inline" if ctype in _INLINE_TYPES else "attachment"
    fname = urllib.parse.quote(r["filename"] or "file")
    return FileResponse(path, media_type=ctype, headers={
        "Content-Disposition": f"{disposition}; filename*=UTF-8''{fname}",
        "X-Content-Type-Options": "nosniff",
        "Cache-Control": "private, max-age=86400",
    })


@router.delete("/{desk_id}/attachments/{attachment_id}", status_code=204,
               dependencies=[Depends(requires("desks.attachments.delete", object=_desk_object))])
def delete_desk_attachment(desk_id: str, attachment_id: str,
                           principal: Principal = Depends(get_principal)):
    """Remove a file: the x on a chip before sending, or later. Owner only.
    The row goes in the transaction, the bytes right after it."""
    aid = _as_uuid(attachment_id, "attachment")
    with cursor(commit=True) as cur:
        d = _desk_for(cur, desk_id, principal, write=True)
        cur.execute(
            "DELETE FROM sn_core.message_attachments WHERE id = %s AND desk_id = %s "
            "RETURNING storage_path, filename",
            (aid, str(d["id"])),
        )
        r = cur.fetchone()
        if r is None:
            raise HTTPException(404, f"attachment not found: {aid}")
        emit(cur, actor=f"user:{principal.username}", event_type="attachment.deleted",
             entity_type="attachment", entity_id=aid,
             payload={"desk": str(d["id"]), "filename": r["filename"]})
    try:
        os.remove(os.path.join(_ATTACHMENT_DIR, r["storage_path"]))
    except FileNotFoundError:
        pass
    except OSError as e:
        log.warning("attachment %s row deleted but its file stayed: %s", aid, e)
    return None
