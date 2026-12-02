"""What waits for the person's decision, as the Studio shows it.

A HITL request is reported by the delivery worker into sn_core.approvals
(routes/hitl.py, POST /api/hitl/approval). The person reads only the
approvals addressed to them: the recipient of a HITL request is named by its
recipient actor, which is the person's login or actor id. Anyone else gets the
same 404 as for an approval that does not exist, so ids cannot be probed.

The read is the person's Studio surface, the same seat as reading their
chats, hence desks.read; who sees which row is decided here, by the caller.
"""
from __future__ import annotations

import email.utils
import hashlib
import os
import re
import sys
import time

from fastapi import APIRouter, Depends, HTTPException, Request
from psycopg2.extras import Json
from pydantic import BaseModel

from auth import Principal
from db import cursor
from events_emit import emit
from permissions import requires

router = APIRouter(prefix="/api/approvals", tags=["approvals"])
REQUEST_ID = re.compile(r"^[0-9a-f-]{36}$")
_COLS = ("request_id, kind, task_id, desk_id, agent, title, text, decide_link, expires_at, status, "
         "answer, decided_at, created_at, updated_at, choices, mode, assurance, confirmed_by, "
         "confirmed_actor, recipient_actor_id, manifest")
# How long a re-confirmation (passkey or password, asked by the Studio for an
# important request) stays good for the answer it was bound to.
RECONFIRM_SECONDS = 120
# What the asking agent is told about how an answer was confirmed.
CONFIRMATIONS = {
    "studio-signin-passkey": "confirmed in the Studio by {actor}, signed in with a passkey",
    "studio-signin-password": "confirmed in the Studio by {actor}, signed in with a password",
    "studio-signin-link": "confirmed in the Studio by {actor}, signed in with a one-time link",
    "studio-reconfirm-passkey": "confirmed in the Studio by {actor} with a fresh passkey check",
    "studio-reconfirm-password": "confirmed in the Studio by {actor} with the password entered again",
    "device-key": "signed with the person's device key on the signing page",
}


def form_rules():
    """The HITL engine's own rules of a request's form (caller/hitl_schema.py
    of the HITL install): an answer given here is checked exactly as
    the caller checks one from the signing page. Read when first needed, so a
    node without HITL never imports it."""
    where = os.environ.get("SN_HITL_CALLER_DIR", "/opt/smart-node/hitl/caller")
    if where not in sys.path:
        sys.path.insert(0, where)
    import hitl_schema
    return hitl_schema


def answers_of(row: dict) -> dict:
    """What a request may be answered with: its form's answers; for a request
    made before forms, its choices and a comment."""
    manifest = row.get("manifest") or {}
    if isinstance(manifest.get("answers"), dict):
        return manifest["answers"]
    return {"choices": row.get("choices") or [], "comment": {"max_length": 500}}


def _mine(principal: Principal) -> list[str]:
    """The names a HITL request may give this person as its recipient actor."""
    return [n for n in (principal.username, principal.actor_id) if n]


def _row(r: dict) -> dict:
    out = dict(r)
    out["id"] = f"hitl:{r['request_id']}"
    return out


def settle_expired(request_id: str | None = None, recipients: list[str] | None = None) -> None:
    """Pending requests past their deadline become expired, here and only here,
    in a transaction of their own (a refusal that follows never rolls it back):
    every reader -- the Studio's list and page, the delivery worker, the asking
    agent -- sees the same state, and each change is said on the event stream."""
    with cursor(commit=True) as cur:
        cur.execute(
            "UPDATE sn_core.approvals SET status = 'expired', decided_at = expires_at, updated_at = now() "
            "WHERE status = 'pending' AND expires_at IS NOT NULL AND expires_at <= now() "
            "  AND (%(rid)s::text IS NULL OR request_id = %(rid)s) "
            "  AND (%(who)s::text[] IS NULL OR recipient_actor_id = ANY(%(who)s)) "
            "RETURNING request_id, recipient_actor_id", {"rid": request_id, "who": recipients})
        for gone in cur.fetchall():
            emit(cur, actor="component:hitl-bridge", event_type="approval.changed", entity_type="approval",
                 entity_id=gone["request_id"], payload={"status": "expired",
                                                        "recipient_actor_id": gone["recipient_actor_id"]})


