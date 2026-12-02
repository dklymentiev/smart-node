"""Narrow Planner and wake port for the kernel-identified HITL delivery worker."""

from __future__ import annotations

import json
import logging
import os
import pwd
import re
import urllib.parse
from urllib.parse import urlsplit
from typing import Literal

from fastapi import APIRouter, Depends, HTTPException, Request, Response
from fastapi.concurrency import run_in_threadpool
from psycopg2.extras import Json
from pydantic import BaseModel

from auth import Principal, peer_credentials
from db import cursor
from events_emit import emit
from permissions import requires
from routes import planner


router = APIRouter(prefix="/api/hitl", tags=["hitl"])
log = logging.getLogger("core-api.hitl")
DELIVERY_OS_USER = "smart-node-hitl-delivery"
ACTOR = "component:hitl-bridge"
TASK = re.compile(r"^api/v1/tasks/([1-9][0-9]*)(?:/(comments|handoff))?$")
PERSON = re.compile(r"^api/v1/actors/[A-Za-z0-9@._:-]{1,128}$")
AGENT = re.compile(r"^[a-z][a-z0-9-]{0,62}$")
REQUEST_ID = re.compile(r"^[0-9a-f-]{36}$")


class PlannerCall(BaseModel):
    method: Literal["GET", "POST"]
    path: str
    body: dict | None = None


class WakeCall(BaseModel):
    agent: str
    task_id: int
    request_id: str


class ApprovalReport(BaseModel):
    """What the delivery worker knows of one HITL request: the queue item the
    bridge wrote, and the verified result once it is settled."""
    request_id: str
    reference: str
    agent: str
    recipient: str
    recipient_actor_id: str
    title: str = ""
    text: str = ""
    link: str | None = None
    expires_at: str | None = None
    result: dict | None = None
    # the answers the person chooses from on the decide page, [{value, label}],
    # so the Studio can say what is being decided
    choices: list | None = None
    # where it is answered and how strongly: see sn_core.approvals
    mode: str = "device"
    assurance: str | None = None
    # the request's form, {title, asked_by, blocks, answers}, checked by the
    # bridge with the engine's rules
    manifest: dict | None = None
    # its task was closed while it waited: settled as expired, for a Studio
    # request too, and marked so the Studio says why
    withdrawn: bool = False


def _delivery_peer(request: Request) -> None:
    creds = peer_credentials(request)
    if creds is None:
        raise HTTPException(403, "HITL delivery requires the core-api unix socket")
    try:
        name = pwd.getpwuid(creds[1]).pw_name
    except KeyError:
        raise HTTPException(403, "unknown HITL delivery peer") from None
    if name != DELIVERY_OS_USER:
        raise HTTPException(403, "HITL delivery peer mismatch")


def _valid_call(call: PlannerCall) -> bool:
    match = TASK.fullmatch(call.path)
    if not match:
        return call.method == "GET" and call.body is None and bool(PERSON.fullmatch(call.path))
    suffix = match.group(2)
    if call.method == "GET":
        return suffix in (None, "comments") and call.body is None
    if not isinstance(call.body, dict):
        return False
    if call.method == "POST" and suffix == "handoff":
        return (set(call.body) == {"from_actor", "to_actor", "notify"}
                and call.body["notify"] is False
                and all(isinstance(value, str)
                        and bool(re.fullmatch(r"[A-Za-z0-9@._:-]{1,128}", value))
                        for value in (call.body["from_actor"], call.body["to_actor"])))
    if suffix == "comments":
        body = call.body
        if set(body) != {"content", "comment_type"}:
            return False
        if body["comment_type"] == "workflow:request":
            if not isinstance(body["content"], str):
                return False
            prefix = re.fullmatch(
                r"HITL request ([0-9a-f-]{36}) for task #([1-9][0-9]*)",
                body["content"].split("\n", 1)[0],
            )
            return bool(prefix and REQUEST_ID.fullmatch(prefix.group(1))
                        and prefix.group(2) == match.group(1))
        if body["comment_type"] != "workflow:answer":
            return False
        try:
            content = json.loads(body["content"])
        except (TypeError, ValueError):
            return False
        return (isinstance(content, dict) and content.get("type") == "workflow:answer"
                and content.get("source") == "hitl"
                and isinstance(content.get("request_id"), str)
                and bool(REQUEST_ID.fullmatch(content["request_id"]))
                and content.get("reference") == f"task:{match.group(1)}")
    return False


