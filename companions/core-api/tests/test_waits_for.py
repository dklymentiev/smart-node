"""A question knows what it waits for, and its state is changed in one place.

An agent that was asked something and had to ask somebody else first answered "I am asking Frank".
That closed the question: Frank's decision came later as a letter that answered nothing.
Now a question to a colleague is kept with the messages it was asked for, and they wait for it.
"""

from __future__ import annotations

import dataclasses
import uuid

import pytest

from test_answer_by_number import _meta, _send
from test_parallel_wakes import MIA, NORA, _several, as_, clean  # noqa: F401
from test_trust_and_strangers import _q, arrives, desk, pending, person, quiet, sql, status  # noqa: F401
from test_who_is_waiting import CHECKING, _due, _wakes, chat, nora, reminders  # noqa: F401

FRANK = "permfrank"


def _reply(as_, chat, who, mid, text, **more):
    return as_(who).post("/api/messages/reply", headers=chat.headers(), json={"to_message_id": mid, "body": text, **more})


@pytest.fixture
def frank(sql):
    """A third agent, two steps away from the person."""
    sql("INSERT INTO sn_config.agents (tenant_id, slug, title, capability) "
        f"SELECT min(id), {_q(FRANK)}, {_q(FRANK)}, '' FROM sn_config.tenants ON CONFLICT DO NOTHING")
    other = next(p for p in sql.people.values() if p.username == NORA)
    sql.people["frank"] = dataclasses.replace(other, username=FRANK)
    _several(sql, slug=FRANK)
    return "frank"


def _ends(chat, as_, who, nw, ref, text):
    """The end of a wake as the Runner does it: the last text, then what was left open."""
    r = as_(who).post("/api/messages/final-text", json={"message_ids": nw["ids"], "body": text})
    assert r.status_code == 200, r.text
    slug = chat.sql.people[who].username
    for mid in nw["ids"]:
        if status(chat.sql, mid) == "new":
            as_(who).post("/api/messages/dismiss", json={"message_id": mid, "auto": True})
    as_("owner").post(f"/api/agents/{slug}/runtime", json={"action": "release", "ref": ref, "conversation": chat.key})
    return r.json()["sent"]


@pytest.fixture
def passed_on(chat, sql, as_, nora, frank):
    """A person asks Mia, Mia asks Nora, and Nora must ask Frank first. Nora's wake is running."""
    chat.writes("Can I have 20% off?")
    first = chat.ask(NORA, "May I give 20%?").json()["id"]
    chat.ends("Waiting for Nora.")
    nw, ref = chat.wake(NORA)
    assert nw["ids"] == [first]
    second = _send(as_, chat, nora, FRANK, "20% for a regular?", needs_reply=True)
    return first, second, nw, ref


def _waits(sql, mid):
    return sql(f"SELECT sn_core.waits({mid})") in ("t", "true", "True", True)


def test_what_a_question_was_asked_for_waits_for_its_answer(chat, sql, passed_on):
    first, second, *_ = passed_on
    assert _waits(sql, chat.asked) and _waits(sql, first) and not _waits(sql, second)


def test_i_am_asking_somebody_is_not_taken_for_the_answer(chat, sql, as_, nora, passed_on):
    """Whatever it says, and without having to say that it is not done: the node knows it waits."""
    first, second, *_ = passed_on
    before = sql("SELECT count(*) FROM sn_core.messages")
    r = _reply(as_, chat, nora, first, "I am asking Frank.")
    assert r.status_code == 200 and r.json()["sent"] is False and f"#{second}" in r.json()["note"], r.text
    assert sql("SELECT count(*) FROM sn_core.messages") == before and status(sql, first) == "awaiting_reply"


def test_a_service_that_decides_by_rule_answers_though_its_agent_waits(chat, sql, as_, nora, frank, passed_on):
    first, second, nw, ref = passed_on
    assert _reply(as_, chat, nora, first, "Ten for now, that is final.", final=True).status_code == 200
    assert status(sql, first) == "processed" and not _waits(sql, first)
    assert _ends(chat, as_, nora, nw, ref, "The register has answered.") is False, "a report"
    assert _reply(as_, chat, frank, second, "Fifteen.").status_code == 200
    nw, ref = chat.wake(NORA)
    assert nw["question"] is None, "what Frank says now is news"
    assert _ends(chat, as_, nora, nw, ref, "Too late.") is False


