"""Who is waiting: an answer or a report.

The node sent the last text of every turn to the person. After a letter to a colleague
that text was a note about the agent's own work, "Waiting for Alex's reply", in 50 turns
of 111 (2026-12-24). Now whoever writes to an agent waits until it answers, and the last
text is the answer only while somebody waits and the agent waits for nobody.
"""

from __future__ import annotations

import importlib.util
import json
import sys
import types
import uuid

import pytest

from disposable_pg import ROOT
from test_parallel_wakes import MIA, NORA, _several, _start, _turn, _wakes, as_, clean  # noqa: F401
from test_trust_and_strangers import _q, arrives, desk, pending, person, quiet, sql, status  # noqa: F401

CHECKING = "One moment, I am checking."      # the node's own line (routes/messages.py)


@pytest.fixture(autouse=True)
def reminders(monkeypatch, sql):
    monkeypatch.setenv("SN_REPLY_WAKE_WINDOW_SECONDS", "600")
    monkeypatch.setenv("SN_REPLY_MAX_ATTEMPTS", "2")
    yield
    sql("UPDATE sn_core.message_state SET status = 'processed' WHERE status IN ('new', 'routed', 'awaiting_reply')")


class Chat:
    """A guest's chat with an agent, driven the way the gateway and the Runner drive it."""

    def __init__(self, sql, as_, agent=MIA):
        self.sql, self.as_, self.agent = sql, as_, agent
        self.owner = person(sql, "guest")
        self.id = desk(sql, self.owner["id"], agent)
        self.key = "desk:" + self.id

    def writes(self, text):
        from routes.messages import _WebchatRecord, record_read, record_webchat, _ReadRecord
        got = record_webchat(_WebchatRecord(identity=self.owner["name"], session_id=self.id, agent=self.agent,
                                            turns=[{"role": "user", "text": text}]))
        self.asked = got["ids"][0]
        record_read(_ReadRecord(answering=self.asked, agent=self.agent))
        return self.asked

    def headers(self):
        return {"X-SN-Turn-Trust": "minimal", "X-SN-Turn-Conversation": self.key}

    def ask(self, to, text, headers=None, who="other", **more):
        return self.as_(who).post("/api/messages/send", headers=headers or self.headers(), json={
            "to": to, "body": text, "needs_reply": True,
            "origin": {"channel": "internal", "conversation": self.key}, **more})

    def ends(self, text):
        from routes.messages import _WebchatRecord, record_webchat
        return record_webchat(_WebchatRecord(session_id=self.id, agent=self.agent, answering=self.asked,
                                             turn_state="completed", turns=[{"role": "assistant", "text": text}]))

    def shown(self):
        """What the person sees from others, in order."""
        self.sql("UPDATE sn_core.message_state s SET status = 'processed' FROM sn_core.messages m "
                 f"WHERE m.id = s.message_id AND m.recipient = {_q(self.key)} AND s.status = 'new'")
        import db
        from routes.desks import desk_rows
        with db.cursor() as cur:
            cur.execute("SELECT tenant_id FROM sn_core.desks WHERE id::text = %s", (self.id,))
            rows = desk_rows(cur, self.id, cur.fetchone()["tenant_id"])
        return [r["content"] for r in rows if r["role"] == "assistant" and not r.get("silent")]

    def wake(self, slug=None):
        """The next wake for this chat, started."""
        slug = slug or self.agent
        nw = next((w for w in _wakes(self.as_, slug) if w.get("conversation") == self.key), None)
        assert nw, "nothing wakes the agent for this chat"
        ref = _start(self.as_, nw, slug=slug)
        assert ref
        return nw, ref

    def says(self, nw, ref, text, who="other", slug=None):
        r = self.as_("other" if who == "other" else who).post(
            "/api/messages/final-text", json={"message_ids": nw["ids"], "body": text})
        assert r.status_code == 200, r.text
        self.as_("owner").post(f"/api/agents/{slug or self.agent}/runtime",
                               json={"action": "release", "ref": ref, "conversation": self.key})
        self.sql("UPDATE sn_core.message_state SET status = 'processed' WHERE status = 'new' AND message_id = ANY("
                 f"ARRAY[{','.join(map(str, nw['ids']))}]::bigint[])")      # what the Runner closes after a wake
        return r.json()["sent"]