def _forward(method: str, path: str, body: dict | None = None):
    raw = json.dumps(body).encode() if body is not None else b""
    status, out, content_type = planner._handle(
        method, path, "", raw, ACTOR, "application/json", strength="proved"
    )
    return status, out, content_type


def _raise_wake(agent: str, task_id: int):
    from routes import agents  # lazy: the HITL port does not need agent_fs at import
    return agents.agent_wake(
        agent, agents.WakeRequest(source="hitl-bridge", reason=f"signed decision for task {task_id}")
    )


def _recipient_eligible(actor_id: str) -> bool:
    """Use configured identities, not Planner's historical actor type."""
    with cursor() as cur:
        cur.execute(
            "SELECT EXISTS ("
            "SELECT 1 FROM sn_config.users u "
            "WHERE u.active AND u.archived_at IS NULL "
            "AND u.role IS DISTINCT FROM 'agent' "
            "AND u.actor_id LIKE 'user:%%' "
            "AND (u.email = %s OR u.actor_id = %s) "
            "AND NOT EXISTS ("
            "SELECT 1 FROM sn_config.agents a "
            "WHERE a.slug = %s OR a.actor_id = %s "
            "OR a.slug = u.email OR a.actor_id = u.actor_id"
            ")"
            ") AS eligible",
            (actor_id, actor_id, actor_id, actor_id),
        )
        return bool(cur.fetchone()["eligible"])


@router.get("/recipient/{actor_id}", dependencies=[Depends(requires("hitl.delivery"))])
def recipient(actor_id: str, request: Request):
    _delivery_peer(request)
    if not PERSON.fullmatch("api/v1/actors/" + actor_id):
        raise HTTPException(400, "invalid HITL recipient actor")
    return {"eligible": _recipient_eligible(actor_id)}


@router.post("/planner", dependencies=[Depends(requires("hitl.delivery"))])
async def planner_call(call: PlannerCall, request: Request):
    _delivery_peer(request)
    if not _valid_call(call):
        raise HTTPException(403, "operation outside HITL delivery port")
    status, out, content_type = await run_in_threadpool(_forward, call.method, call.path, call.body)
    return Response(content=out, status_code=status, media_type=content_type)


@router.post("/wake", dependencies=[Depends(requires("hitl.delivery"))])
async def wake(call: WakeCall, request: Request):
    _delivery_peer(request)
    if (not AGENT.fullmatch(call.agent) or call.task_id < 1
            or not REQUEST_ID.fullmatch(call.request_id)):
        raise HTTPException(400, "invalid HITL wake reference")
    task_path = f"api/v1/tasks/{call.task_id}"
    status, raw, _ = await run_in_threadpool(_forward, "GET", task_path)
    if status != 200:
        raise HTTPException(status, "HITL task unavailable")
    task = json.loads(raw)
    if task.get("assignee") != call.agent:
        raise HTTPException(409, "HITL task is not ready for this agent")
    status, raw, _ = await run_in_threadpool(_forward, "GET", task_path + "/comments")
    if status != 200:
        raise HTTPException(status, "HITL answer unavailable")
    for comment in json.loads(raw):
        if comment.get("comment_type") != "workflow:answer" or comment.get("author") != ACTOR:
            continue
        try:
            answer = json.loads(comment["content"])
        except (KeyError, TypeError, ValueError):
            continue
        if (answer.get("source") == "hitl" and answer.get("request_id") == call.request_id
                and answer.get("reference") == f"task:{call.task_id}"
                and answer.get("asking_actor_id") == call.agent):
            return await run_in_threadpool(_raise_wake, call.agent, call.task_id)
    raise HTTPException(409, "no component-authored HITL answer for this task")