@pytest.mark.parametrize("last", ["I have asked Frank.", "NO_REPLY", ""])
def test_the_decision_from_further_away_reaches_the_person(chat, sql, as_, nora, frank, passed_on, last):
    first, second, nw, ref = passed_on
    assert _ends(chat, as_, nora, nw, ref, last) is False
    assert status(sql, first) == "awaiting_reply"
    assert _reply(as_, chat, frank, second, "Fifteen, not more.").status_code == 200
    assert not _waits(sql, second)
    nw, ref = chat.wake(NORA)
    assert (nw["question"]["id"], nw["question"]["content"]) == (first, "May I give 20%?"), "the same question again"
    assert _ends(chat, as_, nora, nw, ref, "Fifteen.") is True
    assert status(sql, first) == "processed"
    nw, ref = chat.wake()
    assert _ends(chat, as_, "other", nw, ref, "You get 15%.") is True
    assert chat.shown() == [CHECKING, "You get 15%."]


def test_nobody_is_reminded_of_what_waits_for_somebody_else(chat, sql, as_, nora, passed_on):
    first, second, nw, ref = passed_on
    _ends(chat, as_, nora, nw, ref, "NO_REPLY")
    for _ in range(4):
        _due(sql, first)
        assert not _wakes(as_, NORA)
    assert status(sql, first) == "awaiting_reply"


def test_a_question_back_to_the_asker_keeps_nobody_waiting_for_himself(chat, sql, as_, nora):
    chat.writes("Can I have 20% off?")
    first = chat.ask(NORA, "May I give 20%?").json()["id"]
    chat.wake(NORA)
    _send(as_, chat, nora, MIA, "Which order?", needs_reply=True)
    assert not _waits(sql, first)


def test_a_reminder_is_the_question_itself(chat, sql, as_, nora):
    chat.writes("Can I have 20% off?")
    asked = chat.ask(NORA, "May I give 20%?").json()["id"]
    chat.ends("Waiting for Nora.")
    nw, ref = chat.wake(NORA)
    assert not nw["messages"][0]["reminder"]
    _ends(chat, as_, nora, nw, ref, "")
    letters = sql(f"SELECT count(*) FROM sn_core.messages WHERE recipient = {_q(NORA)}")
    assert _wakes(as_, NORA) == [], "not before its time"
    _due(sql, asked)
    nw, ref = chat.wake(NORA)
    assert nw["ids"] == [asked] and nw["messages"][0]["reminder"]
    assert sql(f"SELECT count(*) FROM sn_core.messages WHERE recipient = {_q(NORA)}") == letters, "no letter about the letter"
    assert _reply(as_, chat, nora, asked, "Fifteen.").status_code == 200
    assert status(sql, asked) == "processed"


def test_a_question_nobody_answers_ends_and_the_asker_is_told_once(chat, sql, as_, nora):
    chat.writes("Can I have 20% off?")
    asked = chat.ask(NORA, "May I give 20%?").json()["id"]
    chat.ends("Waiting for Nora.")
    wakes = 0
    while _wakes(as_, NORA) and wakes < 6:
        nw, ref = chat.wake(NORA)
        wakes += 1
        _ends(chat, as_, nora, nw, ref, "")
        assert _wakes(as_, NORA) == []
        _due(sql, asked)
    assert wakes == 2, "the first wake and one reminder: SN_REPLY_MAX_ATTEMPTS is 2"
    assert status(sql, asked) == "processed"
    assert "obligation:unanswered" in sql(f"SELECT tags::text FROM sn_core.message_state WHERE message_id = {asked}")
    told = f"SELECT count(*) FROM sn_core.messages WHERE recipient = {_q(MIA)} AND metadata->>'about_message_id' = '{asked}'"
    assert int(sql(told)) == 1
    _wakes(as_, NORA)
    assert int(sql(told)) == 1
    assert not _waits(sql, chat.asked), "and the person's message waits for nothing any more"