def outcome(r: dict) -> dict:
    """A request's state as the waiting side reads it (the delivery worker and
    the asking agent): one shape, one wording of how it was confirmed."""
    how = CONFIRMATIONS.get(r.get("confirmed_by") or "")
    return {"request_id": r["request_id"], "status": r["status"], "answer": r["answer"],
            "decided_at": r["decided_at"].isoformat() if r.get("decided_at") else None,
            "assurance": r["assurance"], "confirmed_by": r["confirmed_by"],
            "confirmed_actor": r["confirmed_actor"],
            "confirmation": how.format(actor=r["confirmed_actor"] or "the person") if how else None}


def binding(request_id: str, answer: dict) -> str:
    """What a re-confirmation is bound to: this request and this whole answer,
    the fields filled in too (v2: the variant chosen is confirmed,
    not only the button). The answer in its canonical text (JCS), the same
    text the Studio hashes before asking for the check; Authum stores the
    value with the passkey or password check."""
    canon = form_rules().jcs(answer)
    return hashlib.sha256(f"v2|{request_id}|{canon}".encode("utf-8", "surrogatepass")).hexdigest()


def confirmation(request: Request, row: dict, answer: dict) -> str:
    """How this answer is confirmed, or a refusal. The sign-in facts come from
    Authum through the proxy (Remote-Auth-Method, Remote-Reconfirm); a caller
    that is not a proxied browser session has none to give."""
    method = (request.headers.get("remote-auth-method") or "-").strip()
    # a decline acts on nothing, so it needs no fresh check (owner, 2026-11-29:
    # Skip asked for a passkey); every other answer to an important request does
    if row["assurance"] == "fresh" and answer.get("choice") != "cancel":
        parts = (request.headers.get("remote-reconfirm") or "-").split()
        if len(parts) != 3 or parts[0] != binding(row["request_id"], answer) \
                or parts[2] not in ("passkey", "password") or not parts[1].isdigit() \
                or not 0 <= time.time() - int(parts[1]) <= RECONFIRM_SECONDS:
            # the Studio binds the check to this value and sends the same answer again
            raise HTTPException(428, {"reason": "this decision needs a fresh confirmation of this answer",
                                      "bind": binding(row["request_id"], answer)})
        return f"studio-reconfirm-{parts[2]}"
    if method not in ("passkey", "password", "link"):
        raise HTTPException(403, "the sign-in of this session is not known")
    return f"studio-signin-{method}"


@router.get("")
def list_approvals(principal: Principal = Depends(requires("desks.read"))):
    """The person's HITL requests still open (pending and not past their
    deadline), newest first, and those decided in the last day, so a page that
    was open when one was signed can show it done."""
    settle_expired(recipients=_mine(principal))
    with cursor() as cur:
        cur.execute(
            f"SELECT {_COLS} FROM sn_core.approvals "
            "WHERE recipient_actor_id = ANY(%s) AND (status = 'pending' "
            "  OR decided_at > now() - interval '1 day') "
            "ORDER BY (status = 'pending') DESC, created_at DESC LIMIT 200",
            (_mine(principal),))
        rows = cur.fetchall()
    return {"approvals": [_row(r) for r in rows]}


@router.get("/{request_id}")
def get_approval(request_id: str, principal: Principal = Depends(requires("desks.read"))):
    """One approval of the person's, whatever its state (a link from Telegram
    or a chat card may be opened after it was signed or expired)."""
    if not REQUEST_ID.fullmatch(request_id):
        raise HTTPException(404, "approval not found")
    settle_expired(request_id)
    with cursor() as cur:
        cur.execute(
            f"SELECT {_COLS} FROM sn_core.approvals "
            "WHERE request_id = %s AND recipient_actor_id = ANY(%s)",
            (request_id, _mine(principal)))
        row = cur.fetchone()
    if row is None:
        raise HTTPException(404, "approval not found")
    return _row(row)


class Answer(BaseModel):
    choice: str
    # the form's fields as the person filled them in, {name: value}
    fields: dict | None = None
    comment: str = ""


