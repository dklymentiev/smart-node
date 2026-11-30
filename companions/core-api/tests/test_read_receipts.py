"""Sent and read, as in a messenger (planner task 590, last step).

A person's message in a chat is "sent" once it is on the bus. It is "read" by
an agent once that agent was given it: the chat's agent when it answered it or
a later message (the turn carried it), a colleague when it took a call into
this chat made after the message (the call carries the chat's latest turns).
Derived from what the node recorded, never guessed by the page.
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
    from types import SimpleNamespace

    desk = str(uuid.uuid4())
    tenant = int(db("SELECT min(id) FROM sn_config.tenants"))
    db(f"INSERT INTO sn_core.desks (id, tenant_id, owner_user_id, metadata) VALUES "
       f"('{desk}', {tenant}, (SELECT min(id) FROM sn_config.users), '{{\"agent\": \"milo\"}}')")

    def row(channel, direction, sender, recipient, minute, meta, status="processed"):
        with dbmod.cursor(commit=True) as cur:
            cur.execute("SET LOCAL search_path TO sn_core, sn_config, public")
            cur.execute(
                "INSERT INTO sn_core.messages (channel_type, channel_id, external_id, thread_id, "
                " direction, sender, recipient, content, content_type, metadata, tenant_id, received_at) "
                "VALUES (%s, 'web:owner', %s, %s, %s, %s, %s, 'x', 'text/plain', %s, %s, "
                " '2026-11-25 10:00+00'::timestamptz + make_interval(mins => %s)) RETURNING id",
                (channel, f"<{uuid.uuid4()}@t>", f"desk:{desk}" if channel == "web-chat" else "<m@t>",
                 direction, sender, recipient, json.dumps(meta), tenant, minute))
            mid = cur.fetchone()["id"]
            cur.execute("UPDATE sn_core.message_state SET status = %s WHERE message_id = %s", (status, mid))
            return mid

    def person(minute):
        return row("web-chat", "inbound", "web:owner", "milo", minute,
                   {"source": "web-chat", "desk": desk, "at_send": True})

    def answer(minute, answering, state="completed"):
        return row("web-chat", "outbound", "milo", "web:owner", minute,
                   {"source": "web-chat", "desk": desk, "answering": answering, "turn_state": state})

    def called(minute, who, status="processed", **meta):
        return row("internal", "inbound", "milo", who, minute,
                   {"kind": "chat", "reason": "mentioned", "by_agent": True, "desk_id": desk,
                    "origin": {"channel": "internal", "conversation": f"desk:{desk}"}, **meta}, status)

    def receipts():
        from routes.desks import desk_history
        hist = desk_history(desk, SimpleNamespace(tenant_id=tenant))["messages"]
        return [m.get("read_by") for m in hist if m["role"] == "user"]

    return person, answer, called, receipts


def test_a_message_nobody_was_given_is_sent_not_read(chat):
    person, answer, called, receipts = chat
    person(0)
    assert receipts() == [[]]


def test_the_chats_agent_has_read_what_it_answered_and_what_came_before(chat):
    person, answer, called, receipts = chat
    q1 = person(0)
    q2 = person(1)
    answer(2, q2)
    assert receipts() == [["milo"], ["milo"]]


def test_a_message_waiting_behind_the_answer_is_not_read_yet(chat):
    person, answer, called, receipts = chat
    q1 = person(0)
    person(1)                 # sent while the agent was answering q1
    answer(2, q1)
    assert receipts() == [["milo"], []]


def test_a_message_taken_back_was_never_read(chat):
    person, answer, called, receipts = chat
    q = person(0)
    answer(1, q, state="cancelled")
    assert receipts() == []   # not shown at all


def test_a_colleague_called_after_a_message_has_read_it_once_it_took_the_call(chat):
    person, answer, called, receipts = chat
    q = person(0)
    answer(1, q)
    called(2, "jess")
    called(3, "theo", status="new")          # not taken yet
    called(4, "otto", suppressed="edge")      # a repeat that woke nobody
    assert receipts() == [["jess", "milo"]]


def test_a_message_sent_to_one_colleague_is_read_when_it_took_it(chat):
    person, answer, called, receipts = chat
    # a direct message: the person's turn is its bus row (desk_history kind 'direct')
    def direct(minute, status):
        return called(minute, "jess", status=status, direct="true", text="@jess are you free?")
    direct(0, "new")
    direct(1, "processed")
    assert receipts()[-2:] == [[], ["jess"]]
