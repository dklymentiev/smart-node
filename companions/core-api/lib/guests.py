"""Guests by link: what the owner's calls and the guests' own share."""
import hashlib
import os
import secrets

import httpx

from events_emit import emit

#: A link that works: not switched off, not over, and its agent is there and takes
#: strangers. Asked at every step, so a guest who is already in stops with it.
OPEN = ("l.revoked_at IS NULL AND l.expires_at > now() AND a.enabled "
        "AND a.archived_at IS NULL AND a.accepts_strangers")

#: A guest's login only looks like an address: no mail reaches it.
NO_MAIL = "@guest.invalid"


def digest(token: str) -> str:
    return "sha256:" + hashlib.sha256(token.encode()).hexdigest()


def new_token() -> str:
    return secrets.token_urlsafe(32)


def clean(name, longest: int = 40) -> str:
    """What a stranger calls themselves, as a label: one short line."""
    line = "".join(c if c.isprintable() else " " for c in str(name or ""))
    return " ".join(line.split())[:longest].strip() or "Guest"


def new_chat(cur, tenant_id: int, user_id: int, agent: str, title: str) -> str:
    cur.execute(
        "INSERT INTO sn_core.desks (tenant_id, owner_user_id, title, metadata) VALUES "
        "(%s, %s, %s, jsonb_build_object('agent', %s::text, 'read_upto', now())) RETURNING id",
        (tenant_id, user_id, title, agent))
    return str(cur.fetchone()["id"])


def enter(cur, token: str, name) -> dict | None:
    """A new guest: the account, the chat and the key at once, or None when the link
    lets nobody in. The link's row is locked, so the places are counted one by one."""
    cur.execute(
        "SELECT l.id, l.tenant_id, l.max_guests, a.slug, a.title FROM sn_config.guest_links l "
        f"JOIN sn_config.agents a ON a.id = l.agent_id WHERE l.token = %s AND {OPEN} FOR UPDATE OF l",
        (digest(token),))
    link = cur.fetchone()
    if link is None:
        return None
    cur.execute("SELECT count(*) AS n FROM sn_config.guest_keys WHERE link_id = %s", (link["id"],))
    if cur.fetchone()["n"] >= link["max_guests"]:
        return None     # no record: a stranger could grow the journal without end
    handle, label, key = "guest-" + secrets.token_hex(8), clean(name), new_token()
    cur.execute(
        "INSERT INTO sn_config.users (tenant_id, email, name, role, handle) "
        "VALUES (%s, %s, %s, 'guest', %s) RETURNING id",
        (link["tenant_id"], handle + NO_MAIL, label, handle))
    user = cur.fetchone()["id"]
    chat = new_chat(cur, link["tenant_id"], user, link["slug"], label)
    cur.execute("INSERT INTO sn_config.guest_keys (link_id, user_id, key, desk_id) VALUES (%s, %s, %s, %s)",
                (link["id"], user, digest(key), chat))
    emit(cur, actor="component:core-api", event_type="guest.entered", entity_type="guest_link",
         entity_id=str(link["id"]), payload={"guest": handle, "agent": link["slug"], "desk": chat})
    return {"key": key, "chat": chat, "agent": link["title"]}


def holder(cur, key: str) -> dict | None:
    """Whose key this is: everything a guest's call acts on comes from here."""
    cur.execute(
        "SELECT k.id, k.link_id, k.user_id, k.desk_id::text AS chat, u.handle, u.name, u.tenant_id, a.slug, "
        "       a.title, l.message_length, l.messages_per_minute, l.messages_per_day "
        "FROM sn_config.guest_keys k JOIN sn_config.guest_links l ON l.id = k.link_id "
        "JOIN sn_config.agents a ON a.id = l.agent_id JOIN sn_config.users u ON u.id = k.user_id "
        f"WHERE k.key = %s AND u.active AND u.archived_at IS NULL AND {OPEN}", (digest(key),))
    return cur.fetchone()


def count(cur, guest: dict) -> str | None:
    """Count one message; the limit it would pass, or None. Each counter is one UPDATE,
    so two messages at once cannot both take the last place."""
    cur.execute(
        "UPDATE sn_config.guest_keys SET said = CASE WHEN said_at = date_trunc('minute', now()) THEN said + 1 ELSE 1 END, "
        "said_at = date_trunc('minute', now()) "
        "WHERE id = %s AND (said_at <> date_trunc('minute', now()) OR said < %s) RETURNING id",
        (guest["id"], guest["messages_per_minute"]))
    if cur.fetchone() is None:
        return "minute"
    cur.execute(
        "UPDATE sn_config.guest_links SET said = CASE WHEN said_on = current_date THEN said + 1 ELSE 1 END, "
        "said_on = current_date WHERE id = %s AND (said_on <> current_date OR said < %s) RETURNING id",
        (guest["link_id"], guest["messages_per_day"]))
    return None if cur.fetchone() else "day"


#: A chat with a person's message that has no end yet: a turn runs or waits.
WAITING = ("EXISTS (SELECT 1 FROM sn_core.messages m WHERE m.thread_id = 'desk:' || d.id "
           "AND m.channel_type = 'web-chat' AND m.direction = 'inbound' AND m.received_at > now() - interval '1 day' "
           "AND NOT EXISTS (SELECT 1 FROM sn_core.messages o WHERE o.thread_id = m.thread_id "
           "  AND o.direction = 'outbound' AND o.metadata->>'answering' = m.id::text))")

#: An agent's words to the person that are written but not delivered yet: "one moment, I am asking" outlives its turn by a second or more.
ON_THE_WAY = ("EXISTS (SELECT 1 FROM sn_core.messages m JOIN sn_core.message_state s ON s.message_id = m.id AND s.status IN ('new', 'routed') "
              "WHERE m.recipient = 'desk:' || d.id AND m.channel_type = 'internal' AND m.direction = 'inbound' AND m.received_at > now() - interval '1 minute')")


def ask_brin(path: str, body: dict, timeout: float = 15.0) -> httpx.Response:
    """core-api speaks to brin itself: the node's key is never outside the node's services."""
    return httpx.post(os.environ["BRIN_URL"].rstrip("/") + path, json=body, timeout=timeout,
                      headers={"X-API-Key": os.environ["BRIN_API_KEY"]})
