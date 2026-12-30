"""Sent and read, as in a messenger.

A person's message in a chat is "sent" once it is on the bus. It is "read" by
an agent once that agent was given it, and the node records that once, at the
moment, in sn_core.message_reads (lib/chat_reads.py). Each test here drives the
node's own writers, never the table:

  - the gateway reports the chat's agent was given its turn (record-read);
  - the chat's agent's answer is written (record-webchat);
  - a colleague's wake claims the @call of the chat (agents runtime claim),
    and a wake that failed before the agent saw anything takes it back (unhand).
"""

from __future__ import annotations

import json
import os
import tempfile
import uuid
from types import SimpleNamespace

import pytest

from disposable_pg import disposable_database

_NO_AGENTS = os.path.join(tempfile.gettempdir(), "snperm-no-agents")
os.environ.setdefault("SN_AGENTS_ROOT", _NO_AGENTS)
os.environ.setdefault("SN_AGENT_TEMPLATE", os.path.join(_NO_AGENTS, "_template"))


@pytest.fixture(scope="module")
def db():
    with disposable_database() as sql:
        tenant = int(sql("SELECT min(id) FROM sn_config.tenants"))
        for slug in ("milo", "jess", "theo"):
            sql("INSERT INTO sn_config.agents (slug, title, enabled, tenant_id) VALUES "
                f"('{slug}', '{slug}', true, {tenant})")
        yield sql


@pytest.fixture
def chat(db):
    import db as dbmod
    from routes import agents, messages
    from routes.desks import desk_history, mention_from_chat

    desk = str(uuid.uuid4())
    tenant = int(db("SELECT min(id) FROM sn_config.tenants"))
    db(f"INSERT INTO sn_core.desks (id, tenant_id, owner_user_id, metadata) VALUES "
       f"('{desk}', {tenant}, (SELECT min(id) FROM sn_config.users), '{{\"agent\": \"milo\"}}')")
    # each test starts with every agent free and nothing waiting for it
    db("UPDATE sn_core.message_state SET status = 'processed' WHERE status = 'new'")
    db("DELETE FROM sn_core.agent_runtime")

    def person(text="hi"):
        """The person's message, as brin writes it when it is sent."""
        with dbmod.cursor(commit=True) as cur:
            cur.execute("SET LOCAL search_path TO sn_core, sn_config, public")
            cur.execute(
                "INSERT INTO sn_core.messages (channel_type, channel_id, external_id, thread_id, "
                " direction, sender, recipient, content, content_type, metadata, tenant_id) "
                "VALUES ('web-chat', 'web:owner', %s, %s, 'inbound', 'web:owner', 'milo', %s, "
                " 'text/plain', %s, %s) RETURNING id",
                (f"<{uuid.uuid4()}@t>", f"desk:{desk}", text,
                 json.dumps({"source": "web-chat", "desk": desk, "at_send": True}), tenant))
            mid = cur.fetchone()["id"]
            cur.execute("UPDATE sn_core.message_state SET status = 'processed' WHERE message_id = %s",
                        (mid,))
            return mid

    def given(message_id, agent="milo"):
        """The gateway: the chat's agent was given its turn for this message."""
        return messages.record_read(messages._ReadRecord(answering=message_id, agent=agent))

    def answer(message_id, state="completed", text="ok"):
        return messages.record_webchat(messages._WebchatRecord(
            session_id=desk, agent="milo", answering=message_id, turn_state=state,
            turns=[messages._WebchatTurn(role="assistant", text=text)]))

    def not_delivered(message_id):
        """The delivery guard's mark on a message nobody ever took."""
        body = messages._WebchatRecord(
            session_id=desk, agent="milo", answering=message_id, turn_state="errored",
            turns=[messages._WebchatTurn(role="assistant", text="Not delivered")])
        with dbmod.cursor(commit=True) as cur:
            cur.execute("SET LOCAL search_path TO sn_core, sn_config, public")
            messages._record_answer(cur, body, "milo", body.turns, extra={"not_delivered": True})

    def call(text, author="milo"):
        """An @name in an agent's message of this chat: the call, as the node writes it."""
        with dbmod.cursor(commit=True) as cur:
            cur.execute("SET LOCAL search_path TO sn_core, sn_config, public")
            return [c["id"] for c in mention_from_chat(cur, desk, author, text)]

    def claim(agent, ids, ref):
        """The Runner gives `agent`'s wake these messages."""
        out = agents.agent_runtime_action(agent, agents.RuntimeAction(
            action="claim", ref=ref, handed=ids, scope=ids))
        assert out["claimed"] is True, out

    def unhand(agent, ref):
        agents.agent_runtime_action(agent, agents.RuntimeAction(action="unhand", ref=ref))

    def release(agent):
        agents.agent_runtime_action(agent, agents.RuntimeAction(action="release"))

    def history():
        hist = desk_history(desk, SimpleNamespace(tenant_id=tenant, role="user", actor_id=None))["messages"]
        return [m for m in hist if m["role"] == "user"]

    def readers():
        return [m.get("read_by") for m in history()]

    def told(event_type="chat.message_read"):
        return json.loads(db(
            "SELECT coalesce(json_agg(payload ORDER BY id), '[]') FROM sn_core.events "
            f"WHERE event_type = '{event_type}' AND entity_type = 'desk' AND entity_id = '{desk}'"))

    return SimpleNamespace(desk=desk, person=person, given=given, answer=answer,
                           not_delivered=not_delivered, call=call, claim=claim,
                           unhand=unhand, release=release, history=history,
                           readers=readers, told=told, sql=db)


