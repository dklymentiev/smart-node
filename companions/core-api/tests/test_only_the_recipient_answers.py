"""Only the one a letter was sent to answers it or closes it.

2026-12-25, a cafe on a demo node: Victor finished a task about cups. The node took his
own unread letter to Theo for a letter he owed an answer to, sent his last text as that
answer, signed it Theo and passed it on into the chat of Theo's supplier. Ten of 390
letters of that round carried a colleague's name this way.
"""

from __future__ import annotations

import json
import uuid

import pytest

from test_parallel_wakes import MIA, NORA, _several, as_, clean  # noqa: F401
from test_trust_and_strangers import _q, arrives, desk, person, quiet, sql, status  # noqa: F401
from test_who_is_waiting import Chat, chat, nora, reminders  # noqa: F401

THIRD = "permuser"


def letter(sql, sender, to, text="Waiting for approval.", **meta):
    return int(sql("INSERT INTO sn_core.messages (channel_type, external_id, direction, sender, recipient, content, "
                   f"metadata, tenant_id) SELECT 'internal', {_q(uuid.uuid4())}, 'inbound', {_q(sender)}, {_q(to)}, "
                   f"{_q(text)}, {_q(json.dumps(meta))}, min(id) FROM sn_config.tenants RETURNING id"))


def signed(sql, text):
    """[sender, recipient] of every letter with this text."""
    return json.loads(sql("SELECT coalesce(json_agg(json_build_array(sender, recipient) ORDER BY id), '[]') "
                          f"FROM sn_core.messages WHERE content LIKE {_q(text + '%')}"))


def test_f126_a_report_on_other_work_is_not_the_colleagues_answer_to_a_person(chat, sql, as_, nora):
    chat.writes("40 lb at $11.80. Deal?")
    r = chat.ask(NORA, "Offer 7: 40 lb at $11.80. Approved?")
    assert r.status_code == 200, r.text
    asked = int(sql(f"SELECT max(id) FROM sn_core.messages WHERE recipient = {_q(NORA)}"))
    r = as_(nora).post("/api/messages/reply", headers=chat.headers(),
                       json={"to_message_id": asked, "body": "Waiting for Frank's approval."})
    assert r.status_code == 200, r.text
    own = int(sql(f"SELECT max(id) FROM sn_core.messages WHERE sender = {_q(NORA)} AND recipient = {_q(MIA)}"))
    assert sql(f"SELECT metadata->>'answers_your_chat_question' FROM sn_core.messages WHERE id = {own}") == "true"
    task = letter(sql, "system", NORA, "The node woke you for task #2.", kind="task", source="planner")
    before = chat.shown()

    report = "Sent Max an urgent request for 200 cups."
    r = as_(nora).post("/api/messages/final-text", json={"message_ids": [own], "woke": [task], "body": report})
    assert r.status_code == 200 and r.json()["sent"] is False, r.text
    assert signed(sql, report) == []
    assert chat.shown() == before
    assert status(sql, own) == "new", "the colleague has not read it yet"


@pytest.mark.parametrize("marks", [{}, {"needs_reply": True}, {"answers_your_chat_question": True},
                                   {"origin": {"channel": "internal", "conversation": "desk:x"}}])
def test_an_agent_owes_nobody_an_answer_to_its_own_letter(sql, as_, nora, marks):
    own = letter(sql, NORA, MIA, **marks)
    text = "report " + uuid.uuid4().hex
    r = as_(nora).post("/api/messages/final-text", json={"message_ids": [own], "body": text})
    assert r.status_code == 200 and r.json()["sent"] is False, r.text
    assert signed(sql, text) == [] and status(sql, own) == "new"


def test_a_letter_owed_beside_an_own_one_is_still_answered(sql, as_, nora):
    own, theirs = letter(sql, NORA, MIA, needs_reply=True), letter(sql, MIA, NORA, "How many cups?", needs_reply=True)
    text = "Forty " + uuid.uuid4().hex
    r = as_(nora).post("/api/messages/final-text", json={"message_ids": [own, theirs], "body": text})
    assert r.status_code == 200 and r.json()["sent"] is True, r.text
    assert signed(sql, text) == [[NORA, MIA]]
    assert (status(sql, own), status(sql, theirs)) == ("new", "processed")