@router.post("/{request_id}/answer")
def answer(request_id: str, body: Answer, request: Request,
           principal: Principal = Depends(requires("messages.send"))):
    """The person answers a request in the Studio. Only the
    recipient, only from a signed-in browser session, only an answer that fits
    the request's form (the engine's own rules: an offered choice or cancel,
    the fields of their types, the required ones filled in), only once. An
    important request ('fresh') also needs a re-confirmation bound to this
    answer. The asking agent is woken by the delivery worker, the same way as
    for an answer from the signing page; for a question from a chat, by the
    message this answer writes to it (to_agent_in_chat)."""
    if principal.strength != "session":
        raise HTTPException(403, "answer from a signed-in Studio session")
    if not REQUEST_ID.fullmatch(request_id) or len(body.comment) > 500:
        raise HTTPException(404 if not REQUEST_ID.fullmatch(request_id) else 400, "invalid answer")
    settle_expired(request_id)
    with cursor(commit=True) as cur:
        cur.execute(
            f"SELECT {_COLS} FROM sn_core.approvals "
            "WHERE request_id = %s AND recipient_actor_id = ANY(%s) FOR UPDATE",
            (request_id, _mine(principal)))
        row = cur.fetchone()
        if row is None:
            raise HTTPException(404, "approval not found")
        if row["mode"] != "studio":
            raise HTTPException(409, "this request is answered on its signing page")
        if row["status"] != "pending":
            raise HTTPException(409, f"this request is already {row['status']}")
        rules = form_rules()
        schema = answers_of(row)
        given = rules.shape_answer(schema, body.choice, body.fields, body.comment)
        if rules.answer_problem(given, schema):
            raise HTTPException(400, "this answer does not fit the request's form")
        how = confirmation(request, row, given)
        cur.execute(
            "UPDATE sn_core.approvals SET status = 'answered', answer = %s, decided_at = now(), "
            "  confirmed_by = %s, confirmed_actor = %s, updated_at = now() "
            "WHERE request_id = %s AND status = 'pending'",
            (Json(given), how,
             principal.username, request_id))
        emit(cur, actor=principal.username, event_type="approval.changed", entity_type="approval",
             entity_id=request_id, payload={"status": "answered",
                                            "recipient_actor_id": row["recipient_actor_id"]})
        if row.get("desk_id"):
            to_agent_in_chat(cur, row, given, principal)
    return {"ok": True, "status": "answered", "confirmed_by": how}


def to_agent_in_chat(cur, row: dict, given: dict, principal) -> int:
    """The answer to a question an agent asked from a chat goes to that agent as an
    internal message tied to the chat, in the answer's own transaction: it is kept
    until the agent takes it, whichever surface answered (the Studio, the phone, the
    API), and the agent's reply is relayed into the chat (routes/messages.py
    _relay_desk_for), as for a reminder."""
    desk = str(row["desk_id"])
    ext = email.utils.make_msgid(domain="approvals.local")
    body = (chat_line(row, given, principal)
            + "\nThe person answered your question in the chat. What you answer goes into the person's chat.")
    # the seed-state trigger on sn_core.messages INSERTs into message_state unqualified
    cur.execute("SET LOCAL search_path TO sn_core, sn_config, public")
    cur.execute(
        "INSERT INTO sn_core.messages (channel_type, channel_id, external_id, thread_id, direction, "
        "sender, recipient, content, content_type, metadata, tenant_id) "
        "VALUES ('internal', 'system', %s, %s, 'inbound', 'system', %s, %s, 'text/plain', %s, %s) RETURNING id",
        (ext, ext, row["agent"], body,
         Json({"source": "approval", "approval_id": row["request_id"], "desk_id": desk,
               "origin": {"channel": "web-chat", "conversation": f"desk:{desk}"}}),
         principal.tenant_id))
    mid = cur.fetchone()["id"]
    emit(cur, actor="component:core-api", event_type="message.inbound", entity_type="message",
         entity_id=str(mid), payload={"from": "system", "to": row["agent"], "channel": "internal",
                                      "preview": body[:120]})
    return mid


def chat_line(row: dict, given: dict, principal) -> str:
    """The answer to a question an agent asked from a chat, as the line the agent
    reads next in that chat: what was chosen, in the form's own words."""
    schema = answers_of(row)
    choice = next((c["label"] for c in schema.get("choices") or [] if c.get("value") == given.get("choice")),
                  given.get("choice"))
    parts = [f'Answer to "{row["title"]}": {choice}']
    for f in schema.get("fields") or []:
        v = (given.get("fields") or {}).get(f["name"])
        if v is None:
            continue
        label = lambda x: next((o.get("label", x) for o in f.get("options") or [] if o.get("value") == x), x)
        shown = ", ".join(str(label(x)) for x in v) if isinstance(v, list) else label(v)
        parts.append(f'{f.get("label", f["name"])}: {shown} ({v})' if label(v) != v else f'{f.get("label", f["name"])}: {v}')
    if given.get("comment"):
        parts.append("Comment: " + given["comment"])
    return "\n".join(parts)
