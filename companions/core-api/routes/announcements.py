"""Announcements: what agents must know in every conversation at once, while it is true.

An agent that serves many people works each conversation in a context of its own, so a
letter reaches one of them. An announcement is not a letter: it wakes nobody and wants no
answer. brin puts what is true now into every turn of the agents it is for, whoever the
turn is with. Whoever knows the fact (a person, a program of the node's owner) puts it up
under a name of its own, changes it under the same name, and takes it down. No agent has a
tool for it. An internal one is not given to a turn with a guest: what the model does not
have it cannot be talked into telling.
"""
from datetime import datetime, timezone
from typing import Annotated, Literal

from fastapi import APIRouter, Depends, HTTPException, Path
from pydantic import BaseModel, Field

from auth import Principal, get_principal, require_session
from db import cursor
from events_emit import emit
from permissions import requires

router = APIRouter(prefix="/api/announcements", tags=["announcements"])
Name = Path(min_length=1, max_length=80, pattern=r"^[a-z0-9][a-z0-9._-]*$")
MOST = 50      # at once: every one of them takes room in every turn of its agents


class AnnouncementIn(BaseModel):
    agents: Annotated[list[str], Field(min_length=1, max_length=100)] | Literal["all"]
    body: str = Field(min_length=1, max_length=500)
    visibility: Literal["internal", "public"] = "internal"      # public: the agents may tell it to guests
    until: datetime | None = None      # with an offset; empty: until it is taken down


@router.put("/{name}", dependencies=[Depends(requires("announcements.write"))])
def put_up(body: AnnouncementIn, name: str = Name, principal: Principal = Depends(require_session)):
    if body.until and (body.until.tzinfo is None or body.until <= datetime.now(timezone.utc)):
        raise HTTPException(400, "until needs a time zone and must be in the future")
    text, agents = " ".join(body.body.split()), None if body.agents == "all" else sorted(set(body.agents))
    if not text:
        raise HTTPException(400, "the announcement is empty")
    with cursor(commit=True) as cur:
        cur.execute("SELECT s AS slug FROM unnest(%s::text[]) s WHERE NOT EXISTS (SELECT 1 FROM sn_config.agents a "
                    "WHERE a.slug = s AND a.archived_at IS NULL AND (a.tenant_id IS NULL OR a.tenant_id = %s))",
                    (agents, principal.tenant_id))
        if unknown := [r["slug"] for r in cur.fetchall()]:
            raise HTTPException(404, "agent not found: " + ", ".join(unknown))
        cur.execute("DELETE FROM sn_core.announcements WHERE tenant_id = %s AND until <= now()", (principal.tenant_id,))
        cur.execute("SELECT count(*) AS n FROM sn_core.announcements WHERE tenant_id = %s AND name <> %s", (principal.tenant_id, name))
        if cur.fetchone()["n"] >= MOST:
            raise HTTPException(409, f"{MOST} announcements are up already: take one down first")
        cur.execute("INSERT INTO sn_core.announcements AS n (tenant_id, name, agents, body, visibility, until, created_by) "
                    "VALUES (%s, %s, %s, %s, %s, %s, %s) ON CONFLICT (tenant_id, name) DO UPDATE "
                    "SET agents = EXCLUDED.agents, body = EXCLUDED.body, visibility = EXCLUDED.visibility, until = EXCLUDED.until, created_by = EXCLUDED.created_by "
                    "WHERE (n.agents, n.body, n.visibility, n.until) IS DISTINCT FROM (EXCLUDED.agents, EXCLUDED.body, EXCLUDED.visibility, EXCLUDED.until) RETURNING id",
                    (principal.tenant_id, name, agents, text, body.visibility, body.until, principal.username))
        changed = cur.fetchone()
        if changed:
            emit(cur, actor=principal.actor_id or f"user:{principal.username}", event_type="announcement.put_up",
                 entity_type="announcement", entity_id=str(changed["id"]),
                 payload={"name": name, "agents": agents or "all", "body": text, "visibility": body.visibility,
                          "until": body.until.isoformat() if body.until else None})
    return {"name": name, "visibility": body.visibility, "changed": bool(changed)}


@router.get("", dependencies=[Depends(requires("announcements.read"))])
def now(public: bool = False, principal: Principal = Depends(get_principal)):
    """True now; public: only what a guest may learn. A person who administers the node gets all of
    them, anybody else only what is for them: an agent too, whatever its role."""
    sees_all = principal.role in ("super-admin", "admin") and principal.actor_kind != "agent"
    own = None if sees_all else principal.username
    with cursor() as cur:
        cur.execute("SELECT name, coalesce(to_jsonb(agents), '\"all\"') AS agents, body, visibility, until, created_by, updated_at FROM sn_core.announcements "
                    "WHERE tenant_id = %s AND (until IS NULL OR until > now()) AND (%s::text IS NULL OR agents IS NULL OR %s = ANY(agents)) "
                    "AND (NOT %s OR visibility = 'public') "
                    "ORDER BY created_at, id", (principal.tenant_id, own, own, public))
        return {"announcements": cur.fetchall()}


@router.delete("/{name}", dependencies=[Depends(requires("announcements.write"))])
def take_down(name: str = Name, principal: Principal = Depends(require_session)):
    with cursor(commit=True) as cur:
        cur.execute("DELETE FROM sn_core.announcements WHERE tenant_id = %s AND name = %s RETURNING id", (principal.tenant_id, name))
        gone = cur.fetchone()
        if gone:
            emit(cur, actor=principal.actor_id or f"user:{principal.username}", event_type="announcement.taken_down",
                 entity_type="announcement", entity_id=str(gone["id"]), payload={"name": name})
    return {"name": name, "changed": bool(gone)}