@pytest.mark.parametrize("door", ["reply", "dismiss", "state"])
def test_the_author_can_neither_answer_nor_close_and_is_told_what_to_do(sql, as_, nora, door):
    mid, text = letter(sql, NORA, MIA), "x" + uuid.uuid4().hex

    def go(who):
        if door == "reply":
            return as_(who).post("/api/messages/reply", json={"to_message_id": mid, "body": text})
        if door == "dismiss":
            return as_(who).post("/api/messages/dismiss", json={"message_id": mid})
        return as_(who).patch(f"/api/messages/{mid}/state", json={"status": "processed"})
    r = go(nora)
    assert r.status_code == 409 and "send a new message" in r.json()["detail"], r.text
    assert status(sql, mid) == "new" and signed(sql, text) == []
    assert go("other").status_code == 200
    assert status(sql, mid) == "processed"
    if door == "reply":
        assert signed(sql, text) == [[MIA, NORA]]


def test_a_letter_to_itself_is_a_person_on_its_own_line(sql, as_, nora):
    mid = letter(sql, NORA, NORA, "a caller asks", origin={"channel": "voice", "conversation": "voice:" + uuid.uuid4().hex})
    r = as_(nora).post("/api/messages/reply", json={"to_message_id": mid, "body": "At eight."})
    assert r.status_code == 200, r.text
    assert status(sql, mid) == "processed"


def test_one_mail_to_two_agents_is_answered_by_each_for_itself(sql, as_, nora):
    ann = person(sql, "admin", address=uuid.uuid4().hex[:8] + "@x.test", granted_to=[MIA, NORA])
    who = sql("SELECT handle FROM sn_config.contact_channels WHERE contact_id = %d" % ann["contact"])
    mine = arrives(sql, who, NORA + "@cafe.test", proof="dkim")
    hers = arrives(sql, who, MIA + "@cafe.test", proof="dkim")
    word = uuid.uuid4().hex
    assert as_(nora).post("/api/messages/reply", json={"to_message_id": hers, "body": word}).status_code == 404
    for caller, mid in ((nora, mine), ("other", hers)):
        r = as_(caller).post("/api/messages/reply", json={"to_message_id": mid, "body": word})
        assert r.status_code == 200, r.text
    assert signed(sql, word) == [[NORA + "@cafe.test", who], [MIA + "@cafe.test", who]]


def test_the_owner_still_releases_an_agents_answer(sql, as_):
    """An answer held for approval goes out by the owner's hand, from the agent's address."""
    ann = person(sql, "admin", address=uuid.uuid4().hex[:8] + "@x.test", granted_to=[NORA])
    who = sql("SELECT handle FROM sn_config.contact_channels WHERE contact_id = %d" % ann["contact"])
    mid, word = arrives(sql, who, NORA + "@cafe.test", proof="dkim"), uuid.uuid4().hex
    r = as_("owner").post("/api/messages/reply", json={"to_message_id": mid, "body": word})
    assert r.status_code == 200, r.text
    assert signed(sql, word) == [[NORA + "@cafe.test", who]]


def test_two_colleagues_called_into_one_chat_answer_each_for_itself(sql, as_, nora):
    import db
    from routes.desks import mention_from_chat
    sql("INSERT INTO sn_config.agents (tenant_id, slug, title, capability) "
        f"SELECT min(id), {_q(THIRD)}, {_q(THIRD)}, '' FROM sn_config.tenants ON CONFLICT DO NOTHING")
    sql("INSERT INTO sn_core.actor_roles (actor_id, role, source) VALUES "
        f"({_q('agent:' + THIRD)}, 'admin', 'owner_grant') ON CONFLICT (actor_id) DO NOTHING")
    did = desk(sql, person(sql, "admin")["id"], MIA)
    with db.cursor(commit=True) as cur:
        got = mention_from_chat(cur, did, MIA, f"@{NORA} @{THIRD} how many cups are left?")
    calls = {c["agent"]: c["id"] for c in got}
    assert set(calls) == {NORA, THIRD}
    word = uuid.uuid4().hex

    def answers(who, mid, text):
        return as_(who).post("/api/messages/reply", json={"to_message_id": mid, "body": word + text}).status_code
    assert answers(nora, calls[THIRD], " for the other") == 404
    assert answers("other", calls[NORA], " by the one who called") == 409
    assert answers(nora, calls[NORA], " forty") == 200
    assert answers("user", calls[THIRD], " fifty") == 200
    in_chat = json.loads(sql("SELECT json_agg(json_build_array(provenance_chain->>'answered_by', content) ORDER BY id) "
                             f"FROM sn_core.messages WHERE recipient = {_q('desk:' + did)} AND content LIKE {_q(word + '%')}"))
    assert in_chat == [[NORA, word + " forty"], [THIRD, word + " fifty"]]
