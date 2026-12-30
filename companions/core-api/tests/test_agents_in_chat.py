"""Agents speak in the chat itself, as people in a group chat do.

A colleague's answer reached the chat as a copy prefixed "Answer from jess:";
the chat's agent could ask a colleague only by internal mail, which the person
never saw; and only the person could call someone with @. Now:

- a colleague's answer is its own message in the chat, its sender recorded by
  the node (provenance answered_by), with no prefix in the text;
- @name in an agent's message in the chat (the chat agent's answer, or a
  colleague's answer relayed into it) calls that agent there, exactly as the
  person's @name does, and the answer comes back into the chat;
- each direction (X calls Y) wakes once until the person writes again: a chain
  ends on an answer that calls nobody new, with no count anywhere.
"""

from __future__ import annotations

import json
import uuid

import pytest
from fastapi import HTTPException

from disposable_pg import disposable_database


@pytest.fixture(scope="module")
def db():
    with disposable_database() as sql:
        tenant = int(sql("SELECT min(id) FROM sn_config.tenants"))
        for slug in ("milo", "jess", "theo"):
            sql("INSERT INTO sn_config.agents (tenant_id, slug, title, capability) "
                f"VALUES ({tenant}, '{slug}', '{slug.title()}', '')")
        yield sql


@pytest.fixture
def chat(db):
    import db as dbmod

    desk = str(uuid.uuid4())
    tenant = int(db("SELECT min(id) FROM sn_config.tenants"))
    db(f"INSERT INTO sn_core.desks (id, tenant_id, owner_user_id, title, metadata) VALUES "
       f"('{desk}', {tenant}, (SELECT min(id) FROM sn_config.users), 'Events', '{{\"agent\": \"milo\"}}')")

    def person(text):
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
            cur.execute("UPDATE sn_core.message_state SET status = 'processed' WHERE message_id = %s", (mid,))
            return mid

    def answer(text, state="completed"):
        from routes.messages import _WebchatRecord, _record_answer, _WebchatTurn
        q = person("a question")
        body = _WebchatRecord(identity="admin", session_id=desk, agent="milo", answering=q,
                              turn_state=state, tools=[], turns=[_WebchatTurn(role="assistant", text=text)])
        with dbmod.cursor(commit=True) as cur:
            cur.execute("SET LOCAL search_path TO sn_core, sn_config, public")
            return _record_answer(cur, body, "milo", body.turns)

    def relay(text, answered_by):
        from routes.messages import _system_relay
        with dbmod.cursor(commit=True) as cur:
            rid, _calls = _system_relay(cur, f"desk:{desk}", None, answered_by,
                                        {"channel": "internal", "conversation": f"desk:{desk}"},
                                        text, tenant)
            # the message watcher's delivery decision: a system relay passes
            cur.execute("UPDATE sn_core.message_state SET status = 'processed' WHERE message_id = %s", (rid,))
            return rid

    def mentions(**where):
        with dbmod.cursor() as cur:
            cur.execute(
                "SELECT m.id, m.sender, m.recipient, m.content, m.metadata, ms.status "
                "FROM sn_core.messages m JOIN sn_core.message_state ms ON ms.message_id = m.id "
                "WHERE m.metadata->>'kind' = 'chat' AND m.metadata->>'reason' = 'mentioned' "
                "  AND m.metadata->'origin'->>'conversation' = %s ORDER BY m.id", (f"desk:{desk}",))
            return cur.fetchall()

    return desk, person, answer, relay, mentions


# --- step 4: a colleague's answer is its own message ---------------------------

def test_a_colleagues_answer_is_its_own_message_without_a_prefix(chat):
    from routes.desks import desk_history
    from types import SimpleNamespace
    desk, person, answer, relay, _ = chat
    relay("free on the 5th", answered_by="jess")
    tenant = SimpleNamespace(tenant_id=None, role="user", actor_id=None)
    import db as dbmod
    with dbmod.cursor() as cur:
        cur.execute("SELECT tenant_id FROM sn_core.desks WHERE id = %s::uuid", (desk,))
        tenant.tenant_id = cur.fetchone()["tenant_id"]
    last = desk_history(desk, tenant)["messages"][-1]
    assert last["content"] == "free on the 5th"
    assert last["author"] == "jess"


def test_the_card_for_a_colleague_names_who_said_what_from_the_record(chat):
    """The rows come from desk_rows, which reads an old relay's line (pass 3)."""
    import inspect
    from routes import desks
    from routes.desks import _chat_card
    turns = [{"role": "assistant", "content": "free on the 5th", "author": "jess", "kind": "relay"},
             {"role": "assistant", "content": "18 lb", "author": "theo", "kind": "relay"}]
    card = _chat_card({"agent": "milo", "title": "Events"}, "admin", "theo", turns)
    assert "jess: free on the 5th" in card
    assert "theo: 18 lb" in card
    assert "Answer from" not in inspect.getsource(desks._chat_card)


def test_chat_history_says_who_wrote_each_turn():
    import inspect
    from routes import messages
    src = inspect.getsource(messages.chat_history_for_message)
    assert '"author": t.get("author")' in src


# --- step 5: @name from an agent in the chat -----------------------------------