def test_a_message_nobody_was_given_is_sent_not_read(chat):
    chat.person()
    assert chat.readers() == [[]]


def test_the_chats_agent_reads_a_message_when_it_is_given_it_before_it_answers(chat):
    q = chat.person()
    chat.given(q)
    assert chat.readers() == [["milo"]]
    assert chat.told() == [{"agent": "milo", "message_ids": [q]}]


def test_given_a_message_it_has_read_the_earlier_ones_not_the_one_waiting_behind(chat):
    q1 = chat.person()
    q2 = chat.person()
    chat.person()             # sent while the agent works on q2
    chat.given(q2)
    assert chat.readers() == [["milo"], ["milo"], []]


def test_an_answer_says_the_agent_had_it_when_the_gateway_did_not(chat):
    q = chat.person()
    chat.answer(q)            # brin's fast tier: no turn through the gateway
    assert chat.readers() == [["milo"]]


def test_not_delivered_is_not_read_even_when_the_gateway_had_handed_it_on(chat):
    q = chat.person()
    chat.given(q)                 # handed on, then the turn was lost (a restart)
    chat.not_delivered(q)
    assert chat.readers() == [[]]
    assert chat.told("chat.message_unread") == [{"agent": "milo", "message_ids": [q]}]


def test_a_turn_that_died_is_not_read(chat):
    q = chat.person()
    chat.given(q)
    chat.answer(q, state="errored", text="The agent stopped working on this.")
    assert chat.sql(f"SELECT count(*) FROM sn_core.messages WHERE metadata->>'answering' = '{q}'") == "1"
    assert chat.readers() == [[]]


def test_a_message_taken_back_was_never_read(chat):
    q = chat.person()
    chat.answer(q, state="cancelled", text="taken back")
    assert chat.readers() == []   # not shown at all


def test_the_first_time_is_kept(chat):
    q = chat.person()
    chat.given(q)
    [first] = chat.history()
    chat.answer(q)
    [again] = chat.history()
    assert again["read_at"] == first["read_at"]
    assert len(chat.told()) == 1   # a read already recorded is not said again


def test_a_message_given_in_another_chat_marks_nothing_here(chat, db):
    q = chat.person()
    other = str(uuid.uuid4())
    tenant = int(db("SELECT min(id) FROM sn_config.tenants"))
    db(f"INSERT INTO sn_core.desks (id, tenant_id, owner_user_id, metadata) VALUES "
       f"('{other}', {tenant}, (SELECT min(id) FROM sn_config.users), '{{\"agent\": \"milo\"}}')")
    db("INSERT INTO sn_core.messages (channel_type, channel_id, external_id, thread_id, direction, "
       " sender, recipient, content, content_type, metadata, tenant_id) VALUES ('web-chat', "
       f"'web:owner', '<{uuid.uuid4()}@t>', 'desk:{other}', 'inbound', 'web:owner', 'milo', 'x', "
       f"'text/plain', '{{\"source\": \"web-chat\"}}', {tenant})")
    there = int(db(f"SELECT max(id) FROM sn_core.messages WHERE thread_id = 'desk:{other}'"))
    assert there > q
    chat.given(there)
    assert chat.readers() == [[]]


def test_a_colleague_reads_what_its_call_carried_once_its_wake_takes_it(chat):
    q = chat.person()
    chat.given(q)
    [k] = chat.call("@jess what do you think?")
    assert chat.readers() == [["milo"]]          # called, not taken yet
    chat.claim("jess", [k], "wake-j1")
    chat.release("jess")
    assert chat.readers() == [["jess", "milo"]]
    assert chat.told()[-1] == {"agent": "jess", "message_ids": [q]}


def test_a_colleague_has_read_only_the_turns_its_card_showed(chat):
    ids = [chat.person(f"m{i}") for i in range(8)]
    [k] = chat.call("@jess look")                # the card: the latest six turns
    chat.claim("jess", [k], "wake-j2")
    chat.release("jess")
    assert chat.readers() == [[], []] + [["jess"]] * 6
    assert json.loads(chat.sql(f"SELECT metadata->'carried' FROM sn_core.messages WHERE id = {k}")) == ids[2:]


