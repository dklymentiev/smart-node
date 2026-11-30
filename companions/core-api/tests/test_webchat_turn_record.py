"""Every chat turn reaches the bus, however long it runs (planner task 590).

sn_core.messages is the chat of record. brin wrote a desk turn to it only when
the turn ended inside the synchronous window, as one person+answer pair; a turn
that ran longer finished in the gateway and was never written, neither the
person's message nor the answer (2026-11-25: 47 of 303 turns in 30 days, the
long ones). The turn is now recorded in two writes by the two parts that own
them: the person's message when it is sent, the answer when the turn ends, tied
to that message by `answering`. These tests hold record-webchat to that.
"""

from __future__ import annotations

import asyncio
import uuid

import pytest
from fastapi import FastAPI

from disposable_pg import disposable_database

SECRET = "w" * 64
P = "/api/messages"


@pytest.fixture(scope="module")
def app():
    from routes import messages

    with disposable_database() as sql:
        sql("INSERT INTO sn_config.agents (tenant_id, slug, title, capability) "
            "VALUES ((SELECT min(id) FROM sn_config.tenants), 'recagent', 'Rec', '')")
        a = FastAPI()
        a.include_router(messages.router)
        yield a


@pytest.fixture
def send(app, monkeypatch):
    import httpx

    monkeypatch.setenv("SN_SERVICE_AUTH_SECRET", SECRET)
    monkeypatch.setenv("SN_SERVICE_PERMISSIONS",
                       "brin:internal.messages.voice.write;gateway:internal.messages.voice.write")

    def _send(service, body):
        async def _go():
            transport = httpx.ASGITransport(app=app, client=("127.0.0.1", 50000),
                                            raise_app_exceptions=False)
            async with httpx.AsyncClient(transport=transport, base_url="http://core-api") as c:
                return await c.post(P + "/record-webchat", json=body,
                                    headers={"X-SN-Service": service, "X-SN-Service-Auth": SECRET})
        r = asyncio.run(_go())
        assert r.status_code == 200, r.text
        return r.json()

    return _send


def _rows(desk):
    import db
    with db.cursor() as cur:
        cur.execute(
            "SELECT m.id, m.direction, m.sender, m.recipient, m.content, m.metadata, ms.status "
            "FROM sn_core.messages m JOIN sn_core.message_state ms ON ms.message_id = m.id "
            "WHERE m.channel_type = 'web-chat' AND m.thread_id = %s ORDER BY m.id",
            (f"desk:{desk}",))
        return cur.fetchall()


def _person(send, desk, text="hello"):
    out = send("brin", {"identity": "admin", "session_id": desk, "agent": "recagent",
                        "turns": [{"role": "user", "text": text}]})
    assert out["recorded"] == 1
    return out["ids"][0]


def test_the_persons_message_is_recorded_alone_and_its_id_is_returned(send):
    """The person's row is written when the message is sent, before any answer
    exists, and its id comes back so the answer can name what it answers."""
    desk = str(uuid.uuid4())
    mid = _person(send, desk)
    rows = _rows(desk)
    assert [(r["id"], r["direction"], r["status"]) for r in rows] == [(mid, "inbound", "processed")]


def test_the_answer_names_the_message_it_answers_and_lands_in_its_thread(send):
    desk = str(uuid.uuid4())
    mid = _person(send, desk)
    out = send("gateway", {"identity": "admin", "session_id": desk, "agent": "recagent",
                           "answering": mid, "turn_state": "completed",
                           "turns": [{"role": "assistant", "text": "the answer"}]})
    assert out["recorded"] == 1
    person, answer = _rows(desk)
    assert answer["direction"] == "outbound" and answer["sender"] == "recagent"
    assert answer["recipient"] == person["sender"]           # back to whoever asked
    assert answer["metadata"]["answering"] == mid
    assert answer["metadata"]["turn_state"] == "completed"
    assert answer["status"] == "processed"


def test_an_answer_needs_no_identity_of_its_own(send):
    """The answer goes to whoever sent the message it answers; the gateway has
    no person to name, and named "owner" for everyone (code review pass 3)."""
    desk = str(uuid.uuid4())
    mid = _person(send, desk)
    out = send("gateway", {"session_id": desk, "agent": "recagent",
                           "answering": mid, "turn_state": "completed",
                           "turns": [{"role": "assistant", "text": "the answer"}]})
    assert out["recorded"] == 1
    person, answer = _rows(desk)
    assert answer["recipient"] == person["sender"]


def test_an_answer_written_twice_is_recorded_once(send):
    """The gateway may write the end of a turn again after a retry; the bus keeps
    one answer per message."""
    desk = str(uuid.uuid4())
    mid = _person(send, desk)
    body = {"identity": "admin", "session_id": desk, "agent": "recagent", "answering": mid,
            "turn_state": "completed", "turns": [{"role": "assistant", "text": "once"}]}
    first = send("gateway", body)
    second = send("gateway", body)
    assert second["recorded"] == 0 and second["ids"] == first["ids"]
    assert len(_rows(desk)) == 2


