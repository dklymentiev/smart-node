"""What arrived in a chat since its agent last answered.

The chat's agent saw only its own session: the person's turns and its own
answers. A colleague's answer relayed into the chat, a reminder, a message the
person sent to one colleague: all of it was on the screen and not in the
agent's context (Milo did not see Jess's answer, 2026-11-25). The tail is
that difference, read from the chat itself (desk_history): every row since
the agent's last seen mark that did not reach it as a turn, each with the
sender the node recorded, never the sender a text claims.
"""

from __future__ import annotations

import json
import uuid

import pytest

from disposable_pg import disposable_database


@pytest.fixture(scope="module")
def db():
    with disposable_database() as sql:
        yield sql


@pytest.fixture
def chat(db):
    import db as dbmod

    desk = str(uuid.uuid4())
    tenant = int(db("SELECT min(id) FROM sn_config.tenants"))
    db(f"INSERT INTO sn_core.desks (id, tenant_id, owner_user_id, metadata) VALUES "
       f"('{desk}', {tenant}, (SELECT min(id) FROM sn_config.users), '{{\"agent\": \"milo\"}}')")

    def row(channel, direction, sender, recipient, content, minute, meta=None, prov=None,
            thread=None):
        with dbmod.cursor(commit=True) as cur:
            cur.execute("SET LOCAL search_path TO sn_core, sn_config, public")
            cur.execute(
                "INSERT INTO sn_core.messages (channel_type, channel_id, external_id, thread_id, "
                " direction, sender, recipient, content, content_type, metadata, provenance_chain, "
                " tenant_id, received_at) "
                "VALUES (%s, %s, %s, %s, %s, %s, %s, %s, 'text/plain', %s, %s, %s, "
                " '2026-11-25 10:00+00'::timestamptz + make_interval(mins => %s)) RETURNING id",
                (channel, "web:owner", f"<{uuid.uuid4()}@t>", thread or f"desk:{desk}", direction,
                 sender, recipient, content, json.dumps(meta or {}),
                 json.dumps(prov or {}), tenant, minute))
            mid = cur.fetchone()["id"]
            cur.execute("UPDATE sn_core.message_state SET status = 'processed' WHERE message_id = %s", (mid,))
            return mid

    def person(text, minute, **meta):
        return row("web-chat", "inbound", "web:owner", "milo", text, minute,
                   {"source": "web-chat", "desk": desk, "at_send": True, **meta})

    def answer(text, minute, who="milo"):
        return row("web-chat", "outbound", who, "web:owner", text, minute,
                   {"source": "web-chat", "desk": desk, "turn_state": "completed", "tools": []})

    def relay(text, minute, answered_by):
        return row("internal", "inbound", "system", f"desk:{desk}", text, minute,
                   {"source": "system-relay"}, {"answered_by": answered_by})

    return desk, person, answer, relay, row


def _tail(desk, agent="milo"):
    from routes.desks import chat_tail
    return chat_tail(desk, agent)


def test_a_colleagues_answer_reaches_the_chats_agent_named_by_the_node(chat):
    desk, person, answer, relay, _ = chat
    person("ask jess about the 5th", 0)
    answer("I asked Jess.", 1)
    relay("Answer from john:\n\nfree on the 5th", 2, answered_by="jess")
    got = _tail(desk)
    assert [(r["author"], r["content"]) for r in got["rows"]] == [
        ("jess", "free on the 5th")], "the node's sender, not the one the text names"


def test_what_reached_the_agent_as_its_turn_is_not_repeated(chat):
    desk, person, answer, relay, _ = chat
    person("hello", 0)
    answer("hi", 1)
    assert _tail(desk)["rows"] == []


def test_the_tail_starts_after_what_the_agent_last_saw(chat):
    desk, person, answer, relay, _ = chat
    relay("old news", 0, answered_by="jess")
    person("next question", 5, seen_up_to="2026-11-25T10:01:00+00:00")
    answer("ok", 6)
    relay("new news", 8, answered_by="theo")
    assert [r["content"] for r in _tail(desk)["rows"]] == ["new news"]