def test_the_chat_agent_calls_a_colleague_with_at_name(chat):
    desk, person, answer, relay, mentions = chat
    answer("I will ask her. @jess are you free on the 5th?")
    got = mentions()
    assert [(m["sender"], m["recipient"], m["status"]) for m in got] == [("milo", "jess", "new")]
    assert "@jess are you free on the 5th?" in got[0]["content"]
    assert "inbox_reply" in got[0]["content"]
    assert got[0]["metadata"]["desk_id"] == desk


def test_only_a_real_call_counts(chat):
    desk, person, answer, relay, mentions = chat
    answer("Write to ann@example.com. `@jess` is a handle.\n> @theo said so\n"
           "```\n@theo in code\n```\nMe, @milo, and @nobody.")
    assert mentions() == []


def test_an_answer_that_did_not_complete_calls_nobody(chat):
    desk, person, answer, relay, mentions = chat
    answer("@jess half a sentence", state="stopped")
    answer("@jess", state="errored")
    assert mentions() == []


def test_a_colleague_can_call_another_and_its_answer_comes_back_to_the_chat(chat):
    from routes.messages import _relay_desk_for
    import db as dbmod
    desk, person, answer, relay, mentions = chat
    relay("Not sure. @theo how much gin is in stock?", answered_by="jess")
    m = mentions()[-1]
    assert (m["sender"], m["recipient"], m["status"]) == ("jess", "theo", "new")
    with dbmod.cursor() as cur:
        assert _relay_desk_for(cur, m["metadata"]["origin"], "jess", m["metadata"],
                               answering="theo") == f"desk:{desk}"


def test_a_colleague_can_call_the_chats_own_agent(chat):
    desk, person, answer, relay, mentions = chat
    relay("Done. @milo tell the person it is booked.", answered_by="jess")
    assert [(m["sender"], m["recipient"]) for m in mentions()] == [("jess", "milo")]


# --- step 6: each direction wakes once until the person writes -----------------

def test_the_same_call_again_is_written_but_wakes_nobody(chat):
    desk, person, answer, relay, mentions = chat
    answer("@jess one")
    answer("@jess two")      # each answer() writes a person row first: reset
    assert [m["status"] for m in mentions()] == ["new", "new"]
    relay("@milo back to you", answered_by="jess")
    relay("@milo and again", answered_by="jess")   # no person message between
    got = [(m["sender"], m["recipient"], m["status"], m["metadata"].get("suppressed")) for m in mentions()]
    assert got[-2:] == [("jess", "milo", "new", None), ("jess", "milo", "processed", "edge")]


def test_the_other_direction_is_its_own_edge(chat):
    desk, person, answer, relay, mentions = chat
    answer("@jess are you free?")
    relay("@milo yes, and @theo please hold the room", answered_by="jess")
    relay("@jess held", answered_by="theo")
    assert [(m["sender"], m["recipient"], m["status"]) for m in mentions()] == [
        ("milo", "jess", "new"), ("jess", "milo", "new"), ("jess", "theo", "new"),
        ("theo", "jess", "new")]


def test_a_person_message_opens_every_edge_again(chat):
    desk, person, answer, relay, mentions = chat
    relay("@theo one", answered_by="jess")
    relay("@theo two", answered_by="jess")
    person("go on")
    relay("@theo three", answered_by="jess")
    assert [m["status"] for m in mentions()] == ["new", "processed", "new"]


# --- the asker goes on once its question is answered ---------------------------

def test_an_agent_that_called_a_colleague_is_woken_by_the_answer(chat):
    """The person asked Milo to ask Theo and then go on; Theo's answer was in
    the chat and Milo never heard of it (owner, 2026-11-25). An answer to an
    agent's own @question is shown in the chat and wakes that agent too."""
    import db as dbmod
    from routes.messages import reply_to_message, MessageReply
    from auth import Principal
    desk, person, answer, relay, mentions = chat
    answer("@theo how much gin?")
    m = mentions()[-1]
    with dbmod.cursor() as cur:
        cur.execute("SELECT min(id) AS t FROM sn_config.tenants")
        tenant = cur.fetchone()["t"]
    theo = Principal(username="theo", user_id=-7, tenant_id=tenant, role="agent",
                     actor_id="agent:theo", actor_kind="agent")
    import routes.messages as msgs
    orig = msgs._refuse_outside_wake
    msgs._refuse_outside_wake = lambda *a, **k: None
    try:
        reply_to_message(MessageReply(to_message_id=m["id"], body="5,091 bottles."), principal=theo)
    finally:
        msgs._refuse_outside_wake = orig
    with dbmod.cursor() as cur:
        cur.execute(
            "SELECT m.recipient, ms.status FROM sn_core.messages m "
            "JOIN sn_core.message_state ms ON ms.message_id = m.id "
            "WHERE m.metadata->>'reply_to_message_id' = %s", (str(m["id"]),))
        back = cur.fetchone()
        cur.execute("SELECT count(*) AS n FROM sn_core.messages WHERE recipient = %s "
                    "AND content = '5,091 bottles.'", (f"desk:{desk}",))
        shown = cur.fetchone()["n"]
    assert shown == 1, "the answer is in the chat"
    assert (back["recipient"], back["status"]) == ("milo", "new"), "and Milo is woken by it"


