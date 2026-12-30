"""The delivery guard (chat contract, docs/chat-contract.md).
Every person message gets one outcome: a message with none, older
than two minutes, and with no live turn for its chat in the gateway, is given
"not delivered" in the chat. It is on the bus, so a restart of the gateway or
brin loses nothing; a pass that cannot read the gateway marks nothing.
"""
import json
import uuid

import pytest

from disposable_pg import disposable_database


@pytest.fixture(scope="module")
def db():
    with disposable_database() as sql:
        tenant = int(sql("SELECT min(id) FROM sn_config.tenants"))
        sql(f"INSERT INTO sn_config.agents (tenant_id, slug, title, capability) VALUES ({tenant}, 'milo', 'Milo', '')")
        yield sql


def _person(db, desk, mins_ago, key=None):
    import db as dbmod
    tenant = int(db("SELECT min(id) FROM sn_config.tenants"))
    meta = {"source": "web-chat", "desk": desk, "at_send": True}
    if key:
        meta["client_turn_id"] = key
    with dbmod.cursor(commit=True) as cur:
        cur.execute(
            "INSERT INTO sn_core.messages (channel_type, channel_id, external_id, thread_id, direction, "
            " sender, recipient, content, content_type, metadata, tenant_id, received_at) "
            "VALUES ('web-chat', 'web:owner', %s, %s, 'inbound', 'web:owner', 'milo', 'hello', "
            " 'text/plain', %s, %s, now() - make_interval(mins => %s)) RETURNING id",
            (f"<{uuid.uuid4()}@t>", f"desk:{desk}", json.dumps(meta), tenant, mins_ago))
        return cur.fetchone()["id"]


def _outcomes(mid):
    import db as dbmod
    with dbmod.cursor() as cur:
        cur.execute("SELECT content, metadata FROM sn_core.messages WHERE direction = 'outbound' "
                    "AND metadata->>'answering' = %s", (str(mid),))
        return cur.fetchall()


def _sweep(live):
    import db as dbmod
    import delivery_guard
    with dbmod.cursor(commit=True) as cur:
        return delivery_guard.sweep(cur, live)


def test_a_message_with_no_outcome_and_no_live_turn_is_not_delivered_once(db):
    desk = str(uuid.uuid4())
    mid = _person(db, desk, 5)
    assert _sweep(lambda: set()) >= 1
    out = _outcomes(mid)
    assert len(out) == 1
    assert out[0]["metadata"]["turn_state"] == "errored" and out[0]["metadata"].get("not_delivered") is True
    assert out[0]["content"] == "Could not answer. Your message is saved."
    assert out[0]["metadata"]["failure"]["code"] == "failed"
    _sweep(lambda: set())
    assert len(_outcomes(mid)) == 1, "marked once"


def test_a_live_turn_a_fresh_message_or_an_answer_is_left_alone(db):
    import db as dbmod
    from routes.messages import _WebchatRecord, _WebchatTurn, _record_answer
    busy, fresh, answered = str(uuid.uuid4()), str(uuid.uuid4()), str(uuid.uuid4())
    m_busy = _person(db, busy, 10)
    m_fresh = _person(db, fresh, 0)
    m_ans = _person(db, answered, 10)
    body = _WebchatRecord(session_id=answered, agent="milo", answering=m_ans, turn_state="completed",
                          turns=[_WebchatTurn(role="assistant", text="here")])
    with dbmod.cursor(commit=True) as cur:
        _record_answer(cur, body, "milo", body.turns)
    _sweep(lambda: {busy})
    assert _outcomes(m_busy) == [] and _outcomes(m_fresh) == []
    assert [o["content"] for o in _outcomes(m_ans)] == ["here"]


def test_a_pass_that_cannot_read_the_gateway_marks_nothing(db):
    desk = str(uuid.uuid4())
    mid = _person(db, desk, 5)
    assert _sweep(lambda: None) == 0
    assert _outcomes(mid) == []


def test_the_daily_numbers(db):
    import db as dbmod
    import delivery_guard
    desk = str(uuid.uuid4())
    _person(db, desk, 30, key="k1")
    _person(db, desk, 29, key="k1")     # a duplicate by its client turn id
    lost = _person(db, desk, 28)
    _sweep(lambda: set())
    with dbmod.cursor() as cur:
        n = delivery_guard.daily_numbers(cur, hours=24)
    assert n["duplicates"] >= 1
    assert n["not_delivered"] >= 1
    assert n["without_outcome"] == 0, "after a pass, every old message has an outcome"
    assert n["messages"] >= 3


def _turn_event(desk, kind, turn_id):
    import db as dbmod
    from events_emit import emit
    with dbmod.cursor(commit=True) as cur:
        emit(cur, actor="agent:milo", event_type=kind, entity_type="desk", entity_id=desk,
             payload={"via": "desk", "turn_id": turn_id})


def test_a_turn_the_gateway_does_not_see_is_still_at_work(db):
    """Review round 3: an agent on an HTTP model runs its turn inside brin (the
    catalog tool loop), and the gateway does not list it. Taken for "nothing
    works on it", a turn longer than two minutes got "not delivered", and its
    real answer was then dropped (one outcome per message). A turn brin started
    (agent.turn_started) and has not ended is at work, whoever runs it."""
    desk = str(uuid.uuid4())
    mid = _person(db, desk, 5)
    _turn_event(desk, "agent.turn_started", "t-http")
    _sweep(lambda: set())
    assert _outcomes(mid) == [], "a turn at work is left alone"
    _turn_event(desk, "agent.turn_working", "t-http")
    _sweep(lambda: set())
    assert _outcomes(mid) == [], "a turn past the sync window is still at work"
    _turn_event(desk, "agent.turn_completed", "t-http")
    _sweep(lambda: set())
    assert [o["metadata"].get("not_delivered") for o in _outcomes(mid)] == [True], \
        "a turn that ended with no outcome on the bus: not delivered"


def test_a_real_answer_after_not_delivered_takes_its_place(db):
    """Review round 3: should the guard ever be wrong, the real answer is not
    dropped. It replaces "not delivered"; the message keeps one outcome."""
    import db as dbmod
    from routes.messages import _WebchatRecord, _WebchatTurn, _record_answer
    desk = str(uuid.uuid4())
    mid = _person(db, desk, 5)
    _sweep(lambda: set())
    assert [o["metadata"].get("not_delivered") for o in _outcomes(mid)] == [True]
    body = _WebchatRecord(session_id=desk, agent="milo", answering=mid, turn_state="completed",
                          turns=[_WebchatTurn(role="assistant", text="the real answer")])
    with dbmod.cursor(commit=True) as cur:
        assert _record_answer(cur, body, "milo", body.turns)["recorded"] == 1
    from routes.desks import desk_rows
    with dbmod.cursor() as cur:
        cur.execute("SELECT tenant_id FROM sn_core.messages WHERE id = %s", (mid,))
        rows = desk_rows(cur, desk, cur.fetchone()["tenant_id"])
    assert [r["content"] for r in rows if r["role"] == "assistant"] == ["the real answer"], \
        "the chat shows the answer in place of the mark"
    _sweep(lambda: set())
    assert len(_outcomes(mid)) == 2, "and the guard does not mark it again"