def test_without_a_mark_the_tail_starts_after_the_agents_last_answer(chat):
    desk, person, answer, relay, _ = chat
    relay("before", 0, answered_by="jess")
    person("q", 1)
    answer("a", 2)
    relay("after", 3, answered_by="jess")
    assert [r["content"] for r in _tail(desk)["rows"]] == ["after"]


def test_a_message_the_person_sent_to_one_colleague_is_in_the_tail(chat, db):
    desk, person, answer, relay, row = chat
    login = db("SELECT email FROM sn_config.users WHERE id = (SELECT min(id) FROM sn_config.users)")
    answer("earlier", 0)
    row("internal", "inbound", "admin", "jess", "card", 1,
        {"kind": "chat", "direct": "true", "text": "@jess are you free?",
         "origin": {"conversation": f"desk:{desk}"}}, thread="<x@t>")
    got = _tail(desk)["rows"]
    # the person by their login, as the card names them (review pass 3)
    assert [(r["author"], r["content"]) for r in got] == [(login or "the person", "@jess are you free?")]


def test_the_mark_covers_everything_seen_including_the_agents_own_rows(chat):
    desk, person, answer, relay, _ = chat
    person("q", 0)
    answer("a", 4)
    got = _tail(desk)
    from datetime import datetime, timezone
    assert got["rows"] == []
    assert datetime.fromisoformat(got["upto"]) == datetime(2026, 11, 25, 10, 4, tzinfo=timezone.utc)


def test_a_long_backlog_is_cut_to_the_newest_and_says_so(chat):
    desk, person, answer, relay, _ = chat
    answer("start", 0)
    for i in range(14):
        relay(f"note {i}", 1 + i, answered_by="jess")
    got = _tail(desk)
    assert [r["content"] for r in got["rows"]] == [f"note {i}" for i in range(4, 14)]
    assert got["omitted"] == 4


def test_the_tail_of_a_chat_without_an_agent_answer_is_everything_from_others(chat):
    desk, person, answer, relay, _ = chat
    relay("first", 0, answered_by="jess")
    assert [r["content"] for r in _tail(desk)["rows"]] == ["first"]


def test_a_message_recorded_when_sent_keeps_the_mark_it_was_given(chat):
    """record-webchat stores seen_up_to on the person's row: what the agent was
    shown with this message (brin passes it)."""
    import inspect
    from routes import messages
    assert "seen_up_to" in inspect.getsource(messages._WebchatRecord)
    assert "seen_up_to" in inspect.getsource(messages.record_webchat)


def test_the_tail_route_is_for_node_services_only():
    from routes import desks
    from permissions import route_permission
    route = next(r for r in desks.router.routes if r.path == "/api/desks/{desk_id}/tail")
    assert route_permission(route)[0] == "internal.desks.tail.read"
    from permissions import TRUSTED_ORIGIN_PERMISSIONS
    assert "internal.desks.tail.read" in TRUSTED_ORIGIN_PERMISSIONS


def test_a_turn_the_agent_never_ran_does_not_move_its_mark(chat):
    """The mark was written when the message was sent: a turn taken back or one
    that died moved it anyway, and what came before was never shown to the
    agent (code review, 2026-11-27)."""
    desk, person, answer, relay, row = chat
    person("first", 100, seen_up_to="2026-11-25T11:39:00+00:00")
    answer("ok", 101)
    relay("the stock is 42", 102, answered_by="theo")
    gone = person("second", 103, seen_up_to="2026-11-25T11:42:00+00:00")
    row("web-chat", "outbound", "milo", "web:owner", "Cancelled before the agent read it.", 104,
        {"source": "web-chat", "desk": desk, "answering": str(gone), "turn_state": "cancelled"})
    assert "the stock is 42" in [r["content"] for r in _tail(desk)["rows"]]


# --- code review pass 3 (2026-11-27): one reading of a row, one person name ----