def test_the_state_of_a_question_is_written_in_one_place():
    """Two functions open and close a question; the routes call them."""
    import re
    from pathlib import Path
    text = (Path(__file__).parents[1] / "routes" / "messages.py").read_text(encoding="utf-8")
    assert not re.findall(r"SET status = 'awaiting_reply'", text)


def test_a_second_question_to_the_same_colleague_is_waited_for_too(chat, sql, as_, nora):
    """Nora answers with a question, Mia tells her and waits: the person's message still waits."""
    chat.writes("Can I have 20% off?")
    first = chat.ask(NORA, "May I give 20%?").json()["id"]
    chat.ends("Waiting for Nora.")
    nw, ref = chat.wake(NORA)
    assert _reply(as_, chat, nora, first, "For how many cups?").status_code == 200
    _ends(chat, as_, nora, nw, ref, "NO_REPLY")
    nw, ref = chat.wake()
    chat.ask(NORA, "For three.")
    assert _waits(sql, chat.asked)
    assert _ends(chat, as_, "other", nw, ref, "Told Nora it is three.") is False
    assert chat.shown() == [CHECKING]


def test_what_a_wake_is_there_to_answer(chat, sql):
    """The Runner used to work this out from its own reading of the inbox. Its own letters are
    owed nothing by an agent; a letter to itself is a person on its voice line."""
    from test_only_the_recipient_answers import letter
    here = {"origin": {"channel": "internal", "conversation": chat.key}}
    asks = [letter(sql, NORA, MIA, "q", needs_reply=True), letter(sql, NORA, MIA, "q", kind="chat", reason="mentioned"),
            letter(sql, NORA, MIA, "q", **here), letter(sql, MIA, MIA, "q", needs_reply=True),
            letter(sql, NORA, MIA, "q", **here, reply_to_message_id=1, answers_your_chat_question=True)]
    news = [letter(sql, NORA, MIA, "n"), letter(sql, NORA, MIA, "n", **here, news=True),
            letter(sql, NORA, MIA, "n", **here, reply_to_message_id=1), letter(sql, MIA, NORA, "n", needs_reply=True),
            letter(sql, MIA, NORA, "n", **here)]
    got = sql(f"SELECT array_agg(id)::text FROM sn_core.wake_questions({_q(MIA)}, ARRAY{asks + news}::bigint[])")
    assert sorted(map(int, got.strip("{}").split(","))) == asks


def test_a_question_that_came_by_mail_waits_for_the_colleague_too(chat, sql, as_, nora):
    """Its writer reads no "one moment"; the answer is held all the same, and goes out by mail."""
    sql("INSERT INTO sn_config.agent_channels (agent_id, channel_id, instance_ref, enabled) SELECT a.id, c.id, 'mia@node.test', "
        f"true FROM sn_config.agents a, sn_config.channels c WHERE a.slug = {_q(MIA)} AND c.slug = 'email' "
        "ON CONFLICT (agent_id, channel_id) DO NOTHING")
    box = sql("SELECT ac.instance_ref FROM sn_config.agent_channels ac JOIN sn_config.agents a ON a.id = ac.agent_id "
              f"JOIN sn_config.channels c ON c.id = ac.channel_id WHERE a.slug = {_q(MIA)} AND c.slug = 'email'")
    asked = int(sql("INSERT INTO sn_core.messages (channel_type, external_id, thread_id, direction, sender, recipient, content, "
                    f"metadata, tenant_id) SELECT 'email', gen_random_uuid()::text, 'mail-1', 'inbound', 'ann@x.test', {_q(box)}, "
                    "'Forty lattes?', '{\"subject\": \"Lattes\"}', min(id) FROM sn_config.tenants RETURNING id"))
    sql(f"UPDATE sn_core.message_state SET status = 'routed' WHERE message_id = {asked}")
    talk = sql(f"SELECT conversation FROM sn_core.messages WHERE id = {asked}")
    r = as_("other").post("/api/messages/send", headers={"X-SN-Turn-Conversation": talk, "X-SN-Turn-Trust": "standard"},
                          json={"to": NORA, "body": "Forty lattes by noon?", "needs_reply": True,
                                "origin": {"channel": "email", "conversation": talk}})
    assert r.status_code == 200, r.text
    assert sql(f"SELECT sn_core.turn_outcome({_q(MIA)}, {asked}, now() - interval '1 minute')") == "waiting"
    sql(f"SELECT sn_core.hold_wait(ARRAY[{asked}::bigint])")
    assert as_(nora).post("/api/messages/reply", json={"to_message_id": r.json()["id"], "body": "We can."}).status_code == 200
    nw = next(w for w in _wakes(as_) if (w["question"] or {}).get("id") == asked)
    sql(f"UPDATE sn_core.message_state SET handed_at = now() WHERE message_id = ANY(ARRAY{nw['ids']}::bigint[])")
    r = as_("other").post("/api/messages/final-text", json={"message_ids": nw["ids"], "body": "Forty by noon is fine."})
    assert r.json()["sent"] is True, r.text
    assert (r.json()["to"], status(sql, asked)) == ("ann@x.test", "processed")


