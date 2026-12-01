"""Read receipts of a chat: the one writer of sn_core.message_reads.

A person's message in a Studio chat is "read" by an agent once that agent was
given it. That is a fact the node records once, at the moment of handing, in
one table; the chat's history only joins it (routes/desks.py desk_rows). Before
this, "read" was worked out again on every history read from answers, events
and @call states, the sources disagreed, and the rule for what a colleague's
@call carried was written twice (architecture review, 2026-11-28).

The moments, and who reports them here:
  - the gateway gives the chat's agent its turn: POST /api/messages/record-read
    (the chat's agent has then read that message and every earlier one of the
    chat sent to it: its session holds them);
  - the chat's agent's answer is written (record-webchat): the same, for a
    turn the gateway did not report (brin's fast tier answers at once);
  - a colleague's wake claims @calls of a chat (POST /api/agents/{slug}/runtime),
    or the colleague closes one it picked up within a wake already running
    (reply, dismiss, read_thread, a state change): the person's messages the
    call's card carried, and the call row itself when it is the person's
    message (sent to colleagues only).
Taken back:
  - a wake that failed before the agent saw anything (unhand): the reads its
    calls gave, for the calls it left unanswered;
  - a turn that died, or the delivery guard's "not delivered": that message
    (the contract: a message whose turn never ran is never read).

Each change is said on the event log (chat.message_read / chat.message_unread)
on the chat, so its open pages draw the ticks again. The event is a
notification, never the record.
"""
from __future__ import annotations

from collections import defaultdict

from events_emit import emit

#: The person's message `m` whose turn never ran: taken back while queued, died,
#: or marked "not delivered" by the guard, and not answered since (a real end
#: replaces the guard's mark). Its agent never read it, also when a later turn
#: of the chat carried the chat on (the 2026-11-28 review, finding A).
NEVER_SEEN = (
    "EXISTS (SELECT 1 FROM sn_core.messages c WHERE c.thread_id = m.thread_id "
    "  AND c.channel_type = 'web-chat' AND c.direction = 'outbound' "
    "  AND c.metadata->>'answering' = m.id::text "
    "  AND (c.metadata->>'turn_state' IN ('cancelled', 'errored') OR c.metadata ? 'not_delivered')) "
    "AND NOT EXISTS (SELECT 1 FROM sn_core.messages c WHERE c.thread_id = m.thread_id "
    "  AND c.channel_type = 'web-chat' AND c.direction = 'outbound' "
    "  AND c.metadata->>'answering' = m.id::text "
    "  AND c.metadata->>'turn_state' IN ('completed', 'stopped') "
    "  AND NOT (c.metadata ? 'not_delivered'))")


def record(cur, desk: str, agent: str, message_ids, *, ref: str | None = None,
           actor: str = "system:chat-reads") -> list[int]:
    """`agent` was given these person messages of chat `desk` now. Returns the
    ids read for the first time; a message read before keeps its first time."""
    ids = sorted({int(i) for i in message_ids or ()})
    if not ids or not agent or not desk:
        return []
    cur.execute(
        "INSERT INTO sn_core.message_reads (message_id, agent, desk, ref) "
        "SELECT unnest(%s::bigint[]), %s, %s, %s "
        "ON CONFLICT (message_id, agent) DO NOTHING RETURNING message_id",
        (ids, agent, desk, ref))
    fresh = sorted(r["message_id"] for r in cur.fetchall())
    if fresh:
        emit(cur, actor=actor, event_type="chat.message_read", entity_type="desk",
             entity_id=desk, payload={"agent": agent, "message_ids": fresh})
    return fresh


def _forget(cur, agent: str, where: str, params, actor: str) -> None:
    """Delete `agent`'s reads matching `where` and say so on each chat."""
    cur.execute(
        "DELETE FROM sn_core.message_reads WHERE agent = %s AND " + where +
        " RETURNING desk, message_id", (agent, *params))
    per_desk = defaultdict(list)
    for r in cur.fetchall():
        per_desk[r["desk"]].append(r["message_id"])
    for desk, ids in per_desk.items():
        emit(cur, actor=actor, event_type="chat.message_unread", entity_type="desk",
             entity_id=desk, payload={"agent": agent, "message_ids": sorted(ids)})