def test_the_agent_goes_on_in_the_chat_not_in_the_colleagues_mail(chat):
    """Woken by Theo's answer, Milo answered it: that went to Theo only (a reply
    to a reply is never relayed), the person saw nothing, and Theo was woken
    again (demo, 2026-11-25). Going on after its own question's answer, the
    chat's agent speaks in the chat, and the colleague is not woken."""
    import db as dbmod
    from routes.messages import reply_to_message, MessageReply
    from auth import Principal
    import routes.messages as msgs
    desk, person, answer, relay, mentions = chat
    answer("@theo how much rye?")
    m = mentions()[-1]
    with dbmod.cursor() as cur:
        cur.execute("SELECT min(id) AS t FROM sn_config.tenants")
        tenant = cur.fetchone()["t"]
    who = lambda s: Principal(username=s, user_id=-7, tenant_id=tenant, role="agent",
                              actor_id="agent:" + s, actor_kind="agent")
    orig = msgs._refuse_outside_wake
    msgs._refuse_outside_wake = lambda *a, **k: None
    try:
        reply_to_message(MessageReply(to_message_id=m["id"], body="3,497 bottles."), principal=who("theo"))
        with dbmod.cursor() as cur:
            cur.execute("SELECT id FROM sn_core.messages WHERE metadata->>'reply_to_message_id' = %s",
                        (str(m["id"]),))
            theos = cur.fetchone()["id"]
        reply_to_message(MessageReply(to_message_id=theos, body="Enough for 12 guests: one bottle."),
                         principal=who("milo"))
    finally:
        msgs._refuse_outside_wake = orig
    with dbmod.cursor() as cur:
        cur.execute("SELECT provenance_chain->>'answered_by' AS by FROM sn_core.messages "
                    "WHERE recipient = %s AND content = 'Enough for 12 guests: one bottle.'", (f"desk:{desk}",))
        shown = cur.fetchall()
        cur.execute("SELECT ms.status FROM sn_core.messages m JOIN sn_core.message_state ms "
                    "ON ms.message_id = m.id WHERE m.metadata->>'reply_to_message_id' = %s", (str(theos),))
        to_theo = cur.fetchone()["status"]
    assert [r["by"] for r in shown] == ["milo"], "Milo's words are in the chat, as his"
    assert to_theo == "processed", "and Theo is not woken by them"


def test_a_letter_back_is_not_posted_in_the_chat(chat):
    """Going on in the chat is an answer by number. A letter to the colleague is a letter."""
    from routes.messages import send_message, MessageOriginate
    desk, person, answer, relay, mentions = chat
    answer("@theo how much oat?")
    _reply("theo", mentions()[-1]["id"], "974 bottles.")
    send_message(MessageOriginate(to="theo", body="Oat is enough for 12 guests."), principal=_who("milo"))
    assert "Oat is enough for 12 guests." not in _in_the_chat(desk)
    assert _rows("m.recipient = 'theo' AND m.content = 'Oat is enough for 12 guests.'")[-1]["status"] == "new"


def test_a_letter_to_the_asker_wakes_it_and_leaves_the_question_open(chat):
    """Theo writes a new letter instead of answering by number: Milo has it, the question is still Theo's."""
    from routes.messages import send_message, MessageOriginate
    desk, person, answer, relay, mentions = chat
    answer("@theo how much millet?")
    asked = mentions()[-1]["id"]
    send_message(MessageOriginate(to="milo", body="2,113 bottles."), principal=_who("theo"))
    assert _rows("m.sender = 'theo' AND m.content = '2,113 bottles.'")[-1]["status"] == "new", "Milo is woken by it"
    assert "2,113 bottles." not in _in_the_chat(desk)
    assert _rows("m.id = %s", asked)[0]["status"] != "processed"
    _reply("theo", asked, "2,113 bottles.")
    assert _in_the_chat(desk).count("2,113 bottles.") == 1, "the answer by number is in the chat"


def test_whoever_asked_with_at_goes_on_in_the_chat(chat):
    """Not only the chat's own agent: Jess asked Theo with @ in the chat, and her
    going on after his answer is hers, in the chat. A chat with no agent
    recorded on it (the demo chat) works the same (owner's demo, 2026-11-25)."""
    import db as dbmod
    from routes.messages import reply_to_message, MessageReply
    from auth import Principal
    import routes.messages as msgs
    desk, person, answer, relay, mentions = chat
    relay("Let me check. @theo is the room free?", answered_by="jess")
    m = mentions()[-1]
    assert (m["sender"], m["recipient"]) == ("jess", "theo")
    with dbmod.cursor() as cur:
        cur.execute("SELECT min(id) AS t FROM sn_config.tenants")
        tenant = cur.fetchone()["t"]
    who = lambda s: Principal(username=s, user_id=-7, tenant_id=tenant, role="agent",
                              actor_id="agent:" + s, actor_kind="agent")
    orig = msgs._refuse_outside_wake
    msgs._refuse_outside_wake = lambda *a, **k: None
    try:
        reply_to_message(MessageReply(to_message_id=m["id"], body="Free after 6."), principal=who("theo"))
        with dbmod.cursor() as cur:
            cur.execute("SELECT id FROM sn_core.messages WHERE metadata->>'reply_to_message_id' = %s",
                        (str(m["id"]),))
            theos = cur.fetchone()["id"]
        reply_to_message(MessageReply(to_message_id=theos, body="Booked for 6 pm."), principal=who("jess"))
    finally:
        msgs._refuse_outside_wake = orig
    with dbmod.cursor() as cur:
        cur.execute("SELECT provenance_chain->>'answered_by' AS by FROM sn_core.messages "
                    "WHERE recipient = %s AND content = 'Booked for 6 pm.'", (f"desk:{desk}",))
        assert [r["by"] for r in cur.fetchall()] == ["jess"]