# A colleague speaks in a chat while its call there is fresh: an @call from a day ago
# or more no longer lets it post pictures or questions into that chat.
CALL_FRESH = "24 hours"


def _in_chat(cur, desk_id: str, agent: str) -> dict | None:
    """The chat (id, tenant_id, agent) when `agent` may ask in it: its own agent, or a
    colleague called into it lately (an @call in that chat, by the person or by an
    agent, names it). Else None."""
    cur.execute("SELECT id, tenant_id, metadata->>'agent' AS agent FROM sn_core.desks WHERE id::text = %s",
                (desk_id,))
    d = cur.fetchone()
    if d is None:
        return None
    if d["agent"] != agent:
        # the shape of idx_messages_chat_calls (migrations/045), so it is an index read
        cur.execute("SELECT 1 FROM sn_core.messages WHERE metadata->>'kind' = 'chat' "
                    "AND metadata->>'reason' = 'mentioned' AND metadata->'origin'->>'conversation' = %s "
                    "AND recipient = %s AND received_at > now() - %s::interval LIMIT 1",
                    (f"desk:{desk_id}", agent, CALL_FRESH))
        if cur.fetchone() is None:
            return None
    return d


@router.post("/picture/{desk_id}", status_code=201)
async def chat_picture(desk_id: str, request: Request, principal: Principal = Depends(requires("messages.send"))):
    """A picture for a question an agent asks from a chat: stored among that
    chat's files, by the chat's own agent or a colleague called into it, a proved image only (png, jpeg,
    gif, webp). The person reads it as any file of their chat. A question on a
    task keeps its pictures on the task (task attachments)."""
    from routes import desks
    if principal.actor_kind != "agent":
        raise HTTPException(403, "an agent stores the pictures of its question")
    data = await request.body()
    if not data or len(data) > 10 * 1024 * 1024:
        raise HTTPException(413, "a picture is 1 byte to 10 MB")
    import attachment_scan
    ctype = attachment_scan.sniff_image_type(data[:16])
    if ctype not in ("image/png", "image/jpeg", "image/gif", "image/webp"):
        raise HTTPException(415, "a picture is png, jpeg, gif or webp")
    name = attachment_scan.safe_filename(urllib.parse.unquote(request.headers.get("x-filename", "")))
    with cursor(commit=True) as cur:
        d = _in_chat(cur, desk_id, principal.username)
        if d is None or d["tenant_id"] != principal.tenant_id:
            raise HTTPException(404, "no such chat of yours")
        row = desks.store_desk_file(cur, d, data, name, ctype, f"agent:{principal.username}",
                                    attachment_scan.verdict(attachment_scan.DESK_OWNER, True))
    return row