def chat_agent_given(cur, answering: int, agent: str, *, actor: str) -> list[int]:
    """The chat's agent was given the person's message `answering`: it has read
    it and every earlier message of that chat sent to it, which its session
    carries, except those whose turn never ran (NEVER_SEEN)."""
    cur.execute(
        "SELECT substr(thread_id, 6) AS desk, thread_id FROM sn_core.messages "
        "WHERE id = %s AND channel_type = 'web-chat' AND direction = 'inbound' "
        "  AND thread_id LIKE 'desk:%%'", (answering,))
    asked = cur.fetchone()
    if asked is None:
        return []
    cur.execute(
        "SELECT m.id FROM sn_core.messages m "
        "WHERE m.thread_id = %s AND m.channel_type = 'web-chat' AND m.direction = 'inbound' "
        "  AND m.metadata->>'source' = 'web-chat' AND m.recipient = %s AND m.id <= %s "
        "  AND NOT EXISTS (SELECT 1 FROM sn_core.message_reads r "
        "                   WHERE r.message_id = m.id AND r.agent = %s) "
        "  AND NOT (" + NEVER_SEEN + ")",
        (asked["thread_id"], agent, answering, agent))
    return record(cur, asked["desk"], agent, [r["id"] for r in cur.fetchall()], actor=actor)


def chat_agent_never_saw(cur, answering: int, agent: str, *, actor: str) -> None:
    """The turn of the person's message `answering` died, or the guard marked it
    "not delivered": the read the gateway recorded when it handed the turn on
    is taken back."""
    _forget(cur, agent, "message_id = %s", (answering,), actor)


def _carried(rows) -> dict[str, set[int]]:
    """Per chat, the person's messages these @call rows gave their recipient."""
    per_desk = defaultdict(set)
    for r in rows:
        per_desk[r["desk"]].update(int(i) for i in (r["carried"] or []))
        if r["is_turn"]:
            per_desk[r["desk"]].add(r["id"])
    return per_desk


_CALLS = ("SELECT m.id, ms.status, substr(m.metadata->'origin'->>'conversation', 6) AS desk, "
          "       m.metadata->'carried' AS carried, m.metadata ? 'text' AS is_turn "
          "FROM sn_core.messages m JOIN sn_core.message_state ms ON ms.message_id = m.id "
          "WHERE m.metadata->>'kind' = 'chat' AND m.recipient = %s "
          "  AND m.metadata->'origin'->>'conversation' LIKE 'desk:%%' ")


def calls_taken(cur, agent: str, ids, ref: str | None) -> None:
    """`agent` was given these messages: by its wake's claim (`ref`, so a failed
    wake can take them back), or by closing one it found within a running wake
    (ref None: it answered or dismissed it, it is read for good). Those that
    are @calls of a chat addressed to it carry the person's messages their card
    showed (metadata 'carried', written with the call); a call that is itself
    the person's message (sent to colleagues only, metadata 'text') is read."""
    ids = [int(i) for i in ids or ()]
    if not ids:
        return
    cur.execute(_CALLS + "AND m.id = ANY(%s)", (agent, ids))
    for desk, read in _carried(cur.fetchall()).items():
        record(cur, desk, agent, read, ref=ref, actor="system:agent-runtime")


def take_back(cur, agent: str, ref: str) -> None:
    """The wake `ref` failed. What it was handed and left unanswered (still
    'new') the agent did not see: those reads go. A call the wake did answer
    before it failed keeps its reads (the 2026-11-28 review, finding B)."""
    cur.execute(_CALLS + "AND ms.handed_ref = %s", (agent, ref))
    rows = cur.fetchall()
    back = _carried([r for r in rows if r["status"] == "new"])
    keep = _carried([r for r in rows if r["status"] != "new"])
    gone = sorted({i for desk, ids in back.items() for i in ids - keep.get(desk, set())})
    if gone:
        _forget(cur, agent, "ref = %s AND message_id = ANY(%s)", (ref, gone),
                "system:agent-runtime")