@pytest.mark.parametrize("state", ["stopped", "errored", "cancelled"])
def test_a_turn_that_did_not_complete_says_how_it_ended(send, state):
    desk = str(uuid.uuid4())
    mid = _person(send, desk)
    send("gateway", {"identity": "admin", "session_id": desk, "agent": "recagent",
                     "answering": mid, "turn_state": state,
                     "turns": [{"role": "assistant", "text": "what there was"}]})
    assert _rows(desk)[-1]["metadata"]["turn_state"] == state


def test_an_answer_to_a_message_that_is_not_there_is_refused(send):
    desk = str(uuid.uuid4())
    out = send("gateway", {"identity": "admin", "session_id": desk, "agent": "recagent",
                           "answering": 2_000_000_000, "turn_state": "completed",
                           "turns": [{"role": "assistant", "text": "orphan"}]})
    assert out["ok"] is False and out["recorded"] == 0
    assert _rows(desk) == []


def test_an_unknown_turn_state_is_refused(send):
    desk = str(uuid.uuid4())
    mid = _person(send, desk)
    out = send("gateway", {"identity": "admin", "session_id": desk, "agent": "recagent",
                           "answering": mid, "turn_state": "maybe",
                           "turns": [{"role": "assistant", "text": "x"}]})
    assert out["ok"] is False and len(_rows(desk)) == 1


def test_the_installer_lets_the_gateway_record_a_turns_end():
    """The gateway owns the end of a turn, so it is listed for the recording
    callback; nothing else is added to its line."""
    import pathlib
    import re
    src = (pathlib.Path(__file__).resolve().parents[2] / "core-api.sh").read_text()
    line = re.search(r'SERVICE_PERMISSIONS_DEFAULT="\$\{SMART_NODE_SERVICE_PERMISSIONS:-([^}]*)\}"', src)
    gateway = dict(part.split(":", 1) for part in line.group(1).split(";"))["gateway"].split(",")
    assert sorted(gateway) == ["agents.system_prompt.read", "gateway.chatgpt.token",
                               "internal.messages.voice.write"]


def test_a_message_taken_back_is_not_part_of_what_the_person_said(send):
    """by-contact (the person's history across channels, folded into the next
    turn) leaves out a queued message the person cancelled, and its end."""
    import db
    from routes.messages import _NOT_TAKEN_BACK
    desk = str(uuid.uuid4())
    kept, gone = _person(send, desk, "kept"), _person(send, desk, "taken back")
    send("brin", {"identity": "admin", "session_id": desk, "agent": "recagent",
                  "answering": gone, "turn_state": "cancelled",
                  "turns": [{"role": "assistant", "text": "Cancelled before the agent read it."}]})
    with db.cursor() as cur:
        cur.execute("SELECT m.id FROM sn_core.messages m WHERE m.thread_id = %s"
                    + _NOT_TAKEN_BACK + " ORDER BY m.id", (f"desk:{desk}",))
        assert [r["id"] for r in cur.fetchall()] == [kept]
    from routes import messages
    import inspect
    assert "_NOT_TAKEN_BACK" in inspect.getsource(messages.messages_by_contact)


def test_an_answer_carries_the_tools_the_turn_used(send):
    """The chat reads its tool line from the bus row (task 590 step 2), so the
    end of a turn brings the names of the tools it called."""
    desk = str(uuid.uuid4())
    mid = _person(send, desk)
    send("gateway", {"identity": "admin", "session_id": desk, "agent": "recagent",
                     "answering": mid, "turn_state": "completed",
                     "tools": ["inventory_read", "mesh_search"],
                     "turns": [{"role": "assistant", "text": "checked"}]})
    assert _rows(desk)[-1]["metadata"]["tools"] == ["inventory_read", "mesh_search"]


def test_a_message_recorded_alone_is_marked_as_written_when_sent(send):
    """A user-only record is the person's message at send (brin, task 590):
    its time is the send time, and the chat may trust it."""
    desk = str(uuid.uuid4())
    _person(send, desk)
    assert _rows(desk)[0]["metadata"].get("at_send") is True
    out = send("brin", {"identity": "admin", "session_id": str(uuid.uuid4()), "agent": "recagent",
                        "turns": [{"role": "user", "text": "q"}, {"role": "assistant", "text": "a"}]})
    import db
    with db.cursor() as cur:
        cur.execute("SELECT metadata FROM sn_core.messages WHERE id = %s", (out["ids"][0],))
        assert "at_send" not in cur.fetchone()["metadata"], "a pair written at the end is not"