def test_the_chat_shows_the_waiting_as_a_state_and_not_as_words(chat, sql, as_, nora):
    """An English sentence in a chat that may be in any language: a page draws a sign for it."""
    chat.writes("Fifty lattes at 30% off?")
    chat.ask(NORA, "30% for fifty?")
    sql("UPDATE sn_core.message_state SET status = 'processed' WHERE message_id IN "
        "(SELECT id FROM sn_core.messages WHERE metadata->>'source' = 'system-relay')")
    rows = as_("owner").get(f"/api/desks/{chat.key[5:]}/history").json()["messages"]
    assert [r["content"] for r in rows if r.get("checking")] == [CHECKING], rows
    assert [r["role"] for r in rows if not r.get("checking")] == ["user"], rows


@pytest.mark.parametrize("first_is", ["awaiting_reply", "processed"])
def test_a_question_is_never_asked_for_what_the_person_wrote_after_the_wake_began(chat, sql, as_, nora, first_is):
    """The stand, 2026-12-28: Mia was woken by a colleague and asked him again; the guest had
    just written something else, a chat turn answered it, and the answer was kept back as a note."""
    first = chat.writes("Can I have 20% off?")
    chat.ask(NORA, "20%?")
    chat.ends("Waiting.")
    nw, ref = chat.wake(NORA)
    chat.says(nw, ref, "For how many people?", who=nora, slug=NORA)
    nw, ref = chat.wake()
    sql(f"UPDATE sn_core.message_state SET status = {_q(first_is)} WHERE message_id = {first}")
    second = chat.writes("When do you close?")
    asked = chat.ask(NORA, "For two?", headers={"X-SN-Turn-Trust": "minimal", "X-SN-Turn-Wake": ref})
    assert asked.status_code == 200, asked.text
    assert not _waits(sql, second)
    assert _waits(sql, first) is (first_is == "awaiting_reply")
    assert chat.ends("At eight.")["report"] is False
    assert chat.shown() == [CHECKING, "At eight."]


# --- what the agent is told in the chat about its own questions -----------------------

def _asked(chat, slug=None):
    """What the agent's next turn in this chat is told about its questions: (to whom, state)."""
    from routes.desks import questions_asked
    return [(q["to"], q["state"]) for q in questions_asked(chat.id, slug or chat.agent)]


