"""What a person receives is meant for them.

2026-12-25, a cafe on a demo node, thirty minutes with a real model: besides one letter under
a colleague's name, nine texts in people's chats were notes about the agent's own work. Each
test here is one of those cases, as it happened.
"""

from __future__ import annotations

import uuid

import pytest

from test_only_the_recipient_answers import letter, signed
from test_parallel_wakes import MIA, NORA, _several, _wakes, as_, clean  # noqa: F401
from test_trust_and_strangers import _q, desk, person, quiet, sql, status  # noqa: F401
from test_who_is_waiting import CHECKING, Chat, _due, chat, nora, reminders  # noqa: F401


@pytest.fixture
def guest(chat, sql):
    """The chat's owner came by a link: the login looks like an address."""
    login = "guest-" + uuid.uuid4().hex[:16] + "@guest.invalid"
    sql(f"UPDATE sn_config.users SET email = {_q(login)} WHERE id = {_q(chat.owner['id'])}")
    chat.owner["name"] = login
    return login


def _send(chat, to, text, headers=None, **more):
    return chat.as_("other").post("/api/messages/send", headers=headers or chat.headers(),
                                  json={"to": to, "body": text, **more})


# --- an answer "mailed" to the guest of this very chat --------------------------

@pytest.mark.parametrize("channel", [None, "email"])
def test_a_letter_to_the_guests_login_is_refused_and_the_answer_reaches_the_chat(chat, sql, guest, channel):
    """The node does not guess that the chat was meant: it says there is no mail and what is read."""
    asked = chat.writes("How much for five?")
    r = _send(chat, guest.upper() if channel else guest, "Five are $27.", **({"channel": channel} if channel else {}))
    assert r.status_code == 400 and "last text" in r.json()["detail"], r.text
    assert sql(f"SELECT count(*) FROM sn_core.messages WHERE recipient ILIKE {_q(guest)}") == "0", "nothing went by mail"
    chat.ends("Five are $27.")
    assert chat.shown() == ["Five are $27."]
    assert status(sql, asked) == "processed"


def test_another_guest_is_not_reached_from_this_chat(chat, sql, as_, guest):
    other, text = Chat(sql, as_), "For Ben " + uuid.uuid4().hex
    login = "guest-" + uuid.uuid4().hex[:16] + "@guest.invalid"
    sql(f"UPDATE sn_config.users SET email = {_q(login)} WHERE id = {_q(other.owner['id'])}")
    chat.writes("Tell Ben hello.")
    r = _send(chat, login, text)
    assert r.status_code == 400 and "nothing was sent" in r.json()["detail"], r.text
    assert signed(sql, text) == []


# --- a question to a colleague whose own letter is still open --------------------

def test_a_question_with_a_line_for_the_person_is_no_answer_to_the_colleague(chat, sql):
    asked = chat.writes("Three lattes with 20% off?")
    theirs = letter(sql, NORA, MIA, "Which order is it?",
                    origin={"channel": "internal", "conversation": chat.key})
    r = chat.ask(NORA, "Can we get more beans, and is 20% fine?")
    assert r.status_code == 200, r.text
    assert sql(f"SELECT metadata ? 'reply_to_message_id' FROM sn_core.messages WHERE id = {r.json()['id']}") == "f"
    assert status(sql, theirs) == "new", "the colleague's letter still waits for its own answer"
    assert chat.ends("We need to wait for Nora's reply.")["report"] is True
    assert chat.shown() == [CHECKING]
    assert status(sql, asked) == "awaiting_reply"


def test_a_plain_letter_back_is_a_new_letter(chat, sql):
    """An answer names its message; the node does not look for what a letter may answer."""
    chat.writes("Three lattes?")
    theirs = letter(sql, NORA, MIA, "Which order is it?",
                    origin={"channel": "internal", "conversation": chat.key})
    sql(f"UPDATE sn_core.message_state SET handed_at = now() WHERE message_id = {theirs}")
    r = _send(chat, NORA, "Order 5.")
    assert r.status_code == 200, r.text
    assert sql(f"SELECT metadata ? 'reply_to_message_id' FROM sn_core.messages WHERE id = {r.json()['id']}") == "f"
    assert status(sql, theirs) == "new"


def test_news_for_a_colleague_is_no_answer_to_a_letter_nobody_has_read(chat, sql):
    """"beans are back" closed a question about another matter that had come a moment before."""
    chat.writes("Three lattes?")
    theirs = letter(sql, NORA, MIA, "May I give 18% for order 73?", needs_reply=True,
                    origin={"channel": "internal", "conversation": chat.key})
    r = _send(chat, NORA, "Beans are back.")
    assert r.status_code == 200, r.text
    assert sql(f"SELECT metadata ? 'reply_to_message_id' FROM sn_core.messages WHERE id = {r.json()['id']}") == "f"
    assert status(sql, theirs) == "new", "it still wakes the one it was sent to"


# --- the report of a wake for other work ------------------------------------------

def test_the_report_of_a_general_wake_is_not_for_a_person_and_the_person_is_not_forgotten(chat, sql, as_):
    asked = chat.writes("Is the oat milk fresh?")
    sql(f"SELECT sn_core.hold_wait(ARRAY[{asked}::bigint])")
    note = letter(sql, NORA, MIA, "The purchase is booked.", news=True, origin={"channel": "internal", "conversation": chat.key})
    assert sql(f"SELECT conversation FROM sn_core.messages WHERE id = {note}") == chat.key
    end = {"message_ids": [note], "body": "Dismissed Nora's internal note. Ready for the next task."}
    r = as_("other").post("/api/messages/final-text", json=end)
    assert r.status_code == 200 and r.json()["sent"] is False, r.text
    assert chat.shown() == []
    assert status(sql, asked) == "awaiting_reply"
    sql(f"UPDATE sn_core.message_state SET status = 'processed' WHERE message_id = {note}")
    _wakes(as_)
    _due(sql, asked)
    nw, ref = chat.wake()
    assert chat.says(nw, ref, "It is fresh.") is True
    assert chat.shown() == ["It is fresh."]


def test_a_general_wake_still_answers_a_colleague(sql, as_, chat):
    asked, text = letter(sql, NORA, MIA, "How many cups?", needs_reply=True), "Forty " + uuid.uuid4().hex
    r = as_("other").post("/api/messages/final-text", json={"message_ids": [asked], "body": text})
    assert r.status_code == 200 and r.json()["sent"] is True, r.text
    assert signed(sql, text) == [[MIA, NORA]]


# --- a number that is no message -------------------------------------------------

@pytest.mark.parametrize("door", ["reply", "dismiss"])
def test_a_wrong_number_is_answered_with_the_right_one(chat, sql, door):
    asked = chat.writes("40 lb at $9?")
    sql(f"SELECT sn_core.hold_wait(ARRAY[{asked}::bigint])")
    got = letter(sql, NORA, MIA, "No, too much.", origin={"channel": "internal", "conversation": chat.key})
    nw, ref = chat.wake()
    assert got in nw["ids"]
    wrong = 2_000_000_000
    r = chat.as_("other").post("/api/messages/" + door, headers={**chat.headers(), "X-SN-Turn-Wake": ref},
                               json={"to_message_id": wrong, "body": "x"} if door == "reply" else {"message_id": wrong})
    assert r.status_code == 404 and "#%d" % got in r.json()["detail"], r.text


def test_outside_a_wake_it_says_only_that_there_is_none(chat):
    r = chat.as_("other").post("/api/messages/dismiss", json={"message_id": 2_000_000_000})
    assert r.status_code == 404 and r.json()["detail"] == "message not found"
