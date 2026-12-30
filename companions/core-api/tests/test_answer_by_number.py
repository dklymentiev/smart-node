"""An answer names the message it answers; a letter without a number is a new letter.

The node used to look for an open question between the two agents and record a new letter as the
answer to it. A question sent while an older one was open was taken for that answer: the older
question was closed, and nobody waited for the new one.
"""

from __future__ import annotations

import pytest

from test_parallel_wakes import MIA, NORA, as_, clean  # noqa: F401
from test_trust_and_strangers import _q, arrives, desk, pending, person, quiet, sql, status  # noqa: F401
from test_who_is_waiting import chat, nora, reminders  # noqa: F401


def _meta(sql, mid, key):
    return sql(f"SELECT coalesce(metadata->>'{key}', '') FROM sn_core.messages WHERE id = {mid}")


def _seen(sql, *ids):
    """Woken with it and not answered yet: the state in which a letter used to be taken for the answer."""
    for mid in ids:
        sql(f"UPDATE sn_core.message_state SET status = 'awaiting_reply', handed_at = now() WHERE message_id = {mid}")


def _send(as_, chat, who, to, text, **more):
    r = as_(who).post("/api/messages/send", headers=chat.headers(), json={
        "to": to, "body": text, "origin": {"channel": "internal", "conversation": chat.key}, **more})
    assert r.status_code == 200, r.text
    return r.json()["id"]


@pytest.fixture()
def asked(chat, sql):
    """Mia asked Nora two things for the guest of one chat; Nora has seen both."""
    chat.writes("Can I have 20% off, and is there oat milk?")
    first = chat.ask(NORA, "May I give 20%?").json()["id"]
    second = chat.ask(NORA, "Is there oat milk?").json()["id"]
    _seen(sql, first, second)
    return first, second


def test_a_new_question_stays_a_question_while_an_older_one_is_open(chat, sql, as_, asked, nora):
    new = _send(as_, chat, nora, MIA, "Which order is it for?", needs_reply=True)
    assert _meta(sql, new, "reply_to_message_id") == "" and _meta(sql, new, "needs_reply") == "true"
    assert status(sql, new) == "new", "Mia is woken by it"
    assert [status(sql, q) for q in asked] == ["awaiting_reply", "awaiting_reply"], "Mia still waits for both"


def test_an_answer_by_number_closes_that_question_and_no_other(chat, sql, as_, asked, nora):
    first, second = asked
    r = as_(nora).post("/api/messages/reply", headers=chat.headers(), json={"to_message_id": first, "body": "Up to 15%."})
    assert r.status_code == 200, r.text
    assert [status(sql, q) for q in asked] == ["processed", "awaiting_reply"]
    assert _meta(sql, r.json()["outbound_id"], "answered_by_mail") == "true", "Mia goes on in the chat with it"


def test_an_answer_written_as_a_new_letter_arrives_and_the_question_stays_open(chat, sql, as_, asked, nora):
    late = _send(as_, chat, nora, MIA, "Up to 15%.", needs_reply=False)
    assert status(sql, late) == "new", "the letter is not lost"
    assert [status(sql, q) for q in asked] == ["awaiting_reply", "awaiting_reply"], "and nothing is closed by guessing"
    assert "Up to 15%." not in chat.shown()


def test_a_letter_to_somebody_elses_chat_is_refused_and_names_the_way(chat, sql, as_, asked, nora):
    """It used to be readdressed to the asker as the answer to the newest question."""
    before = sql("SELECT count(*) FROM sn_core.messages")
    r = as_(nora).post("/api/messages/send", json={"to": chat.key, "body": "Up to 15%."})
    assert r.status_code == 403 and "inbox_reply" in r.json()["detail"], r.text
    assert sql("SELECT count(*) FROM sn_core.messages") == before
    assert [status(sql, q) for q in asked] == ["awaiting_reply", "awaiting_reply"]


def test_news_brings_no_question_and_closes_none(chat, sql, as_, asked, nora):
    """Nora is woken by something else than what she owes: her last words answer nobody."""
    news = _send(as_, chat, "other", NORA, "The guest is in a hurry.", needs_reply=False)
    nw, ref = chat.wake(NORA)
    assert nw["ids"] == [news] and nw["question"] is None
    assert chat.says(nw, ref, "Noted.", who=nora, slug=NORA) is False
    assert [status(sql, q) for q in asked] == ["awaiting_reply", "awaiting_reply"]


