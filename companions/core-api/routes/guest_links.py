"""The owner's side of guest links: make one, see them, switch one off."""
import logging
import os
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone

import httpx
from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field

from auth import Principal, require_session
from db import cursor
from events_emit import emit
from lib import guests
from permissions import requires

log = logging.getLogger("core-api.guest-links")
router = APIRouter(prefix="/api/guest-links", tags=["guests"])


class LinkCreate(BaseModel):
    agent: str
    name: str = Field(min_length=1, max_length=80)
    days: int = Field(default=7, ge=1, le=365)
    max_guests: int = Field(default=30, ge=1, le=5000)
    messages_per_day: int = Field(default=500, ge=1, le=100_000)
    messages_per_minute: int = Field(default=6, ge=1, le=60)
    message_length: int = Field(default=1000, ge=1, le=8000)


@router.post("", status_code=201, dependencies=[Depends(requires("guest_links.write"))])
def create_link(body: LinkCreate, principal: Principal = Depends(require_session)):
    """The token is shown here once; the node keeps only its digest."""
    token = guests.new_token()
    until = datetime.now(timezone.utc) + timedelta(days=body.days)
    with cursor(commit=True) as cur:
        cur.execute("SELECT id, accepts_strangers FROM sn_config.agents WHERE slug = %s AND enabled "
                    "AND archived_at IS NULL AND (tenant_id IS NULL OR tenant_id = %s)",
                    (body.agent, principal.tenant_id))
        agent = cur.fetchone()
        if agent is None:
            raise HTTPException(404, f"agent not found: {body.agent}")
        if not agent["accepts_strangers"]:
            raise HTTPException(409, "This agent does not talk to strangers. Turn on \"Accepts strangers\" first.")
        cur.execute(
            "INSERT INTO sn_config.guest_links (tenant_id, agent_id, name, token, created_by, expires_at, "
            "max_guests, messages_per_day, messages_per_minute, message_length) "
            "VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s) RETURNING id",
            (principal.tenant_id, agent["id"], body.name.strip(), guests.digest(token), principal.user_id, until,
             body.max_guests, body.messages_per_day, body.messages_per_minute, body.message_length))
        link = cur.fetchone()["id"]
        emit(cur, actor=principal.actor_id or f"user:{principal.username}", event_type="guest_link.created",
             entity_type="guest_link", entity_id=str(link),
             payload={"agent": body.agent, "expires_at": until.isoformat(), "max_guests": body.max_guests})
    door = os.environ.get("GUEST_PUBLIC_URL", "")
    # after the #: a browser sends that part to no server, so it is in no log
    return {"id": link, "token": token, "url": f"{door}/#{token}" if door else None, "expires_at": until}


@router.get("", dependencies=[Depends(requires("guest_links.read"))])
def list_links(agent: str | None = None, principal: Principal = Depends(require_session)):
    with cursor() as cur:
        cur.execute(
            "SELECT l.id, a.slug AS agent, l.name, l.created_at, l.expires_at, l.revoked_at, l.max_guests, "
            f"      l.messages_per_day, l.messages_per_minute, l.message_length, ({guests.OPEN}) AS open, "
            "       (SELECT count(*) FROM sn_config.guest_keys k WHERE k.link_id = l.id) AS guests, "
            "       CASE WHEN l.said_on = current_date THEN l.said ELSE 0 END AS messages_today "
            "FROM sn_config.guest_links l JOIN sn_config.agents a ON a.id = l.agent_id "
            "WHERE l.tenant_id = %s AND (%s::text IS NULL OR a.slug = %s) ORDER BY l.id DESC",
            (principal.tenant_id, agent, agent))
        return {"links": cur.fetchall(), "door": os.environ.get("GUEST_PUBLIC_URL") or None}


@router.delete("/{link_id}", dependencies=[Depends(requires("guest_links.write"))])
def switch_off(link_id: int, principal: Principal = Depends(require_session)):
    """Nobody comes in, nobody inside can write, and what runs for them is stopped. The
    chats stay for the owner to read."""
    who = principal.actor_id or f"user:{principal.username}"
    with cursor(commit=True) as cur:
        cur.execute("UPDATE sn_config.guest_links SET revoked_at = coalesce(revoked_at, now()) "
                    "WHERE id = %s AND tenant_id = %s RETURNING agent_id", (link_id, principal.tenant_id))
        link = cur.fetchone()
        if link is None:
            raise HTTPException(404, "link not found")
        cur.execute("UPDATE sn_config.users SET active = false, archived_at = coalesce(archived_at, now()) "
                    "WHERE id IN (SELECT user_id FROM sn_config.guest_keys WHERE link_id = %s)", (link_id,))
        out = cur.rowcount
        cur.execute("SELECT d.id::text AS chat, a.slug FROM sn_config.guest_keys k JOIN sn_core.desks d "
                    "ON d.owner_user_id = k.user_id, sn_config.agents a "
                    f"WHERE k.link_id = %s AND a.id = %s AND {guests.WAITING}", (link_id, link["agent_id"]))
        running = cur.fetchall()
        emit(cur, actor=who, event_type="guest_link.revoked", entity_type="guest_link", entity_id=str(link_id),
             payload={"guests": out, "running": len(running)})

    def stop(chat):
        try:
            return guests.ask_brin(f"/api/desks/{chat['chat']}/stop",
                                   {"requested_by": principal.username, "agent": chat["slug"]}).status_code < 400
        except (httpx.HTTPError, KeyError) as e:
            log.warning("a guest's turn was not stopped: %s", type(e).__name__)
            return False
    with ThreadPoolExecutor(8) as pool:
        stopped = sum(pool.map(stop, running))
    return {"id": link_id, "guests": out, "running": len(running), "stopped": stopped}