@pytest.fixture
def chat(sql, as_):
    _several(sql)
    _several(sql, slug=NORA)
    return Chat(sql, as_)


@pytest.fixture
def nora(sql):
    return next(k for k, p in sql.people.items() if p.username == NORA)


def _due(sql, mid):
    sql(f"UPDATE sn_core.message_state SET wake_next_at = now() - interval '1 second' WHERE message_id = {mid}")


# --- a question to a colleague from a chat ---------------------------------

def test_the_person_gets_the_line_then_the_answer_and_no_note(chat, sql, as_, nora):
    chat.writes("Can I have 20% off?")
    assert chat.ask(NORA, "20% for this guest?").status_code == 200
    assert chat.ends("Waiting for Nora's reply.")["report"] is True
    assert chat.shown() == [CHECKING]
    assert status(sql, chat.asked) == "awaiting_reply"
    nw, ref = chat.wake(NORA)
    assert chat.says(nw, ref, "Ten is enough.", who=nora, slug=NORA) is True
    assert chat.shown() == [CHECKING], "the colleague's words are not for the person"
    nw, ref = chat.wake()
    assert chat.says(nw, ref, "I can give you 10%.") is True
    assert chat.shown() == [CHECKING, "I can give you 10%."]
    assert status(sql, chat.asked) == "processed"


def test_the_report_stays_on_record(chat, sql):
    chat.writes("Can I have 20% off?")
    chat.ask(NORA, "20%?")
    chat.ends("Waiting for Nora's reply.")
    assert sql(f"SELECT content FROM sn_core.messages WHERE metadata->>'answering' = '{chat.asked}'") == "Waiting for Nora's reply."


def test_the_node_tells_the_person_once_that_their_agent_is_checking(chat, sql):
    """The agent only asks. It used to be refused until it wrote a line for the person."""
    chat.writes("Can I have 20% off?")
    assert chat.ask(NORA, "20%?").status_code == 200
    assert chat.shown() == [CHECKING], "at once, not at the end of the turn"
    assert chat.ask(NORA, "and for two?").status_code == 200
    chat.ends("Asked twice.")
    assert chat.shown() == [CHECKING]


def test_a_note_to_a_colleague_that_asks_nothing_needs_no_line(chat):
    chat.writes("One latte.")
    assert chat.ask(NORA, "sold one latte", needs_reply=False).status_code == 200
    assert chat.ends("Here is your latte.")["report"] is False
    assert chat.shown() == ["Here is your latte."]


def test_a_new_question_is_answered_while_the_first_one_waits(chat, sql):
    first = chat.writes("Can I have 20% off?")
    chat.ask(NORA, "20%?")
    chat.ends("Waiting.")
    sql("SELECT pg_sleep(0.01)")
    chat.writes("When do you close?")
    assert chat.ends("At eight.")["report"] is False
    assert chat.shown() == [CHECKING, "At eight."]
    assert status(sql, first) == "awaiting_reply"


@pytest.mark.parametrize("meanwhile", ["before the colleague answers", "after"])
def test_a_second_question_to_a_colleague_leaves_no_note_whatever_the_person_wrote_meanwhile(chat, sql, nora, meanwhile):
    """The stand, 2026-12-24: the guest wrote something else while Mia waited for Alex; Mia
    asked Alex again, and her note went to the guest, as if they had been told nothing."""
    first = chat.writes("Can I have 20% off?")
    chat.ask(NORA, "20%?")
    chat.ends("Waiting.")

    def something_else():
        chat.writes("When do you close?")
        chat.ends("At eight.")
    if meanwhile != "after":
        something_else()
    nw, ref = chat.wake(NORA)
    chat.says(nw, ref, "For how many cups?", who=nora, slug=NORA)
    nw, ref = chat.wake()
    if meanwhile == "after":
        something_else()
    assert chat.ask(NORA, "For three.").status_code == 200
    assert chat.says(nw, ref, "Told Nora it is three.") is False
    assert chat.shown() == [CHECKING, "At eight."]
    assert status(sql, first) == "awaiting_reply"
    nw, ref = chat.wake(NORA)
    chat.says(nw, ref, "Ten.", who=nora, slug=NORA)
    nw, ref = chat.wake()
    assert chat.says(nw, ref, "10% for you.") is True
    assert chat.shown()[-1] == "10% for you." and status(sql, first) == "processed"