def test_two_questions_of_one_colleague_are_one_wake_and_one_answer(chat, sql, as_, nora):
    chat.writes("Can I have 20% off, and is there oat milk?")
    ids = [chat.ask(NORA, t).json()["id"] for t in ("May I give 20%?", "Is there oat milk?")]
    chat.ends("Waiting for Nora.")
    nw, ref = chat.wake(NORA)
    assert nw["ids"] == ids and nw["question"]["id"] == ids[-1]
    assert chat.says(nw, ref, "Up to 15%, and yes, there is.", who=nora, slug=NORA) is True
    assert [status(sql, q) for q in ids] == ["processed", "processed"]
    nw, ref = chat.wake()
    assert nw["question"]["id"] == chat.asked and nw["question"]["chat_so_far"], "the person's question, with their chat"
    assert chat.says(nw, ref, "15%, and we have oat milk.") is True
    assert chat.shown()[-1] == "15%, and we have oat milk." and status(sql, chat.asked) == "processed"


def test_a_mark_that_is_not_set_is_not_written(chat, sql, as_, nora):
    """The readers ask whether a mark is there (metadata ? 'origin'), so an empty one would count as set."""
    import json
    r = as_(nora).post("/api/messages/send", json={"to": MIA, "body": "Beans are back.", "needs_reply": False})
    assert r.status_code == 200, r.text
    marks = json.loads(sql(f"SELECT metadata FROM sn_core.messages WHERE id = {r.json()['id']}"))
    assert marks["source"] == "comm-send"
    assert not {"origin", "turn_conversation", "needs_reply", "urgent", "still_working"} & set(marks), marks
    assert all(v not in (None, False) for v in marks.values()), marks


@pytest.fixture()
def woken(chat):
    """Mia asked Nora for her guest, and Nora is in the wake that question gave her."""
    chat.writes("Can I have 20% off?")
    asked = chat.ask(NORA, "20% for order 7?").json()["id"]
    chat.ends("Waiting.")
    nw, ref = chat.wake(NORA)
    assert nw["question"]["id"] == asked
    return asked, nw, ref


def _from_the_wake(as_, chat, who, ref, to, text, **more):
    r = as_(who).post("/api/messages/send", headers={"X-SN-Turn-Trust": "minimal", "X-SN-Turn-Wake": ref}, json={
        "to": to, "body": text, "origin": {"channel": "internal", "conversation": chat.key}, **more})
    assert r.status_code == 200, r.text
    return r.json()


def test_a_program_that_writes_to_the_asker_in_the_wake_of_the_question_answers_it(chat, sql, as_, nora, woken):
    """The stand, 2026-12-28: the register sent the decision for the agent, the model had not
    named the number, and the decision came as a new letter: the seller's words for the guest went to
    the colleague who had decided. The wake knows its question; the model does not have to say it."""
    asked, nw, ref = woken
    got = _from_the_wake(as_, chat, nora, ref, MIA, "15% for order 7.")
    assert got["to"] == MIA and _meta(sql, got["id"], "reply_to_message_id") == str(asked)
    assert status(sql, asked) == "processed"
    assert chat.says(nw, ref, "I told Mia.", who=nora, slug=NORA) is False, "the answer is sent: the rest is a report"
    nw, ref = chat.wake()
    assert nw["question"]["id"] == chat.asked, "Mia goes on with her guest"
    assert chat.says(nw, ref, "You have 15% off.") is True
    assert chat.shown()[-1] == "You have 15% off."


@pytest.mark.parametrize("said", [True, False])
def test_what_the_writer_calls_a_question_or_news_stays_that(chat, sql, as_, nora, woken, said):
    asked, _, ref = woken
    got = _from_the_wake(as_, chat, nora, ref, MIA, "Which order is it for?", needs_reply=said)
    assert _meta(sql, got["id"], "reply_to_message_id") == "" and status(sql, asked) != "processed"


def test_a_letter_to_somebody_else_than_the_asker_is_a_new_letter(chat, sql, as_, nora, woken):
    asked, _, ref = woken
    sql("INSERT INTO sn_config.agents (tenant_id, slug, title, capability) SELECT min(id), 'permthird', 'Third', '' "
        "FROM sn_config.tenants ON CONFLICT DO NOTHING")
    got = _from_the_wake(as_, chat, nora, ref, "permthird", "Order 7 is a big one.")
    assert _meta(sql, got["id"], "reply_to_message_id") == "" and status(sql, asked) != "processed"