@router.post("/approval", dependencies=[Depends(requires("hitl.delivery"))])
def approval(report: ApprovalReport, request: Request):
    """The delivery worker reports a HITL request, at first sight and when it
    is settled, every pass. Kept in sn_core.approvals so the Studio
    can show what waits for whom; approval.changed is said only when something
    changed, so a pass that finds nothing new is silent. A settled request never
    goes back to pending."""
    _delivery_peer(request)
    # task:<id>, or desk:<chat id> for a question an agent asked from a chat
    ref = re.fullmatch(r"task:([1-9][0-9]*)|desk:([0-9a-f-]{36})", report.reference or "")
    if (not REQUEST_ID.fullmatch(report.request_id) or not AGENT.fullmatch(report.agent)
            or not ref or not PERSON.fullmatch("api/v1/actors/" + report.recipient_actor_id)):
        raise HTTPException(400, "invalid HITL approval report")
    result = report.result or {}
    status = result.get("status") if result.get("status") in ("answered", "expired") else "pending"
    withdrawn = report.withdrawn and status == "expired"
    choices = [{"value": str(c["value"])[:100], "label": str(c["label"])[:200]}
               for c in (report.choices or [])[:10]
               if isinstance(c, dict) and "value" in c and "label" in c] or None
    if report.mode not in ("studio", "device") or report.assurance not in (None, "fresh", "session"):
        raise HTTPException(400, "invalid HITL approval mode")
    manifest = report.manifest
    if manifest is not None and (not isinstance(manifest.get("answers"), dict)
                                 or len(json.dumps(manifest, ensure_ascii=False)) > 300_000):
        raise HTTPException(400, "invalid HITL request form")
    if report.link and not re.fullmatch(r"https://[A-Za-z0-9.-]+(?::[0-9]+)?/r/[A-Za-z0-9_-]{1,64}", report.link):
        raise HTTPException(400, "invalid HITL decide link")
    with cursor(commit=True) as cur:
        # a question from a chat lands in that chat: only an agent that may ask there
        # (otherwise any agent could name any chat of its recipient)
        if ref.group(2) and _in_chat(cur, ref.group(2), report.agent) is None:
            raise HTTPException(403, "a question from a chat is asked by that chat's agent "
                                     "or a colleague called into it")
        cur.execute(
            "INSERT INTO sn_core.approvals (request_id, kind, task_id, agent, recipient, "
            "  recipient_actor_id, title, text, decide_link, expires_at, status, answer, decided_at, choices, "
            "  mode, assurance, confirmed_by, manifest, desk_id) "
            "VALUES (%(rid)s, 'hitl', %(task)s, %(agent)s, %(recipient)s, %(actor)s, %(title)s, "
            "  %(text)s, %(link)s, %(expires)s::timestamptz, %(status)s, %(answer)s, "
            "  CASE WHEN %(status)s = 'pending' THEN NULL "
            "       WHEN %(status)s = 'expired' THEN LEAST(COALESCE(%(expires)s::timestamptz, now()), now()) "
            "       ELSE COALESCE(%(signed)s::timestamptz, now()) END, %(choices)s, %(mode)s, "
            "  %(assurance)s, CASE WHEN %(withdrawn)s THEN 'task-closed' "
            "                     WHEN %(status)s = 'answered' THEN 'device-key' END, %(manifest)s, %(desk)s) "
            "ON CONFLICT (request_id) DO UPDATE SET "
            "  status = EXCLUDED.status, answer = EXCLUDED.answer, decided_at = EXCLUDED.decided_at, "
            "  confirmed_by = EXCLUDED.confirmed_by, updated_at = now() "
            # a Studio request is settled in the Studio (routes/approvals.py), never by a
            # report, except withdrawn: nobody can answer for a closed task any more
            "WHERE sn_core.approvals.status = 'pending' AND EXCLUDED.status <> 'pending' "
            "  AND (sn_core.approvals.mode = 'device' OR %(withdrawn)s) "
            "RETURNING request_id, status",
            {"rid": report.request_id, "task": int(ref.group(1)) if ref.group(1) else None,
             "desk": ref.group(2), "agent": report.agent,
             "recipient": report.recipient[:200], "actor": report.recipient_actor_id,
             "title": report.title[:500], "text": report.text[:20000], "link": report.link,
             "expires": report.expires_at, "status": status,
             "answer": Json(result.get("answer")) if status == "answered" else None,
             "signed": result.get("signed_at"),
             "choices": Json(choices) if choices else None,
             "mode": report.mode, "assurance": report.assurance, "withdrawn": withdrawn,
             "manifest": Json(manifest) if manifest is not None else None})
        changed = cur.fetchone()
        if changed:
            emit(cur, actor=ACTOR, event_type="approval.changed", entity_type="approval",
                 entity_id=report.request_id,
                 payload={"status": changed["status"], "recipient_actor_id": report.recipient_actor_id})
        # a card or a notice that cannot be written never costs the request
        # itself its place on the person's page: it is tried again next pass
        cur.execute("SAVEPOINT announce")
        try:
            announced = _announce(cur, report.request_id)
            cur.execute("RELEASE SAVEPOINT announce")
        except Exception:
            log.exception("announcing %s failed; tried again on the next report", report.request_id)
            cur.execute("ROLLBACK TO SAVEPOINT announce")
            announced = None
    return {"ok": True, "changed": bool(changed), "status": changed["status"] if changed else None,
            **({"announced": announced} if announced else {})}


