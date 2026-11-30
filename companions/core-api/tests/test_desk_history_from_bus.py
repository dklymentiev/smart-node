"""A chat is read from one stream, the bus.

desk_history used to glue a chat together from two stores: the person's and
the chat agent's turns from the gateway transcript (the model's working
memory), everything else from sn_core.messages. The person saw the glue; the
agent saw only its transcript; a colleague's answer was in one and not the
other (Milo and Jess, 2026-11-25). Since step 1 every chat turn is on the bus,
so the chat is read from there alone: what the Studio shows is what the node
holds, and the same rows are what agents will be shown.
"""

from __future__ import annotations

import uuid

import pytest

from disposable_pg import disposable_database


@pytest.fixture(scope="module")
def db():
    with disposable_database() as sql:
        yield sql


@pytest.fixture
def chat(db):
    """A desk with an agent, and helpers to write bus rows and transcript rows."""
    import db as dbmod
    from auth import Principal

    desk = str(uuid.uuid4())
    tenant = int(db("SELECT min(id) FROM sn_config.tenants"))
    db(f"INSERT INTO sn_core.desks (id, tenant_id, owner_user_id, metadata) VALUES "
       f"('{desk}', {tenant}, (SELECT min(id) FROM sn_config.users), '{{\"agent\": \"milo\"}}')")
    sess = str(uuid.uuid4())
    db(f"INSERT INTO sn_core.ai_sessions (id, tenant_id, type, model, provider, metadata) VALUES "
       f"('{sess}', {tenant}, 'chat', 'cli/x', 'cli', '{{\"conversation\": \"milo:desk:{desk}\"}}')")

    def bus(direction, content, minute, **meta):
        import json
        m = {"source": "web-chat", "desk": desk, **meta}
        with dbmod.cursor(commit=True) as cur:
            cur.execute("SET LOCAL search_path TO sn_core, sn_config, public")
            cur.execute(
                "INSERT INTO sn_core.messages (channel_type, channel_id, external_id, thread_id, "
                " direction, sender, recipient, content, content_type, metadata, tenant_id, received_at) "
                "VALUES ('web-chat', 'web:owner', %s, %s, %s, %s, %s, %s, 'text/plain', %s, %s, "
                " '2026-11-25 10:00+00'::timestamptz + make_interval(mins => %s)) RETURNING id",
                (f"<{uuid.uuid4()}@t>", f"desk:{desk}", direction,
                 "web:owner" if direction == "inbound" else "milo",
                 "milo" if direction == "inbound" else "web:owner",
                 content, json.dumps(m), tenant, minute))
            mid = cur.fetchone()["id"]
            cur.execute("UPDATE sn_core.message_state SET status = 'processed' WHERE message_id = %s", (mid,))
            return mid

    seq = [0]

    def transcript(role, content, minute, tools=None):
        import json
        seq[0] += 1
        with dbmod.cursor(commit=True) as cur:
            cur.execute(
                "INSERT INTO sn_core.ai_session_messages (session_id, seq, role, content_type, content, "
                " tool_calls, created_at) VALUES (%s, %s, %s, 'text', %s, %s, "
                " '2026-11-25 10:00+00'::timestamptz + make_interval(mins => %s))",
                (sess, seq[0], role, content, json.dumps(tools) if tools else None, minute))

    owner = Principal(username="admin", user_id=1, tenant_id=tenant, role="super-admin")
    return desk, bus, transcript, owner


def _history(desk, owner):
    from routes.desks import desk_history
    return desk_history(desk, owner)["messages"]


def test_the_chat_is_the_bus_rows_with_their_ids(chat):
    desk, bus, transcript, owner = chat
    q = bus("inbound", "how much grain?", 0)
    a = bus("outbound", "4650 lb", 1, answering=q, turn_state="completed", tools=["inventory_read"])
    got = _history(desk, owner)
    assert [(m["role"], m["content"], m.get("message_id")) for m in got] == [
        ("user", "how much grain?", q), ("assistant", "4650 lb", a)]
    assert got[1]["tools"] == ["inventory_read"]


def test_what_is_only_in_the_models_transcript_is_not_the_chat(chat):
    """The transcript is the agent's working memory (a handoff prompt, a turn
    that never reached the bus): it is not shown as the chat."""
    desk, bus, transcript, owner = chat
    bus("inbound", "hello", 0)
    transcript("user", "hello", 0)
    transcript("user", "Write a handoff summary of this conversation.", 5)
    assert [m["content"] for m in _history(desk, owner)] == ["hello"]


def test_a_stopped_answer_keeps_its_mark(chat):
    desk, bus, _t, owner = chat
    q = bus("inbound", "long one", 0)
    bus("outbound", "half of it", 1, answering=q, turn_state="stopped")
    assert _history(desk, owner)[1].get("stopped") is True