def test_a_chat_turn_knows_which_of_its_questions_still_wait(chat, sql, as_, nora):
    """The answer comes to a wake of its own. The chat's session went on saying "sent, you are woken with
    the answer", and an agent asked again in the chat said "still checking" and asked nobody (18 of 18
    such promises, 2026-12-28)."""
    chat.writes("Can I come on Friday?")
    assert _asked(chat) == []
    first = chat.ask(NORA, "Is Friday free?").json()["id"]
    chat.ends("Waiting for Nora.")
    assert _asked(chat) == [(NORA, "waiting")]
    assert _reply(as_, chat, nora, first, "Only the morning, the afternoon is kept for the board.").status_code == 200
    assert _asked(chat) == [(NORA, "waiting")], "the agent has not been given the answer yet"
    nw, ref = chat.wake()
    chat.says(nw, ref, "The morning is free.")
    assert _asked(chat) == [(NORA, "answered")]
    chat.ask(NORA, "And Monday?")
    assert _asked(chat) == [(NORA, "answered"), (NORA, "waiting")], "oldest first"


def test_what_the_colleague_said_does_not_come_into_the_chat(chat, sql, as_, nora):
    from routes.desks import questions_asked
    chat.writes("Can I come on Friday?")
    first = chat.ask(NORA, "Is Friday free?").json()["id"]
    _reply(as_, chat, nora, first, "Only the morning, the afternoon is kept for the board.")
    nw, ref = chat.wake()
    chat.says(nw, ref, "The morning is free.")
    told = questions_asked(chat.id, chat.agent)
    assert [set(q) for q in told] == [{"to", "asked_at", "state"}]
    assert "board" not in repr(told) and "Friday" not in repr(told)


def test_an_agent_is_told_of_its_own_questions_in_this_chat_only(chat, sql, as_, passed_on):
    from test_who_is_waiting import Chat
    assert _asked(chat) == [(NORA, "waiting")], "what Nora asked Frank is Nora's"
    assert _asked(chat, NORA) == [(FRANK, "waiting")]
    assert _asked(Chat(sql, as_)) == [], "another person's chat"


def test_a_question_nobody_answered_is_not_said_to_wait(chat, sql):
    chat.writes("Can I come on Friday?")
    first = chat.ask(NORA, "Is Friday free?").json()["id"]
    sql(f"UPDATE sn_core.message_state SET status = 'processed' WHERE message_id = {first}")
    assert _asked(chat) == [(NORA, "closed without an answer")]


# --- found by the review before 1.16.0 -----------------------------------------------

@pytest.fixture
def stopped(sql):
    def stop(slug):
        sql(f"UPDATE sn_config.agents SET enabled = false WHERE slug = {_q(slug)}")
    yield stop
    sql("UPDATE sn_config.agents SET enabled = true")


def test_a_person_is_told_that_the_colleague_is_stopped(chat, stopped):
    """The node said "tell the person" and then kept that very text back as a note."""
    chat.writes("Can I have 20% off?")
    stopped(NORA)
    assert "disabled" in chat.ask(NORA, "20%?").json()["note"]
    chat.ends("Nora is away, I cannot decide it today.")
    assert chat.shown() == [CHECKING, "Nora is away, I cannot decide it today."]


@pytest.mark.parametrize("why", ["stopped", "failing"])
def test_nobody_waits_for_a_colleague_the_node_has_given_up_on(chat, sql, stopped, why):
    """Nor is the person's message worked with more trust than they have: the note of the node about a stopped
    colleague carried none, and the guest's words came into a wake that may do everything."""
    from routes.messages import MessageUnhandled, message_held, message_unhandled
    chat.writes("Can I have 20% off?")
    asked = chat.ask(NORA, "20%?").json()["id"]
    chat.ends("Waiting for Nora.")
    if why == "stopped":
        stopped(NORA)
        message_held(asked)
    else:
        message_unhandled(asked, MessageUnhandled(reason="every wake failed"))
    nw, ref = chat.wake()
    assert nw["trust"] == "minimal" and nw["question"]["id"] == chat.asked
    assert chat.says(nw, ref, "Nora is away today, I cannot decide it.") is True
    assert chat.shown() == [CHECKING, "Nora is away today, I cannot decide it."]