# --- a person who waits though nobody was asked ------------------------------------

def _left_waiting(chat):
    """The person has the node's word that somebody is on it, and no answer: the colleague's
    answer came, and the wake for it ended without a word."""
    chat.sql(f"SELECT sn_core.hold_wait(ARRAY[{chat.asked}::bigint])")


def test_an_answer_sent_with_the_tool_makes_the_last_text_a_report(chat):
    chat.writes("Is the oat milk fresh?")
    r = chat.as_("other").post("/api/messages/send", headers=chat.headers(), json={"to": chat.key, "body": "Yes."})
    assert r.status_code == 200, r.text
    assert chat.ends("Told the guest it is fresh.")["report"] is True
    assert chat.shown() == ["Yes."]


@pytest.mark.parametrize("word", ["NO_REPLY", "[no_reply].", "NO_REPLYNO_REPLY"])
def test_f48_the_word_for_silence_is_never_a_letter(chat, sql, nora, word):
    """Alex answered Mia's question with inbox_reply("NO_REPLY"): she was woken and told the guest nothing (2026-12-24)."""
    chat.writes("Can I have 15% off?")
    chat.ask(NORA, "May I give 15%?")
    nw, ref = chat.wake(NORA)
    before = sql("SELECT count(*) FROM sn_core.messages")
    r = chat.as_(nora).post("/api/messages/reply", headers=_turn(ref), json={"to_message_id": nw["ids"][0], "body": word})
    assert r.status_code == 400 and "write the answer" in r.json()["detail"] and "inbox_dismiss" in r.json()["detail"], r.text
    r = chat.as_(nora).post("/api/messages/send", headers=_turn(ref), json={"to": MIA, "body": word})
    assert r.status_code == 400 and "nothing was sent" in r.json()["detail"], r.text
    assert sql("SELECT count(*) FROM sn_core.messages") == before
    r = chat.as_(nora).post("/api/messages/reply", headers=_turn(ref), json={"to_message_id": nw["ids"][0], "body": "Ten is enough."})
    assert r.status_code == 200, "the question was still open, " + r.text


def test_f48_the_word_written_twice_is_silence_in_the_chat_too(chat):
    chat.writes("Thanks!")
    chat.ends("NO_REPLYNO_REPLY")
    assert chat.shown() == []


def test_a_person_left_waiting_is_reminded_about_and_then_told_honestly(chat, sql):
    chat.writes("Is the oat milk fresh?")
    _left_waiting(chat)
    assert _wakes(chat.as_) == [], "not before its time"
    _due(sql, chat.asked)
    nw, ref = chat.wake()
    assert "Is the oat milk fresh?" in nw["messages"][0]["content"] and nw["question"]["id"] == chat.asked
    assert chat.says(nw, ref, "") is False
    assert status(sql, chat.asked) == "awaiting_reply"
    _due(sql, chat.asked)
    assert _wakes(chat.as_) == []
    assert status(sql, chat.asked) == "processed"
    (seen,) = chat.shown()
    assert seen.startswith("There is no answer to your message")


def test_the_answer_after_a_reminder_reaches_the_person(chat, sql):
    chat.writes("Is the oat milk fresh?")
    _left_waiting(chat)
    _wakes(chat.as_)
    _due(sql, chat.asked)
    nw, ref = chat.wake()
    assert chat.says(nw, ref, "It is fresh.") is True
    assert chat.shown() == ["It is fresh."]
    assert status(sql, chat.asked) == "processed"


def test_nobody_is_reminded_about_a_person_while_a_colleague_is_asked(chat, sql):
    chat.writes("Can I have 20% off?")
    chat.ask(NORA, "20%?")
    chat.ends("Waiting.")
    for _ in range(4):
        _due(sql, chat.asked)
        assert not [w for w in _wakes(chat.as_) if w["conversation"] == chat.key]
    assert status(sql, chat.asked) == "awaiting_reply"