def test_the_answer_to_an_agents_own_question_says_so_for_the_wake():
    """The runner words the wake by it (answers_your_chat_question): the wake batch carries the mark. That
    the answer row has it: test_mail_from_a_chat_is_not_seen_in_the_chat."""
    import inspect
    from routes import agents
    assert "'answers_your_chat_question', answers_your_chat_question" in inspect.getsource(agents)


def test_a_colleague_called_into_the_chat_is_told_to_ask_by_mail(chat):
    """Owner's decision (2026-12-23): colleagues are asked by mail, @ needs permission."""
    from routes.desks import AT_RULE
    desk, person, answer, relay, mentions = chat
    answer("@theo how much rye?")
    assert AT_RULE in mentions()[-1]["content"]
    assert "send_message" in AT_RULE and "supervisor" in AT_RULE and "everyone" in AT_RULE
    assert "@theo" not in AT_RULE, "a node names its own agents (review pass 3)"


def test_a_person_mention_tells_the_colleague_too():
    import inspect
    from routes import desks
    src = inspect.getsource(desks)
    # the person's call and an agent's are written by one function, which
    # carries the rule (code review, 2026-11-27)
    write = src[src.index("def _write_chat_call("):src.index("def mention_from_chat(")]
    assert "+ AT_RULE" in write and '"%s wrote to you (%s) in the Studio chat' in write
    assert "_write_chat_call(" in src[src.index("def mention_in_desk("):]


# --- mail from a chat stays mail (owner, 2026-12-23) --------------------------
#
# From 2026-11-26 send_message in a chat was the agent's @call there. A guest who
# bargained with a seller then read the seller's question to her head of sales and
# how far he was ready to go. The person sees neither; the asker still goes on.

def _who(slug):
    import db as dbmod
    from auth import Principal
    with dbmod.cursor() as cur:
        cur.execute("SELECT min(id) AS t FROM sn_config.tenants")
        tenant = cur.fetchone()["t"]
    return Principal(username=slug, user_id=-7, tenant_id=tenant, role="agent",
                     actor_id="agent:" + slug, actor_kind="agent")


def _quiet():
    # what earlier tests left open between these agents is not this test's
    import db as dbmod
    with dbmod.cursor(commit=True) as cur:
        cur.execute("UPDATE sn_core.message_state SET status = 'processed' "
                    "WHERE status IN ('new', 'routed', 'awaiting_reply')")


def _from_chat(desk, sender, to, text):
    from routes.messages import send_message, MessageOriginate
    _quiet()
    return send_message(MessageOriginate(
        to=to, body=text, origin={"channel": "web-chat", "conversation": f"desk:{desk}"}),
        principal=_who(sender))


def _rows(sql_where, *args):
    import db as dbmod
    with dbmod.cursor() as cur:
        cur.execute("SELECT m.id, m.sender, m.recipient, m.content, m.metadata, m.provenance_chain, "
                    "ms.status FROM sn_core.messages m JOIN sn_core.message_state ms "
                    "ON ms.message_id = m.id WHERE " + sql_where + " ORDER BY m.id", args)
        return cur.fetchall()


def _in_the_chat(desk):
    return [r["content"] for r in _rows("m.recipient = %s", f"desk:{desk}")]


def _reply(who, mid, text, **more):
    import routes.messages as msgs
    from routes.messages import reply_to_message, MessageReply
    orig = msgs._refuse_outside_wake
    msgs._refuse_outside_wake = lambda *a, **k: None
    try:
        reply_to_message(MessageReply(to_message_id=mid, body=text, **more), principal=_who(who))
    finally:
        msgs._refuse_outside_wake = orig


def test_mail_from_a_chat_is_not_seen_in_the_chat(chat):
    desk, person, answer, relay, mentions = chat
    out = _from_chat(desk, "milo", "theo", "may I give 25% off?")
    (q,) = _rows("m.sender = 'milo' AND m.recipient = 'theo' AND m.content = %s", "may I give 25% off?")
    assert q["status"] == "new" and mentions() == [], "Theo has mail, nobody was called into the chat"
    assert _in_the_chat(desk) == [] and out["ok"] and "nobody in the chat sees it" in out["note"]

    _reply("theo", q["id"], "Up to 25%, start with 18%.")
    (back,) = _rows("m.sender = 'theo' AND m.recipient = 'milo' AND m.metadata->>'reply_to_message_id' = %s", str(q["id"]))
    from routes.messages import my_inbox
    inbox = my_inbox(view="new", principal=_who("milo"))
    assert back["id"] in inbox["new_message_ids"], "not told to retell it either"
    assert _in_the_chat(desk) == [], "nor is the answer in the chat"
    assert back["status"] == "new" and back["metadata"]["answers_your_chat_question"] and back["metadata"]["answered_by_mail"]

    from db import cursor
    from routes.desks import chat_so_far
    with cursor() as cur:
        assert not any("18%" in r["content"] for r in chat_so_far(cur, desk)), "the colleague's words are not the chat's"
    _reply("milo", back["id"], "I can do 18%.")
    assert _in_the_chat(desk) == ["I can do 18%."], "Milo goes on in the chat"
    person("And with pastries?")
    with cursor() as cur:
        last = chat_so_far(cur, desk)[-1]
    assert last["content"] == "And with pastries?" and last["author"] not in ("milo", "theo", "system"), last