def test_a_pair_written_at_the_end_is_an_answer_like_any_other(send):
    """brin writes the question and the answer together when the person's row
    could not be written at send. That answer was rows of its own: no
    `answering`, no end state, and an @name in it called nobody, where the same
    words written as an answer did (code review, 2026-11-27)."""
    desk = str(uuid.uuid4())
    out = send("brin", {"identity": "admin", "session_id": desk, "agent": "recagent",
                        "turns": [{"role": "user", "text": "q"}, {"role": "assistant", "text": "a"}]})
    person, answer = _rows(desk)
    assert out["ids"] == [person["id"], answer["id"]]
    assert answer["metadata"]["answering"] == person["id"]
    assert answer["metadata"]["turn_state"] == "completed"


# --- the person's @calls are the node's (2026-11-27) ---------------------------
# "Milo, ask @theo ..." called Theo twice: the Studio found @theo in the
# person's text and called him, and Milo, given only the text, called him
# again. The person's message is taken into the chat here, so its @calls are
# made here, by the same code as an agent's, and the turn is told who they are.

def test_the_persons_at_names_are_called_where_the_message_is_recorded(send):
    import db
    desk = str(uuid.uuid4())
    with db.cursor(commit=True) as cur:
        cur.execute("INSERT INTO sn_config.agents (tenant_id, slug, title, capability) "
                    "VALUES ((SELECT min(id) FROM sn_config.tenants), 'theo590', 'Theo', '')")
        cur.execute("INSERT INTO sn_core.desks (id, tenant_id, owner_user_id, metadata) "
                    "VALUES (%s, (SELECT min(id) FROM sn_config.tenants), "
                    "        (SELECT min(id) FROM sn_config.users), '{\"agent\": \"recagent\"}')",
                    (desk,))
    out = send("brin", {"identity": "admin", "session_id": desk, "agent": "recagent",
                        "turns": [{"role": "user",
                                   "text": "Rec, ask @theo590 (not @recagent, not @nobody)"}]})
    assert out["recorded"] == 1
    assert out["called"] == ["theo590"], "the chat's own agent and no-agents are not called"
    with db.cursor() as cur:
        cur.execute(
            "SELECT sender, recipient, metadata ? 'by_agent' AS by_agent FROM sn_core.messages "
            "WHERE metadata->>'kind' = 'chat' AND metadata->>'reason' = 'mentioned' "
            "  AND metadata->'origin'->>'conversation' = %s", (f"desk:{desk}",))
        calls = [tuple(r.values()) for r in cur.fetchall()]
    assert calls == [("admin", "theo590", False)], "one call, from the person"


def test_a_message_with_no_at_names_calls_nobody(send):
    desk = str(uuid.uuid4())
    out = send("brin", {"identity": "admin", "session_id": desk, "agent": "recagent",
                        "turns": [{"role": "user", "text": "mail me at a@b.com"}]})
    assert out["called"] == []


@pytest.mark.parametrize("state,silent", [("completed", True), ("stopped", False)])
def test_an_answer_with_no_words_is_still_the_turns_outcome(send, state, silent):
    """D2 (task 590 review): an answer with no text was dropped, so the person's
    message had no outcome at all. A completed turn with no words (it answered
    through its tools) is the agent's silence: recorded, not drawn. A stop before
    any word is a stop."""
    import db
    from routes.desks import desk_rows
    desk = str(uuid.uuid4())
    mid = _person(send, desk)
    out = send("gateway", {"session_id": desk, "agent": "recagent", "answering": mid,
                           "turn_state": state, "turns": [{"role": "assistant", "text": ""}]})
    assert out["recorded"] == 1
    assert _rows(desk)[-1]["metadata"]["turn_state"] == state
    with db.cursor() as cur:
        cur.execute("SELECT tenant_id FROM sn_core.messages WHERE id = %s", (mid,))
        rows = desk_rows(cur, desk, cur.fetchone()["tenant_id"])
    answer = [r for r in rows if r["role"] == "assistant"][-1]
    assert bool(answer.get("silent")) is silent


def test_one_message_sent_twice_is_one_row_and_calls_once(send):
    """D6 (task 590 review): brin's first write can time out while core-api
    commits it, and brin wrote the message again with the pair. The same client
    turn id now finds the row already there: one row, its id, nobody called
    twice."""
    desk = str(uuid.uuid4())
    body = {"identity": "admin", "session_id": desk, "agent": "recagent",
            "client_turn_id": "ct-d6", "turns": [{"role": "user", "text": "hello"}]}
    first = send("brin", body)
    again = send("brin", body)
    assert again["ids"] == first["ids"] and again["recorded"] == 0
    pair = send("brin", {**body, "turns": [{"role": "user", "text": "hello"},
                                           {"role": "assistant", "text": "hi"}]})
    rows = _rows(desk)
    assert [r["direction"] for r in rows] == ["inbound", "outbound"]
    assert rows[1]["metadata"]["answering"] == first["ids"][0]
    assert pair["ids"][0] == first["ids"][0]
