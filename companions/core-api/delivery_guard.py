"""The delivery guard: every person message in a Studio chat gets an outcome.

The chat contract (docs/chat-contract.md, invariant 1) promises one outcome for
every message the person sends: an answer, a silence, a stop, an error, a
cancel, or "not delivered", never nothing. The paths that write an outcome live
in the gateway and in brin, and a message lost between them (a restart of
either, a session retired under it, a turn that died before its end was
written) had none: the person saw "working" and then silence.

This pass is the one guard for all of those. It reads only the bus, so a
restart loses nothing: a person's message with no outcome, older than
GUARD_AFTER, whose chat the gateway does not report at work (a turn running or
queued), is given "not delivered" in the chat, once. A pass that cannot read
the gateway marks nothing: an unknown is never taken for "not working".

It also counts, once a day, what the contract measures (section 6): messages,
messages with no outcome, "not delivered", duplicates, and the time from a
message to its turn's start. The numbers go to the event log as
chat.daily_numbers.
"""
import asyncio
import json
import logging
import os
import urllib.request

from db import cursor
from events_emit import emit

log = logging.getLogger("core-api.delivery-guard")

#: How long a message may have no outcome while nothing works on it.
GUARD_AFTER = "2 minutes"
#: How far back the guard looks: older messages were before it existed.
LOOKBACK = "24 hours"
#: What the chat shows (chat contract, section 3.2).
NOT_DELIVERED = ("This message was not delivered: the agent did not take it, and the node "
                 "has no turn working on it. Please send it again.")

_PERSON = ("m.channel_type = 'web-chat' AND m.direction = 'inbound' "
           "AND m.metadata->>'source' = 'web-chat' AND m.metadata ? 'at_send'")
_NO_OUTCOME = ("NOT EXISTS (SELECT 1 FROM sn_core.messages a "
               "WHERE a.channel_type = 'web-chat' AND a.direction = 'outbound' "
               "AND a.metadata->>'answering' = m.id::text)")


def gateway_desks_at_work():
    """The chats the gateway reports at work (a turn running or queued), or None
    when it cannot be read."""
    url = os.environ.get("AI_GATEWAY_URL", "http://127.0.0.1:8000").rstrip("/")
    try:
        with urllib.request.urlopen(url + "/api/v1/sessions/desks-in-progress", timeout=5) as r:
            data = json.loads(r.read() or b"{}")
        return {str(d.get("desk_id")) for d in (data.get("desks") or []) if d.get("desk_id")}
    except Exception as e:  # noqa: BLE001 -- an unknown is never "not working"
        log.warning("delivery guard: gateway not readable (%s); nothing marked this pass", e)
        return None


#: Turn events: one starts a turn, these end it (brin, every chat turn, whoever runs it).
_TURN_ENDS = ("agent.turn_completed", "agent.turn_failed", "agent.turn_stopped",
              "agent.turn_cancelled")


def turns_at_work(cur) -> set:
    """The chats with a turn brin started and has not ended, younger than the
    turn limit plus a minute (brin's own lease). The gateway does not see every
    turn: an agent on an HTTP model runs its tools inside brin, and a running
    HTTP-model turn is not in the gateway's list. Taken for "nothing works on
    it", such a turn got "not delivered" and its real answer was dropped (review
    round 3). A turn brin never ended (a restart) stops counting at the limit."""
    cur.execute("SELECT max(value) AS s FROM sn_config.limit_profiles "
                "WHERE code = 'turn_seconds' AND period = 'turn'")
    row = cur.fetchone()
    lease = (float(row["s"]) if row and row["s"] is not None else 1800.0) + 60.0
    cur.execute(
        "SELECT DISTINCT s.entity_id AS desk FROM sn_core.events s "
        "WHERE s.event_type = 'agent.turn_started' AND s.entity_type = 'desk' "
        "  AND s.ts > now() - make_interval(secs => %s) "
        "  AND NOT EXISTS (SELECT 1 FROM sn_core.events e "
        "    WHERE e.event_type = ANY(%s) AND e.entity_type = 'desk' "
        "      AND e.entity_id = s.entity_id AND e.ts >= s.ts "
        "      AND e.payload->>'turn_id' = s.payload->>'turn_id')",
        (lease, list(_TURN_ENDS)))
    return {str(r["desk"]) for r in cur.fetchall()}