# --- several who wait, several turns at once ---------------------------------------

def test_two_who_ask_get_a_wake_and_an_answer_each(sql, as_):
    """One text cannot answer two, so a wake is given one question."""
    _several(sql, 1)
    ids = [int(sql(
        "INSERT INTO sn_core.messages (channel_type, external_id, direction, sender, recipient, content, metadata, tenant_id) "
        f"SELECT 'internal', {_q(uuid.uuid4())}, 'inbound', {_q(who)}, {_q(MIA)}, 'how much?', "
        """'{"needs_reply": true, "trust": "full"}', min(id) FROM sn_config.tenants RETURNING id"""))
        for who in (NORA, "owner-agent")]
    for mid, text in zip(ids, ("Five.", "Six.")):
        (nw,) = _wakes(as_)
        assert (nw["ids"], nw["question"]["id"], nw["question"]["content"]) == ([mid], mid, "how much?")
        assert _start(as_, {"conversation": None, **nw})
        assert as_("other").post("/api/messages/final-text", json={"message_ids": nw["ids"], "body": text}).json()["sent"]
        as_("owner").post(f"/api/agents/{MIA}/runtime", json={"action": "release"})
    got = sql("SELECT string_agg(recipient || ' ' || content, '|' ORDER BY id) FROM sn_core.messages "
              f"WHERE metadata->>'reply_to_message_id' IN ('{ids[0]}', '{ids[1]}')")
    assert got == f"{NORA} Five.|owner-agent Six."


def test_two_chats_at_the_same_moment_do_not_count_each_other_s_messages(sql, as_):
    _several(sql)
    a, b = Chat(sql, as_), Chat(sql, as_)
    a.writes("Is it fresh?")
    b.writes("Do you have cake?")
    r = as_("other").post("/api/messages/send", headers=a.headers(), json={"to": a.key, "body": "Fresh."})
    assert r.status_code == 200, r.text
    assert a.ask(NORA, "how fresh?").status_code == 200       # it has answered: nobody waits there
    assert b.ends("Yes, carrot cake.")["report"] is False
    assert a.ends("Told them.")["report"] is True
    assert (a.shown(), b.shown()) == (["Fresh."], ["Yes, carrot cake."])


# --- work nobody waits for, and @name -----------------------------------------------

def test_background_work_says_nothing_in_any_chat(chat, sql):
    mid = int(sql("INSERT INTO sn_core.messages (channel_type, external_id, direction, sender, recipient, content, metadata, tenant_id) "
                  f"SELECT 'system', {_q(uuid.uuid4())}, 'inbound', 'node', {_q(MIA)}, 'count the stock', '{{}}', min(id) "
                  "FROM sn_config.tenants RETURNING id"))
    before = sql("SELECT count(*) FROM sn_core.messages")
    r = chat.as_("other").post("/api/messages/final-text", json={"message_ids": [mid], "body": "Counted."})
    assert r.json()["sent"] is False and sql("SELECT count(*) FROM sn_core.messages") == before


def test_a_colleague_called_into_the_chat_and_one_final_answer(chat, sql, nora):
    # a person with an account: in a guest's chat a name calls nobody
    sql(f"UPDATE sn_config.users SET role = 'user' WHERE id = {chat.owner['id']}")
    sql(f"UPDATE sn_core.actor_roles SET role = 'user' WHERE actor_id = '{chat.owner['actor']}'")
    chat.writes("How fresh is the milk?")
    assert chat.ends(f"I'll ask. @{NORA} when did the milk come?")["report"] is False
    nw, ref = chat.wake(NORA)
    assert chat.says(nw, ref, "This morning.", who=nora, slug=NORA) is True
    nw, ref = chat.wake()
    assert chat.says(nw, ref, "It came this morning, so it is fresh.") is True
    assert chat.shown() == [f"I'll ask. @{NORA} when did the milk come?", "This morning.",
                            "It came this morning, so it is fresh."]
    assert not [w for w in _wakes(chat.as_, NORA) + _wakes(chat.as_) if w["conversation"] == chat.key]


# --- the fast channels: the same rule from the communication service ------------