def test_an_old_relay_is_read_once_for_every_reader(chat):
    """A relay from before the record names its colleague in its first line
    only. The node reads that line where the rows are read; the Studio, the
    tail and the card get the colleague's words and name, no pattern of their
    own."""
    import db as dbmod
    from routes.desks import desk_rows
    desk, person, answer, relay, row = chat
    row("internal", "inbound", "system", f"desk:{desk}", "Answer from Theo:\n\n18 lb", 1,
        {"source": "system-relay"})
    relay("Answer from john:\n\nfree on the 5th", 2, answered_by="jess")
    with dbmod.cursor() as cur:
        cur.execute("SELECT tenant_id FROM sn_core.desks WHERE id = %s::uuid", (desk,))
        rows = desk_rows(cur, desk, cur.fetchone()["tenant_id"])
    assert [(r["author"], r["content"]) for r in rows] == [
        ("theo", "18 lb"), ("jess", "free on the 5th")], "the record first, the line when none"


def test_the_tail_names_the_person_as_the_card_does(chat, db):
    desk, person, answer, relay, row = chat
    login = db("SELECT email FROM sn_config.users WHERE id = (SELECT min(id) FROM sn_config.users)")
    row("internal", "inbound", "web:owner", "jess", "x", 1,
        {"kind": "chat", "reason": "mentioned", "direct": True, "text": "jess, the 5th?",
         "origin": {"conversation": f"desk:{desk}"}})
    got = _tail(desk)["rows"]
    assert [(r["author"], r["content"]) for r in got] == [(login or "the person", "jess, the 5th?")]


def test_the_at_rule_names_no_agent():
    from routes.desks import AT_RULE
    assert "@" in AT_RULE and "@theo" not in AT_RULE.lower()


def test_an_agents_silence_is_marked_by_the_node(chat):
    """NO_REPLY is never drawn. The node marks it on the row: the Studio read it
    out of the bubble's text, the copy menu's words were in that text, and
    "NO_REPLY" was drawn as Milo's message (2026-11-27)."""
    import db as dbmod
    from routes.desks import desk_rows
    desk, person, answer, relay, row = chat
    answer("NO_REPLY", 1)
    relay("Answer from theo:\n\nNO_REPLY.", 2, answered_by="theo")
    answer("here it is", 3)
    with dbmod.cursor() as cur:
        cur.execute("SELECT tenant_id FROM sn_core.desks WHERE id = %s::uuid", (desk,))
        rows = desk_rows(cur, desk, cur.fetchone()["tenant_id"])
    assert [(r["content"], bool(r.get("silent"))) for r in rows] == [
        ("NO_REPLY", True), ("NO_REPLY.", True), ("here it is", False)]


def test_the_node_gives_the_questions_with_the_tail(chat):
    """One call gives brin both, what is new in the chat and how the agent's questions stand."""
    from routes.desks import desk_tail
    desk, person, answer, relay, row = chat
    person("is the 5th free?", 0)
    row("internal", "inbound", "milo", "jess", "the 5th?", 1,
        {"needs_reply": True, "origin": {"conversation": f"desk:{desk}"}}, thread=f"q-{desk}")
    got = desk_tail(desk, "milo")
    assert got["rows"] == [] and [(q["to"], q["state"]) for q in got["questions"]] == [
        ("jess", "closed without an answer")]


def test_a_question_to_a_stopped_colleague_is_not_waited_for(chat):
    """The same rule as sn_core.waits: the chat's agent must not promise an answer nobody will give."""
    import db as dbmod
    from routes.desks import questions_asked
    desk, person, answer, relay, row = chat
    row("internal", "inbound", "milo", "jess", "the 6th?", 1,
        {"needs_reply": True, "origin": {"conversation": f"desk:{desk}"}}, thread=f"s-{desk}")

    def state(status, tags):
        with dbmod.cursor(commit=True) as cur:
            cur.execute("INSERT INTO sn_core.message_state (message_id, status, tags) "
                        "SELECT id, %s, %s FROM sn_core.messages WHERE thread_id = %s ON CONFLICT (message_id) "
                        "DO UPDATE SET status = excluded.status, tags = excluded.tags", (status, tags, f"s-{desk}"))
        return [q["state"] for q in questions_asked(desk, "milo")]
    assert state("new", []) == ["waiting"]
    assert state("new", ["held-recipient-stopped"]) == ["closed without an answer"]