def _announce(cur, request_id: str) -> dict | None:
    """The first report of a waiting request puts it in front of the person
    (lib/approval_notice.py), in this transaction: the request is marked
    announced with it, so it is done once. The report comes once the task is the
    person's (deliver.py), so nothing is shown before it may be answered."""
    from lib import approval_notice
    cur.execute("SELECT request_id, agent, recipient_actor_id, title, desk_id FROM sn_core.approvals "
                "WHERE request_id = %s AND status = 'pending' AND announced_at IS NULL FOR UPDATE",
                (request_id,))
    row = cur.fetchone()
    if row is None:
        return None
    origin = _studio_origin()
    done = approval_notice.announce(cur, row, f"{origin}/approvals/{request_id}" if origin else None)
    cur.execute("UPDATE sn_core.approvals SET announced_at = now(), updated_at = now() WHERE request_id = %s",
                (request_id,))
    return done


def _read_outcome(request_id: str, where: str, who: str) -> dict:
    from routes.approvals import _COLS, outcome, settle_expired
    if not REQUEST_ID.fullmatch(request_id):
        raise HTTPException(404, "no such HITL request")
    settle_expired(request_id)
    with cursor() as cur:
        cur.execute(f"SELECT {_COLS} FROM sn_core.approvals WHERE request_id = %s AND " + where,
                    (request_id, who) if who else (request_id,))
        row = cur.fetchone()
    if row is None:
        raise HTTPException(404, "no such HITL request")
    return outcome(row)


@router.get("/approval/{request_id}", dependencies=[Depends(requires("hitl.delivery"))])
def approval_outcome(request_id: str, request: Request):
    """The delivery worker reads a Studio request's outcome each pass (task
    6190); an answered one is delivered to the asking agent the same way as a
    signed answer from the signing page."""
    _delivery_peer(request)
    return _read_outcome(request_id, "mode = 'studio'", "")


@router.get("/answer/{request_id}")
def answer_for_agent(request_id: str, principal: Principal = Depends(requires("messages.send"))):
    """check_human for a Studio request: its state and how it was confirmed,
    for the agent that asked it and nobody else."""
    return _read_outcome(request_id, "agent = %s", principal.username)


def _studio_origin() -> str | None:
    """The Studio's own address, from the console base the node is configured
    with (SN_CONSOLE_URL, e.g. https://studio.<domain>/tasks)."""
    console = os.environ.get("SN_CONSOLE_URL") or None
    if console is None:
        return None   # the route then says so (503); nothing is composed from a guess
    base = urlsplit(console)
    return f"{base.scheme}://{base.netloc}" if base.scheme in ("https", "http") and base.netloc else None


@router.get("/approval-link/{request_id}")
def approval_link(request_id: str, principal: Principal = Depends(requires("messages.send"))):
    """The Studio page of a HITL request, for the agent that asked it to send
    the person (ask_human): the person opens it in the Studio, where
    they read and sign it, instead of the bare decide page. Only the asking
    agent gets it, and only once the delivery worker has reported the request."""
    origin = _studio_origin()
    if origin is None:
        raise HTTPException(503, "this node has no Studio address (SN_CONSOLE_URL)")
    if not REQUEST_ID.fullmatch(request_id):
        raise HTTPException(404, "no Studio link for this request")
    with cursor() as cur:
        cur.execute("SELECT agent FROM sn_core.approvals WHERE request_id = %s", (request_id,))
        row = cur.fetchone()
    if row is None or row["agent"] != principal.username:
        raise HTTPException(404, "no Studio link for this request")
    return {"link": f"{origin}/approvals/{request_id}"}