@pytest.fixture
def telegram(sql, monkeypatch):
    """dispatch.py itself on this database; only the model and the wire are not real."""
    import db as core_db
    import psycopg2
    monkeypatch.syspath_prepend(str(ROOT / "companions/communication"))
    for name in [n for n in sys.modules if n == "common" or n.startswith("common.")]:
        monkeypatch.delitem(sys.modules, name)
    with core_db.cursor() as cur:
        params = cur.connection.get_dsn_parameters()
    where = {k: params[k] for k in ("host", "port", "dbname", "user") if params.get(k)}

    def query(text, args=None, fetch=False):
        conn = psycopg2.connect(options="-c search_path=sn_core,sn_config,public", **where)
        try:
            conn.autocommit = True
            cur = conn.cursor()
            cur.execute(text, args or ())
            return cur.fetchall() if fetch else None
        finally:
            conn.close()

    common = types.ModuleType("common")
    common.contacts = types.SimpleNamespace(admit=lambda *a: (True, "allowed"), enabled=lambda: True,
                                            FAILED_TOLD_TAG="failed-told")
    common.attachments = types.SimpleNamespace()
    common.db = types.SimpleNamespace(TRUST=("minimal", "standard", "trusted", "full"), query=query,
                                      message_trust=lambda i: "standard", emit_turn=lambda *a: None)
    common.mailrules = types.SimpleNamespace(is_auto_generated=lambda *a: False)
    config = types.ModuleType("common.config")
    config.LOG, config.get, config.require = lambda *a, **k: None, lambda _k, default="": default, lambda _k: "x"
    monkeypatch.setitem(sys.modules, "common", common)
    monkeypatch.setitem(sys.modules, "common.config", config)
    spec = importlib.util.spec_from_file_location("dispatch_waiting", ROOT / "companions/communication/dispatch.py")
    d = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(d)
    sql("INSERT INTO sn_config.agent_channels (agent_id, channel_id, instance_ref, enabled) "
        f"SELECT a.id, c.id, 'mia_bot', true FROM sn_config.agents a, sn_config.channels c WHERE a.slug = {_q(MIA)} "
        "AND c.slug = 'telegram' AND NOT EXISTS (SELECT 1 FROM sn_config.agent_channels x WHERE x.instance_ref = 'mia_bot')")
    d._resolve_mailbox = lambda *a, **k: ("mia_bot", MIA)
    d._claim_agent, d._release_agent = lambda *a: True, lambda *a: None
    who = str(uuid.uuid4().int)[:9]
    out = []
    d._DELIVERERS["telegram"] = lambda reply, *a, **k: out.append(reply)

    def turn(does, last):
        mid = int(sql("INSERT INTO sn_core.messages (channel_type, channel_id, external_id, thread_id, direction, sender, recipient, "
                      f"content, metadata, tenant_id) SELECT 'telegram', 'mia_bot', {_q(uuid.uuid4())}, {_q(who)}, 'inbound', {_q(who)}, "
                      "'mia_bot', 'question', '{}', min(id) FROM sn_config.tenants RETURNING id"))

        def brin(*a, **k):
            does({"X-SN-Turn-Trust": "standard", "X-SN-Turn-Conversation": who}, mid)
            return {"content": last, "final_answer": last, "actions": [{"name": "Bash", "input": {"command": "comm.sh send"}}]}
        d._ask_brin = brin
        out.clear()
        d._handle(mid, "telegram", who, "mia_bot", "question", {"chat_id": who}, who, "x:%d" % mid, "mia_bot")
        return list(out), mid
    turn.who = who
    return turn


def _sent_to(sql, who):
    got = sql(f"SELECT coalesce(string_agg(content, '|' ORDER BY id), '') FROM sn_core.messages WHERE recipient = {_q(who)} "
              "AND channel_type = 'telegram' AND direction = 'outbound'")
    return got.split("|") if got else []