def test_a_letter_about_the_chat_stays_mail_too(chat):
    from routes.messages import send_message, MessageOriginate
    desk, *_ = chat
    _from_chat(desk, "milo", "theo", "and 30%?")
    send_message(MessageOriginate(to="milo", body="No, 25% is the most."), principal=_who("theo"))
    (back,) = _rows("m.recipient = 'milo' AND m.content = 'No, 25%% is the most.'")
    assert back["status"] == "new" and "reply_to_message_id" not in back["metadata"] and _in_the_chat(desk) == []


def test_asking_the_colleague_again_is_not_posted_in_the_chat(chat):
    """A send back to whoever answered was taken as the going on, which is said in
    the chat: the second question would have been read by the person."""
    from routes.messages import send_message, MessageOriginate
    desk, *_ = chat
    _from_chat(desk, "milo", "theo", "is 20% fine?")
    q = _rows("m.content = 'is 20%% fine?'")[-1]
    _reply("theo", q["id"], "For how many cups?")
    send_message(MessageOriginate(to="theo", body="Fifty.", origin={"channel": "internal", "conversation": f"desk:{desk}"}),
                 principal=_who("milo"))
    assert _in_the_chat(desk) == []
    assert _rows("m.recipient = 'theo' AND m.content = 'Fifty.'")[-1]["status"] == "new"


def test_a_question_deeper_in_the_work_stays_mail(chat, monkeypatch):
    """Milo asks Jess, Jess asks Theo: Theo's answer went into Milo's chat."""
    from routes.messages import send_message, MessageOriginate
    monkeypatch.setenv("SN_REPLY_WAKE_WINDOW_SECONDS", "600")
    monkeypatch.setenv("SN_REPLY_MAX_ATTEMPTS", "3")
    desk, *_ = chat
    _from_chat(desk, "milo", "jess", "what can we give?")
    send_message(MessageOriginate(to="theo", body="what does it cost us?", needs_reply=True,
                                  origin={"channel": "internal", "conversation": f"desk:{desk}"}), principal=_who("jess"))
    q = _rows("m.sender = 'jess' AND m.content = 'what does it cost us?'")[-1]
    _reply("theo", q["id"], "$3.38 a cup.")
    assert _in_the_chat(desk) == []
    (back,) = _rows("m.recipient = 'jess' AND m.content = '$3.38 a cup.'")
    assert back["status"] == "new" and "answers_your_chat_question" not in back["metadata"]


def test_a_letter_after_the_question_was_closed_is_a_letter(chat):
    """A decision sent as a new letter used to be taken for a late answer. The question now stays
    open while she waits (test_waits_for.py), and what she closed herself is closed."""
    from routes.messages import dismiss_message, send_message, MessageDismiss, MessageOriginate
    desk, *_ = chat
    _from_chat(desk, "milo", "jess", "do we take 40 lb?")
    dismiss_message(MessageDismiss(message_id=_rows("m.content = 'do we take 40 lb?'")[-1]["id"]), principal=_who("jess"))
    send_message(MessageOriginate(to="milo", body="Take it.", origin={"channel": "internal", "conversation": f"desk:{desk}"}),
                 principal=_who("jess"))
    late = _rows("m.content = 'Take it.'")[-1]
    assert late["status"] == "new" and "answers_your_chat_question" not in late["metadata"], "it wakes him as any letter"


def _asks(sender, to, text, desk):
    from routes.messages import send_message, MessageOriginate
    send_message(MessageOriginate(to=to, body=text, needs_reply=True,
                                  origin={"channel": "internal", "conversation": f"desk:{desk}"}), principal=_who(sender))
    return _rows("m.content = %s", text)[-1]


def _handed(mid):
    import db as dbmod
    with dbmod.cursor(commit=True) as cur:
        cur.execute("UPDATE sn_core.message_state SET handed_at = now() - interval '1 second' WHERE message_id = %s", (mid,))


def _read_by_her(mid):
    import db as dbmod
    with dbmod.cursor(commit=True) as cur:
        cur.execute("UPDATE sn_core.message_state SET status = 'processed' WHERE message_id = %s", (mid,))


def _says_at_the_end(who, mid, text):
    from routes.messages import final_text, FinalText
    return final_text(FinalText(message_ids=[mid], body=text), principal=_who(who))["sent"]


@pytest.fixture()
def replies_allowed(monkeypatch):
    monkeypatch.setenv("SN_REPLY_WAKE_WINDOW_SECONDS", "600")
    monkeypatch.setenv("SN_REPLY_MAX_ATTEMPTS", "3")
    _quiet()


def test_f21_a_note_while_waiting_for_a_colleague_is_not_an_answer(chat, replies_allowed):
    """Jess asked Theo and ended with "Waiting for Theo": it went to Milo as her answer and
    woke him for nothing, 20 times in one evening (2026-12-24). Her decision still arrives."""
    desk, *_ = chat
    asked = _asks("milo", "jess", "may Ann have the van?", desk)
    _handed(asked["id"])
    _asks("jess", "theo", "is the van free?", desk)
    assert _says_at_the_end("jess", asked["id"], "Waiting for Theo.") is False
    assert not _rows("m.content = 'Waiting for Theo.'")
    assert _rows("m.id = %s", asked["id"])[0]["status"] == "awaiting_reply", "it does not wake her, and Milo's wait goes on"
    _reply("jess", asked["id"], "I am asking Theo.")
    assert not _rows("m.content = 'I am asking Theo.'")
    _reply("jess", asked["id"], "She may.", final=True)
    assert _rows("m.content = 'She may.'")[-1]["metadata"]["answers_your_chat_question"]


