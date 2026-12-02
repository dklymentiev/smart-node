"""Putting a HITL request in front of the person it asks.

The node does it, once per request, when the delivery worker first reports the
request as waiting: the request as a card in the person's chat with the asking
agent, and a short notice on their phone. The agent only asks (ask_human); it
sends no link and repeats nothing, so the person meets one request in one shape
everywhere, and no agent can show a request that is not one.

The card is the chat object the Studio draws from the node with the person's
own rights (approvals.js): only the request id travels in the message. It is
written as the system relay writes a colleague's answer: a row to the chat that
the message watcher delivers and that wakes nobody (routes/messages.py
_system_relay with calls=False).
"""
from __future__ import annotations

import json
import logging

log = logging.getLogger("core-api.approval-notice")


def _person(cur, actor_id: str):
    """The person a request names as its recipient actor: their login (users.email)
    or their actor id, as routes/approvals.py _mine reads them."""
    cur.execute("SELECT id, tenant_id FROM sn_config.users WHERE (email = %s OR actor_id = %s) "
                "AND active AND archived_at IS NULL ORDER BY id LIMIT 1", (actor_id, actor_id))
    return cur.fetchone()


def _chat_with(cur, user_id: int, agent: str):
    """The person's chat with that agent they last wrote in (a person has one
    chat per conversation); never the System chat. None when they have none."""
    cur.execute(
        "SELECT d.id FROM sn_core.desks d "
        "LEFT JOIN LATERAL (SELECT max(m.received_at) AS t FROM sn_core.messages m "
        "  WHERE m.thread_id = 'desk:' || d.id OR m.recipient = 'desk:' || d.id) last ON true "
        "WHERE d.owner_user_id = %s AND d.status = 'active' AND d.metadata->>'agent' = %s "
        "  AND COALESCE(d.metadata->>'system', '') <> 'true' "
        "ORDER BY GREATEST(d.updated_at, last.t) DESC NULLS LAST LIMIT 1", (user_id, agent))
    row = cur.fetchone()
    return row["id"] if row else None


def card(request_id: str) -> str:
    return "```sn-object\n" + json.dumps({"type": "approval", "id": request_id}) + "\n```"


def notice(agent_title: str, title: str, link: str | None) -> str:
    """Title and the way to it; the request itself is on its page."""
    return f"{agent_title} asks for your decision: {title}" + (f"\n{link}" if link else "")


def announce(cur, row: dict, link: str | None) -> dict:
    """The card and the notice for one waiting request. Written in the caller's
    transaction, which also marks the request announced, so a crash repeats
    both or neither. Says what was done."""
    from routes.messages import _system_relay
    from routes.notifications import queue_telegram

    done = {"card": None, "notice": []}
    person = _person(cur, row["recipient_actor_id"])
    if person is None:
        return done
    # a question asked from a chat goes back into that chat; one on a task, into
    # the person's chat with the agent they last wrote in
    desk = row.get("desk_id") or _chat_with(cur, person["id"], row["agent"])
    if desk is not None:
        # the row says which approval it is (messages are append-only: at insert)
        mid, _ = _system_relay(cur, f"desk:{desk}", None, row["agent"], None, card(row["request_id"]),
                               person["tenant_id"], calls=False, meta={"approval_id": row["request_id"]})
        cur.execute("UPDATE sn_core.desks SET updated_at = now() WHERE id = %s", (desk,))
        done["card"] = mid
    # The notice comes from the asking agent's own Telegram bot, the one the
    # person already talks to it through, so the contact gate checks the grant
    # that agent has to the person (seen 2026-11-29: from the node's own bot
    # every notice was blocked, no agent being bound to it). An agent with no
    # bot of its own sends none: the card and the Approvals page still say it.
    cur.execute("SELECT a.title, ac.instance_ref FROM sn_config.agents a "
                "LEFT JOIN sn_config.agent_channels ac ON ac.agent_id = a.id AND ac.enabled "
                "  AND ac.channel_id = (SELECT id FROM sn_config.channels WHERE slug = 'telegram') "
                "WHERE a.slug = %s", (row["agent"],))
    agent = cur.fetchone()
    bot = ((agent and agent["instance_ref"]) or "").strip()
    if not bot:
        return done
    text = notice(agent["title"] or row["agent"], row["title"] or "a decision", link)
    cur.execute("SELECT address FROM sn_config.user_channels WHERE user_id = %s AND enabled "
                "AND channel_slug = 'telegram'", (person["id"],))
    for ch in cur.fetchall():
        queue_telegram(cur, ch["address"], text, person["tenant_id"], sender=bot, agent=row["agent"])
        done["notice"].append("telegram")
    return done