@pytest.mark.parametrize("how", ["send", "send without naming the turn", "reply"])
def test_an_answer_sent_from_a_shell_is_one_message_not_two(telegram, as_, sql, how):
    """John sent the answer with comm.sh, and "Sent. Waiting on his pick" followed it."""
    def does(headers, mid):
        r = (as_("other").post("/api/messages/reply", headers=headers, json={"to_message_id": mid, "body": "Pick A or B."})
             if how == "reply" else
             as_("other").post("/api/messages/send", headers=headers if how == "send" else {},
                               json={"to": telegram.who, "channel": "telegram", "body": "Pick A or B."}))
        assert r.status_code == 200, r.text
    out, mid = telegram(does, "Sent. Waiting on his pick.")
    assert out == [] and _sent_to(sql, telegram.who) == ["Pick A or B."]
    assert status(sql, mid) == "processed"


def test_a_message_to_somebody_else_is_not_the_answer(telegram, as_):
    def does(headers, mid):
        r = as_("other").post("/api/messages/send", headers=headers,
                              json={"to": "555000111", "channel": "telegram", "body": "for another person"})
        assert r.status_code == 200, r.text
    out, _ = telegram(does, "Passed on.")
    assert out == ["Passed on."]


def test_an_ordinary_answer_is_delivered(telegram, sql):
    out, mid = telegram(lambda headers, mid: None, "At eight.")
    assert out == ["At eight."] and status(sql, mid) == "processed"


def test_a_colleague_asked_from_telegram_and_the_answer_that_follows(telegram, as_, sql, nora):
    _several(sql)
    _several(sql, slug=NORA)

    def does(headers, mid):
        r = as_("other").post("/api/messages/send", headers=headers,
                              json={"to": NORA, "body": "telegram: 20%?", "needs_reply": True})
        assert r.status_code == 200, r.text
    out, mid = telegram(does, "Waiting for Nora.")
    assert out == [] and _sent_to(sql, telegram.who) == [CHECKING]
    assert status(sql, mid) == "awaiting_reply"
    q = int(sql("SELECT id FROM sn_core.messages WHERE content = 'telegram: 20%?' ORDER BY id DESC LIMIT 1"))
    r = as_(nora).post("/api/messages/reply", json={"to_message_id": q, "body": "Ten."})
    assert r.status_code == 200, r.text
    nw = next(w for w in _wakes(as_) if w.get("conversation") == telegram.who)
    ref = _start(as_, nw)
    r = as_("other").post("/api/messages/final-text", json={"message_ids": nw["ids"], "body": "You get 10%."})
    assert r.json()["sent"] is True, r.text
    assert _sent_to(sql, telegram.who) == [CHECKING, "You get 10%."] and status(sql, mid) == "processed"
    assert ref


# --- a colleague is reminded of a question that came from a chat ----------

@pytest.mark.parametrize("by", ["number", "plain text"])
def test_a_colleague_is_reminded_with_the_question_in_hand(chat, sql, as_, nora, by):
    """The manager had asked further and heard nothing. The reminder woke him with "start with your
    inbox, else take a task": neither the letter nor what it asked was in front of him (2026-12-26)."""
    chat.writes("Can I have 20% off?")
    asked = chat.ask(NORA, "May I give 20% for order 73?").json()["id"]
    chat.ends("Waiting for Nora.")
    sql(f"UPDATE sn_core.message_state SET status = 'awaiting_reply', handed_at = now(), wake_attempts = 1, "
        f"wake_next_at = now() - interval '1 second' WHERE message_id = {asked}")
    nw, ref = chat.wake(NORA)
    assert nw["reason"] == "chat" and "desk:" + nw["desk"] == chat.key and nw["chat_agent"] == MIA
    (m,) = nw["messages"]
    assert m["id"] == asked and m["content"] == "May I give 20% for order 73?" and m["reminder"]      # the question itself
    if by == "plain text":
        assert chat.says(nw, ref, "Fifteen, not more.", who=nora, slug=NORA) is True
    else:
        r = as_(nora).post("/api/messages/reply", headers={**chat.headers(), "X-SN-Turn-Wake": ref},
                           json={"to_message_id": asked, "body": "Fifteen, not more."})
        assert r.status_code == 200, r.text
    assert status(sql, asked) == "processed"
    assert sql(f"SELECT recipient FROM sn_core.messages WHERE metadata->>'reply_to_message_id' = '{asked}'") == MIA
    assert "Fifteen, not more." not in chat.shown(), "it is for the seller, not for the person"