def test_a_message_taken_back_is_not_shown(chat):
    desk, bus, _t, owner = chat
    kept = bus("inbound", "kept", 0)
    gone = bus("inbound", "taken back", 1)
    bus("outbound", "Cancelled before the agent read it.", 2, answering=gone, turn_state="cancelled")
    assert [m.get("message_id") for m in _history(desk, owner)] == [kept]


def test_an_answer_written_before_tools_were_recorded_keeps_its_tool_line(chat):
    """Answers on the bus from before task 590 carry no tool names; the
    transcript's are used for them until those chats age out."""
    desk, bus, transcript, owner = chat
    q = bus("inbound", "check the stock", 0)
    bus("outbound", "Checked: 18 lb on hand", 1, answering=q)
    transcript("assistant", "Checked: 18 lb on hand", 1, tools=[{"name": "inventory_read"}])
    assert _history(desk, owner)[1]["tools"] == ["inventory_read"]


def test_a_colleagues_answer_is_still_in_the_chat(chat):
    import db as dbmod
    desk, bus, _t, owner = chat
    bus("inbound", "ask jess", 0)
    with dbmod.cursor(commit=True) as cur:
        cur.execute("SET LOCAL search_path TO sn_core, sn_config, public")
        cur.execute(
            "INSERT INTO sn_core.messages (channel_type, channel_id, external_id, thread_id, direction, "
            " sender, recipient, content, content_type, metadata, tenant_id, received_at) "
            "VALUES ('internal', %s, %s, %s, 'inbound', %s, %s, 'Answer from jess:\n\nfree on the 5th', "
            " 'text/plain', '{\"source\": \"system-relay\"}', (SELECT min(id) FROM sn_config.tenants), "
            " '2026-11-25 10:03+00') RETURNING id",
            (f"desk:{desk}", f"<{uuid.uuid4()}@t>", f"desk:{desk}", f"desk:{desk}", f"desk:{desk}"))
        rid = cur.fetchone()["id"]
        cur.execute("UPDATE sn_core.message_state SET status = 'processed' WHERE message_id = %s", (rid,))
    assert "free on the 5th" in _history(desk, owner)[-1]["content"]


def test_after_returns_only_what_came_later(chat):
    from datetime import datetime, timezone
    from routes.desks import desk_history
    desk, bus, _t, owner = chat
    bus("inbound", "one", 0)
    bus("inbound", "two", 10)
    later = desk_history(desk, owner, after=datetime(2026, 11, 25, 10, 5, tzinfo=timezone.utc))
    assert [m["content"] for m in later["messages"]] == ["two"]


def test_an_answer_stopped_before_its_state_was_recorded_keeps_its_mark(chat):
    """An answer on the bus from before task 590 has no turn_state; the
    transcript row of the same answer says whether it was cut short."""
    import db as dbmod
    desk, bus, transcript, owner = chat
    q = bus("inbound", "a long one", 0)
    bus("outbound", "half of the answer", 1, answering=q)
    transcript("assistant", "half of the answer", 1)
    with dbmod.cursor(commit=True) as cur:
        cur.execute("UPDATE sn_core.ai_session_messages SET is_partial = true "
                    "WHERE content = 'half of the answer'")
    assert _history(desk, owner)[1].get("stopped") is True


def test_a_chat_from_before_task_590_keeps_the_order_it_was_written_in(chat):
    """brin used to write the person's message and the answer together when the
    answer came, so an old person row carries the answer's time. A message the
    person sent while the agent worked would then sort after that answer. Old
    rows take their time from the transcript, which has the real one."""
    desk, bus, transcript, owner = chat
    transcript("user", "first question", 0)
    transcript("user", "and a second thing", 2)
    transcript("assistant", "answer to the first", 4)
    transcript("assistant", "answer to the second", 7)
    bus("inbound", "first question", 4)          # written with its answer
    bus("outbound", "answer to the first", 4)
    bus("inbound", "and a second thing", 7)
    bus("outbound", "answer to the second", 7)
    assert [m["content"] for m in _history(desk, owner)] == [
        "first question", "and a second thing", "answer to the first", "answer to the second"]


def test_a_message_recorded_when_sent_keeps_its_own_time(chat):
    """Since task 590 the person's row is written when it is sent; it is not
    moved by a transcript row."""
    desk, bus, transcript, owner = chat
    transcript("user", "sent now", 3)                # the gateway's copy, later
    bus("inbound", "sent now", 1, at_send=True)
    bus("inbound", "another", 2, at_send=True)
    assert [m["content"] for m in _history(desk, owner)] == ["sent now", "another"]