def _box(sql, slug, address):
    sql("INSERT INTO sn_config.agent_channels (agent_id, channel_id, instance_ref, enabled) "
        f"SELECT a.id, c.id, {_q(address)}, true FROM sn_config.agents a, sn_config.channels c "
        f"WHERE a.slug = {_q(slug)} AND c.slug = 'email' "
        "ON CONFLICT (agent_id, channel_id) DO UPDATE SET instance_ref = EXCLUDED.instance_ref, enabled = true")


def _mail(sql, box, thread, text):
    return int(sql(
        "INSERT INTO sn_core.messages (channel_type, external_id, thread_id, direction, sender, recipient, content, "
        f" metadata, tenant_id) SELECT 'email', gen_random_uuid()::text, {_q(thread)}, 'inbound', 'ann@x.test', "
        f" {_q(box)}, {_q(text)}, '{{}}', min(id) FROM sn_config.tenants RETURNING id"))


@pytest.fixture
def mail(sql, as_):
    """Ann's letter to an agent, for which the agent has asked its colleagues."""
    sql("UPDATE sn_config.agents SET accepts_strangers = true")
    _box(sql, MIA, "mia@node.test")
    _box(sql, NORA, "nora@node.test")
    thread = "t-" + uuid.uuid4().hex

    def letter(box, text):
        return _mail(sql, box, thread, text)

    def asks(who, mid, *others):
        sql(f"UPDATE sn_core.message_state SET status = 'routed' WHERE message_id = {mid}")
        ids = [as_(who).post("/api/messages/send", json={"to": to, "body": "?", "needs_reply": True}, headers={
            "X-SN-Turn-Conversation": thread, "X-SN-Turn-Trust": "minimal"}).json()["id"] for to in others]
        sql(f"SELECT sn_core.hold_wait(ARRAY[{mid}::bigint])")
        return ids

    yield letter, asks
    sql("UPDATE sn_config.agents SET accepts_strangers = false")
    sql("DELETE FROM sn_config.agent_channels WHERE instance_ref IN ('mia@node.test', 'nora@node.test')")


def _answers(as_, who, mid, text):
    r = as_(who).post("/api/messages/reply", json={"to_message_id": mid, "body": text})
    assert r.status_code == 200, r.text
    return r.json()["outbound_id"]


def _handed(sql, *ids):
    """A wake that was given these has begun."""
    sql(f"UPDATE sn_core.message_state SET handed_at = clock_timestamp() WHERE message_id = ANY(ARRAY{list(ids)}::bigint[])")


def _last_text(as_, who, ids, text):
    r = as_(who).post("/api/messages/final-text", json={"message_ids": ids, "body": text})
    assert r.status_code == 200, r.text
    return r.json()["sent"]


def test_an_answer_leaves_open_what_still_waits_for_another_colleague(sql, as_, chat, nora, frank, mail):
    letter, asks = mail
    first = letter("mia@node.test", "Forty lattes, and a discount?")
    to_nora, to_frank = asks("other", first, NORA, FRANK)
    yes = _answers(as_, nora, to_nora, "Forty is fine.")
    second = letter("mia@node.test", "Are you open on Sunday?")
    _handed(sql, yes, second)
    assert _last_text(as_, "other", [yes, second], "Open on Sunday. The discount I am still checking.") is True
    assert (status(sql, first), status(sql, second)) == ("awaiting_reply", "processed")
    ten = _answers(as_, frank, to_frank, "Ten.")
    _handed(sql, ten)
    assert _last_text(as_, "other", [ten], "You get 10%.") is True


def test_the_answer_of_one_agent_leaves_the_letter_of_another_open(sql, as_, chat, nora, frank, mail):
    """One letter to two agents is one thread and two rows."""
    letter, asks = mail
    to_mia, to_nora = letter("mia@node.test", "Price and delivery?"), letter("nora@node.test", "Price and delivery?")
    [asked] = asks(nora, to_nora, FRANK)
    friday = _answers(as_, frank, asked, "Friday.")
    _handed(sql, friday)
    _answers(as_, "other", to_mia, "The price is 5.")
    assert status(sql, to_nora) == "awaiting_reply"
    assert _last_text(as_, nora, [friday], "Delivery on Friday.") is True