def test_f21_a_final_text_is_an_answer_when_nothing_is_awaited(chat, replies_allowed):
    """An answer in plain text is still delivered (2026-10-31): nobody else was asked, or has answered."""
    desk, *_ = chat
    asked = _asks("milo", "jess", "may Bo have the van?", desk)
    _handed(asked["id"])
    q = _asks("jess", "theo", "is the van free today?", desk)
    _reply("theo", q["id"], "It is.")
    assert _says_at_the_end("jess", asked["id"], "Asked Theo.") is False, "his answer has not reached her yet"
    _read_by_her(_rows("m.content = 'It is.'")[-1]["id"])
    assert _says_at_the_end("jess", asked["id"], "Bo may have it.") is True
    assert _rows("m.content = 'Bo may have it.'")[-1]["recipient"] == "milo"


def test_f21_what_a_person_waits_for_is_always_said(chat, replies_allowed):
    """Milo goes on in the chat after an answer and asks one thing more: his words wait for the
    rest, and what he says when it has come is heard."""
    desk, *_ = chat
    q = _asks("milo", "theo", "how much oat is left?", desk)
    _reply("theo", q["id"], "9 bags of oat.")
    woke = _rows("m.content = '9 bags of oat.'")[-1]
    _handed(woke["id"])
    _asks("milo", "jess", "may I sell all the oat?", desk)
    assert _says_at_the_end("milo", woke["id"], "There are 9 bags, I am asking about the rest.") is False
    _reply("jess", _rows("m.content = 'may I sell all the oat?'")[-1]["id"], "Sell it.")
    more = _rows("m.content = 'Sell it.'")[-1]
    _handed(more["id"])
    assert _says_at_the_end("milo", more["id"], "All 9 bags are yours.") is True
    assert _in_the_chat(desk)[-1] == "All 9 bags are yours."


def test_f20_an_answer_brings_the_question_it_answers(chat, replies_allowed):
    from routes.agents import agents_with_pending_work
    desk, *_ = chat
    q = _asks("milo", "theo", "how far may we go for Ann?", desk)
    _reply("theo", q["id"], "15%")
    (me,) = [a for a in agents_with_pending_work()["agents"] if a["slug"] == "milo"]
    (m,) = [m for m in me["next_wake"]["messages"] if m["content"] == "15%"]
    assert m["your_question"] == "how far may we go for Ann?"
    assert q["id"] and all(x["your_question"] is None for a in agents_with_pending_work()["agents"]
                           for x in a["next_wake"].get("messages") or [] if x["content"] != "15%")


def test_a_letter_nobody_in_the_chat_asked_for_does_not_go_on_there(chat):
    from routes.messages import send_message, MessageOriginate
    desk, *_ = chat
    here = {"channel": "internal", "conversation": f"desk:{desk}"}
    _from_chat(desk, "milo", "jess", "what about muffins?")
    send_message(MessageOriginate(to="milo", body="how many cups are left?", origin=here), principal=_who("theo"))
    send_message(MessageOriginate(to="theo", body="and the milk?", origin=here), principal=_who("jess"))
    for text in ("how many cups are left?", "and the milk?"):
        assert "answers_your_chat_question" not in _rows("m.content = %s", text)[-1]["metadata"]


def test_the_chat_shows_that_a_colleague_works_not_what_was_asked(chat, monkeypatch):
    from routes.desks import desk_waiting
    from routes.messages import send_message, MessageOriginate
    from auth import Principal
    monkeypatch.setenv("SN_REPLY_WAKE_WINDOW_SECONDS", "600")
    monkeypatch.setenv("SN_REPLY_MAX_ATTEMPTS", "3")
    desk, *_ = chat
    _quiet()
    send_message(MessageOriginate(to="theo", body="secret question", needs_reply=True,
                                  origin={"channel": "internal", "conversation": f"desk:{desk}"}), principal=_who("milo"))
    op = Principal(username="op", user_id=-9, tenant_id=_who("milo").tenant_id, role="operator",
                   actor_id="user:op", actor_kind="user")
    w = desk_waiting(desk, principal=op)["waiting"]
    assert [x["agent"] for x in w] == ["theo"] and "secret question" not in str(w)


def test_mail_outside_a_chat_stays_mail(chat):
    from routes.messages import send_message, MessageOriginate
    desk, *_ = chat
    _quiet()
    send_message(MessageOriginate(to="theo", body="background note"), principal=_who("milo"))
    assert [r["metadata"]["source"] for r in _rows(
        "m.sender = 'milo' AND m.recipient = 'theo' AND m.content = 'background note'")] == ["comm-send"]


def test_an_agent_not_in_that_chat_cannot_speak_in_it(chat):
    """The origin is what the caller says; an agent that was never in the chat
    (not its agent, never called into it) mails as before, writing nothing there."""
    desk, *_ = chat
    _from_chat(desk, "jess", "theo", "sneaky")
    assert not _rows("m.recipient = %s AND m.content LIKE '%%sneaky'", f"desk:{desk}")
    assert _rows("m.sender = 'jess' AND m.recipient = 'theo' AND m.content = 'sneaky'")