def sweep(cur, live=gateway_desks_at_work) -> int:
    """One pass: "not delivered" for each person message that has no outcome
    and nothing working on it. Returns how many were marked."""
    from routes.messages import _WebchatRecord, _WebchatTurn, _record_answer
    cur.execute("SET LOCAL search_path TO sn_core, sn_config, public")
    cur.execute(
        "SELECT m.id, m.recipient AS agent, m.metadata->>'desk' AS desk "
        "FROM sn_core.messages m WHERE " + _PERSON + " "
        "AND m.received_at < now() - %(after)s::interval "
        "AND m.received_at > now() - %(back)s::interval AND " + _NO_OUTCOME + " ORDER BY m.id",
        {"after": GUARD_AFTER, "back": LOOKBACK})
    rows = cur.fetchall()
    if not rows:
        return 0
    at_work = live()
    if at_work is None:
        return 0
    # what the gateway runs or queues, and every turn brin started and has not ended
    at_work = set(at_work) | turns_at_work(cur)
    marked = 0
    for r in rows:
        desk = r["desk"] or ""
        if desk in at_work:
            continue
        body = _WebchatRecord(session_id=desk, agent=r["agent"], answering=r["id"],
                              turn_state="errored",
                              failure={"code": "failed", "reason": "no outcome was recorded: the turn was lost, "
                                       "for example when the node restarted"},
                              turns=[_WebchatTurn(role="assistant", text=NOT_DELIVERED)])
        out = _record_answer(cur, body, r["agent"], body.turns, extra={"not_delivered": True})
        if out.get("recorded"):
            marked += 1
            # the open chat reads its history again at once (an agent.* event with the desk)
            emit(cur, actor="component:delivery-guard", event_type="agent.turn_failed",
                 entity_type="agent", entity_id=r["agent"],
                 payload={"desk": desk, "message_id": r["id"], "not_delivered": True})
    return marked


def daily_numbers(cur, hours: int = 24) -> dict:
    """What the contract measures, over the last `hours`."""
    span = "%d hours" % int(hours)
    cur.execute(
        "SELECT "
        " (SELECT count(*) FROM sn_core.messages m WHERE " + _PERSON + " "
        "   AND m.received_at > now() - %(span)s::interval) AS messages, "
        " (SELECT count(*) FROM sn_core.messages m WHERE " + _PERSON + " "
        "   AND m.received_at > now() - %(span)s::interval "
        "   AND m.received_at < now() - %(after)s::interval AND " + _NO_OUTCOME + ") AS without_outcome, "
        " (SELECT count(*) FROM sn_core.messages a WHERE a.channel_type = 'web-chat' "
        "   AND a.direction = 'outbound' AND a.metadata->>'not_delivered' = 'true' "
        "   AND a.received_at > now() - %(span)s::interval) AS not_delivered, "
        " (SELECT COALESCE(sum(n - 1), 0) FROM (SELECT count(*) AS n FROM sn_core.messages m "
        "   WHERE " + _PERSON + " AND m.received_at > now() - %(span)s::interval "
        "   AND m.metadata ? 'client_turn_id' "
        "   GROUP BY m.thread_id, m.metadata->>'client_turn_id' HAVING count(*) > 1) d) AS duplicates",
        {"span": span, "after": GUARD_AFTER})
    row = cur.fetchone()
    n = {k: int(row[k]) for k in ("messages", "without_outcome", "not_delivered", "duplicates")}
    # the time from a message to its turn's start (agent.turn_started on its chat)
    cur.execute(
        "SELECT percentile_cont(0.5) WITHIN GROUP (ORDER BY s) AS p50, max(s) AS worst FROM ("
        "  SELECT extract(epoch FROM (SELECT min(e.ts) FROM sn_core.events e "
        "    WHERE e.event_type = 'agent.turn_started' AND e.payload->>'desk' = m.metadata->>'desk' "
        "      AND e.ts >= m.received_at - interval '5 seconds' "
        "      AND e.ts < m.received_at + interval '10 minutes') - m.received_at) AS s "
        "  FROM sn_core.messages m WHERE " + _PERSON + " "
        "    AND m.received_at > now() - %(span)s::interval) t WHERE s IS NOT NULL",
        {"span": span})
    t = cur.fetchone()
    n["turn_start_p50_s"] = round(float(t["p50"]), 1) if t and t["p50"] is not None else None
    n["turn_start_worst_s"] = round(float(t["worst"]), 1) if t and t["worst"] is not None else None
    return n


def _pass() -> int:
    with cursor(commit=True) as cur:
        return sweep(cur)


def _daily() -> None:
    with cursor(commit=True) as cur:
        cur.execute("SELECT 1 FROM sn_core.events WHERE event_type = 'chat.daily_numbers' "
                    "AND ts > now() - interval '23 hours' LIMIT 1")
        if cur.fetchone() is not None:
            return
        n = daily_numbers(cur)
        emit(cur, actor="component:delivery-guard", event_type="chat.daily_numbers",
             entity_type="service", entity_id="core-api", payload=n)
        log.info("chat daily numbers: %s", n)


async def guard_loop(interval: float = 30.0):
    while True:
        try:
            marked = await asyncio.to_thread(_pass)
            if marked:
                log.warning("delivery guard: %d message(s) marked not delivered", marked)
            await asyncio.to_thread(_daily)
        except Exception:
            log.exception("delivery guard: pass failed")
        await asyncio.sleep(interval)