def test_a_wake_that_failed_before_the_agent_saw_anything_takes_its_reads_back(chat):
    q = chat.person()
    [k] = chat.call("@theo please check")
    chat.claim("theo", [k], "wake-t1")
    assert chat.readers() == [["theo"]]
    chat.unhand("theo", "wake-t1")
    chat.release("theo")
    assert chat.readers() == [[]]
    assert chat.told("chat.message_unread") == [{"agent": "theo", "message_ids": [q]}]


def test_the_history_reads_the_record_not_the_answers(chat):
    """An answer row alone, written outside the node's writer, is no read: the
    record is the only source."""
    q = chat.person()
    chat.sql("INSERT INTO sn_core.messages (channel_type, channel_id, external_id, thread_id, "
             " direction, sender, recipient, content, content_type, metadata, tenant_id) VALUES "
             f"('web-chat', 'web:owner', '<{uuid.uuid4()}@t>', 'desk:{chat.desk}', 'outbound', "
             f"'milo', 'web:owner', 'x', 'text/plain', "
             f"'{{\"source\": \"web-chat\", \"answering\": {q}, \"turn_state\": \"completed\"}}', "
             "(SELECT min(id) FROM sn_config.tenants))")
    assert chat.readers() == [[]]


def test_read_at_is_when_the_agent_was_given_it(chat):
    q = chat.person()
    chat.given(q)
    recorded = chat.sql("SELECT to_jsonb(read_at) #>> '{}' FROM sn_core.message_reads "
                        f"WHERE message_id = {q} AND agent = 'milo'")
    [m] = chat.history()
    from datetime import datetime
    assert datetime.fromisoformat(str(m["read_at"]["milo"])) == datetime.fromisoformat(recorded)


def test_a_message_whose_turn_died_stays_unread_when_a_later_one_is_answered(chat):
    q1 = chat.person("first try")
    chat.given(q1)
    chat.answer(q1, state="errored", text="The agent stopped working on this.")
    q2 = chat.person("second try")
    chat.given(q2)
    chat.answer(q2)
    assert chat.readers() == [[], ["milo"]]


def test_not_delivered_then_answered_after_all_is_read(chat):
    q = chat.person()
    chat.not_delivered(q)
    chat.answer(q)                # a real end comes after the guard's mark
    assert chat.readers() == [["milo"]]


def test_a_failed_wake_keeps_the_reads_of_a_call_it_answered(chat):
    q = chat.person()
    [k] = chat.call("@theo please check")
    chat.claim("theo", [k], "wake-t2")
    chat.sql(f"UPDATE sn_core.message_state SET status = 'processed' WHERE message_id = {k}")
    chat.unhand("theo", "wake-t2")    # a later step of the same wake failed
    chat.release("theo")
    assert chat.readers() == [["theo"]]
    assert chat.told("chat.message_unread") == []


def test_existing_chats_keep_their_receipts_when_the_table_is_created(chat):
    """The one-time backfill in bootstrap/B02-sn-core-schema.sql, run on what a
    node recorded before the table: answers, the gateway's read events, taken
    @calls. Not-delivered and died turns stay unread."""
    import pathlib
    q1 = chat.person("answered")
    chat.answer(q1)
    q2 = chat.person("died")
    chat.answer(q2, state="errored", text="The agent stopped working on this.")
    q3 = chat.person("handed")
    chat.sql("INSERT INTO sn_core.actors (id, display_name, type, layer) VALUES "
             "('component:gateway', 'component:gateway', 'component', 'system') ON CONFLICT DO NOTHING")
    chat.sql("INSERT INTO sn_core.events (actor, event_type, entity_type, entity_id, payload) VALUES "
             f"('component:gateway', 'chat.message_read', 'desk', '{chat.desk}', "
             f"'{{\"message_id\": {q3}, \"agent\": \"milo\"}}')")
    [k] = chat.call("@jess have a look")
    chat.sql(f"UPDATE sn_core.message_state SET status = 'processed' WHERE message_id = {k}")
    chat.sql("DROP TABLE sn_core.message_reads")
    schema = (pathlib.Path(__file__).resolve().parents[3] / "bootstrap" / "B02-sn-core-schema.sql").read_text()
    start = schema.index("DO $$\nBEGIN\n    IF to_regclass('sn_core.message_reads')")
    end = "END;\n$$;"
    block = schema[start:schema.index(end, start) + len(end)]
    chat.sql("BEGIN; " + block + " COMMIT;")
    assert chat.readers() == [["milo"], [], ["jess", "milo"]]
    chat.sql("BEGIN; " + block + " COMMIT;")    # applied again: changes nothing
    assert chat.readers() == [["milo"], [], ["jess", "milo"]]