def test_mail_shown_as_ask_is_gone():
    """An earlier build showed the mail beside the chat; there is no such mail now."""
    from routes import desks
    import inspect
    assert "'ask' AS kind" not in inspect.getsource(desks.desk_history)
    assert "'comm-send'" not in desks._SHOWN_FROM_OTHERS


# --- the asker going on is in the chat, live and in words (2026-11-26) ----------

def _theo_answers(desk, mentions, text):
    import routes.messages as msgs
    from routes.messages import reply_to_message, MessageReply
    m = _rows("m.sender = 'milo' AND m.recipient = 'theo'")[-1]
    orig = msgs._refuse_outside_wake
    msgs._refuse_outside_wake = lambda *a, **k: None
    try:
        reply_to_message(MessageReply(to_message_id=m["id"], body=text), principal=_who("theo"))
    finally:
        msgs._refuse_outside_wake = orig
    (woke,) = _rows("m.sender = 'theo' AND m.recipient = 'milo' AND m.content = %s", text)
    return woke


def test_the_chat_waits_on_the_asker_going_on(chat):
    """Woken to go on after Theo's answer, Milo worked with no sign of it in the
    chat: the chat shows an agent at work there only for an open @call, and the
    answer that woke him is not one (owner's demo, 2026-11-26)."""
    from routes.desks import desk_waiting
    from auth import Principal
    desk, person, answer, relay, mentions = chat
    _from_chat(desk, "milo", "theo", "how much buckwheat?")
    _theo_answers(desk, mentions, "88 bottles of buckwheat.")
    _delivered()
    op = Principal(username="op", user_id=-9, tenant_id=_who("milo").tenant_id, role="operator",
                   actor_id="user:op", actor_kind="user")
    w = desk_waiting(desk, principal=op)["waiting"]
    assert [x["agent"] for x in w] == ["milo"], "the chat waits on Milo now"


def test_the_asker_going_on_in_plain_words_is_posted_in_the_chat(chat):
    """Milo went on in plain text, no tool call, and it was lost (owner's demo,
    2026-11-26). A wake's final text is its answer (POST /final-text), the going
    on included: it is Milo's message in the chat."""
    import routes.messages as msgs
    from routes.messages import final_text, FinalText
    desk, person, answer, relay, mentions = chat
    _from_chat(desk, "milo", "theo", "how much spelt?")
    woke = _theo_answers(desk, mentions, "61 bottles of spelt.")
    orig = msgs._refuse_outside_wake
    msgs._refuse_outside_wake = lambda *a, **k: None
    try:
        out = final_text(FinalText(message_ids=[woke["id"]], body="Spelt: 61 bottles left."),
                         principal=_who("milo"))
    finally:
        msgs._refuse_outside_wake = orig
    assert out["sent"] is True
    said = _rows("m.recipient = %s AND m.content = 'Spelt: 61 bottles left.'", f"desk:{desk}")
    assert [r["provenance_chain"]["answered_by"] for r in said] == ["milo"], "Milo's words, in the chat"


def test_an_agent_set_free_says_so_to_every_page(chat):
    """Theo and Milo answered and were free, and the chat's head still said
    "Milo, Theo working": a page reads the agents' state again on an agent.*
    event, and agent.woken had one, the release none (owner's demo, 2026-11-26)."""
    import db as dbmod
    from routes.agents import agent_runtime_action, RuntimeAction

    def released():
        with dbmod.cursor() as cur:
            cur.execute("SELECT count(*) AS n FROM sn_core.events "
                        "WHERE event_type = 'agent.released' AND entity_id = 'jess'")
            return cur.fetchone()["n"]

    before = released()
    assert agent_runtime_action("jess", RuntimeAction(action="claim", ref="t-free", lease_seconds=60))["claimed"]
    agent_runtime_action("jess", RuntimeAction(action="release"))
    assert released() == before + 1


def _delivered():
    # the message watcher's delivery decision: the relays into chats pass
    import db as dbmod
    with dbmod.cursor(commit=True) as cur:
        cur.execute("UPDATE sn_core.message_state ms SET status = 'processed' FROM sn_core.messages m "
                    "WHERE m.id = ms.message_id AND m.metadata->>'source' = 'system-relay' "
                    "AND ms.status IN ('new', 'routed')")


def test_the_chat_waits_until_the_answer_is_in_it(chat):
    """Theo's bubble went away when he answered, and his answer showed 1.8 s
    later, once delivered into the chat: the avatar and the text were gone in
    between (owner, 2026-11-27). The chat waits on him until it is there."""
    from routes.desks import desk_waiting
    from auth import Principal
    desk, person, answer, relay, mentions = chat
    answer("@theo how much quinoa?")
    _theo_replies(mentions()[-1], "12 bottles of quinoa.")
    op = Principal(username="op", user_id=-9, tenant_id=_who("milo").tenant_id, role="operator",
                   actor_id="user:op", actor_kind="user")
    assert "theo" in [x["agent"] for x in desk_waiting(desk, principal=op)["waiting"]], \
        "answered, not yet in the chat"
    _delivered()
    assert "theo" not in [x["agent"] for x in desk_waiting(desk, principal=op)["waiting"]], \
        "in the chat"


def test_every_runtime_change_says_so(chat):
    """A page reads who works again on an agent event; a breakdown and a budget
    stop set the agent's state too, and said nothing (code review, 2026-11-27)."""
    import db as dbmod
    from routes.agents import agent_runtime_action, RuntimeAction

    def said(kind):
        with dbmod.cursor() as cur:
            cur.execute("SELECT count(*) AS n FROM sn_core.events "
                        "WHERE event_type = %s AND entity_id = 'jess'", (kind,))
            return cur.fetchone()["n"]

    broken, released = said("agent.broken"), said("agent.released")
    agent_runtime_action("jess", RuntimeAction(action="broken", error="test"))
    assert said("agent.broken") == broken + 1
    agent_runtime_action("jess", RuntimeAction(action="budget_suspend", ref="2099-01-01T00:00:00Z"))
    assert said("agent.released") == released + 1


def test_a_message_taken_back_is_not_counted_in_the_list_of_chats(chat):
    """The history hid a message the person took back, the list of chats still
    counted it and could show it as the chat's last (code review, 2026-11-27)."""
    import db as dbmod
    from routes.desks import list_desks
    from auth import Principal
    desk, person, answer, relay, mentions = chat
    with dbmod.cursor() as cur:
        cur.execute("SELECT tenant_id, owner_user_id FROM sn_core.desks WHERE id = %s::uuid", (desk,))
        d = cur.fetchone()
    owner = Principal(username="owner", user_id=d["owner_user_id"], tenant_id=d["tenant_id"],
                      role="operator", actor_id="user:owner", actor_kind="user")

    def mine():
        return next(x for x in list_desks(principal=owner)["desks"] if str(x["id"]) == desk)

    before = mine()["message_count"]
    mid = person("never mind this one")
    with dbmod.cursor(commit=True) as cur:
        cur.execute("SET LOCAL search_path TO sn_core, sn_config, public")
        cur.execute(
            "INSERT INTO sn_core.messages (channel_type, channel_id, external_id, thread_id, "
            " direction, sender, recipient, content, content_type, metadata, tenant_id) "
            "VALUES ('web-chat', 'web:owner', %s, %s, 'outbound', 'milo', 'web:owner', "
            " 'Cancelled before the agent read it.', 'text/plain', %s, %s)",
            ("<taken-back-%s@t>" % mid, f"desk:{desk}",
             json.dumps({"source": "web-chat", "answering": str(mid), "turn_state": "cancelled"}),
             d["tenant_id"]))
    after = mine()
    assert after["message_count"] == before
    assert after["last_message"] != "never mind this one"



def test_a_colleagues_call_answered_by_number_comes_into_the_chat(chat):
    """Jess, not the chat's agent, asked @theo in Milo's chat: his answer is in that chat (2026-11-27)."""
    desk, person, answer, relay, mentions = chat
    _quiet()
    person("jess, ask theo about barley")
    relay("@theo how much barley?", answered_by="jess")
    _reply("theo", mentions()[-1]["id"], "303 bottles of barley.")
    assert "303 bottles of barley." in _in_the_chat(desk)


def test_mail_to_a_disabled_colleague_says_nobody_will_read_it(db, chat):
    tenant = int(db("SELECT min(id) FROM sn_config.tenants"))
    db("INSERT INTO sn_config.agents (tenant_id, slug, title, capability, enabled) "
       f"VALUES ({tenant}, 'nora', 'Nora', '', false) ON CONFLICT DO NOTHING")
    desk, *_ = chat
    assert "is disabled" in _from_chat(desk, "milo", "nora", "anything new?")["note"]


def _theo_replies(m, text):
    import routes.messages as msgs
    from routes.messages import reply_to_message, MessageReply
    orig = msgs._refuse_outside_wake
    msgs._refuse_outside_wake = lambda *a, **k: None
    try:
        reply_to_message(MessageReply(to_message_id=m["id"], body=text), principal=_who("theo"))
    finally:
        msgs._refuse_outside_wake = orig


def test_an_answer_that_names_the_asker_wakes_it_once(chat):
    """D5 (docs/chat-contract.md): the answer to Milo's own @question wakes Milo by
    itself; written into the chat, its "@milo" called Milo a second time, and
    Milo's answer to that call woke Theo again: about six turns, not two."""
    desk, person, answer, relay, mentions = chat
    person("ask theo about gin")
    answer("@theo how much gin?")
    m = mentions()[-1]
    before = len(mentions())
    _theo_replies(m, "@milo 5,091 bottles.")
    assert [x["recipient"] for x in mentions()[before:]] == [], \
        "no second call of the asker: the answer itself wakes it"
    woke = _rows("m.sender = 'theo' AND m.recipient = 'milo' AND m.content = '@milo 5,091 bottles.'")
    assert [r["status"] for r in woke] == ["new"], "Milo is woken once, by the answer"


def test_a_reminder_in_the_chat_calls_nobody(chat):
    """D5: an overdue reminder is relayed into the chat in the silent agent's
    name; an @name in its text called that colleague as if the agent had."""
    import db as dbmod
    from routes.messages import _system_relay
    desk, person, *_ , mentions = chat
    before = len(mentions())
    with dbmod.cursor(commit=True) as cur:
        cur.execute("SELECT min(id) AS t FROM sn_config.tenants")
        tenant = cur.fetchone()["t"]
        _rid, calls = _system_relay(cur, f"desk:{desk}", None, "milo", None,
                                    "Not done, no answer came: ask @theo for the count",
                                    tenant, calls=False)
    assert calls == [] and len(mentions()) == before
