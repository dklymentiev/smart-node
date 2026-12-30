"""Who gets the last text of a wake: the matrix.

The node cannot tell an answer from a report by its words, so the rule is about whom the wake
was for: the last text goes only to somebody whose message the wake was given, and nobody else
who waits is forgotten. Every row runs the real Runner against the real routes; only the model
is ours. The whole matrix (576 rows) was run by hand on 2026-12-25; here are the rows that differ.
"""

from __future__ import annotations

import asyncio
import contextvars
import dataclasses
import json
import uuid

import httpx
import pytest
from fastapi import FastAPI

from disposable_pg import ROOT
from test_only_the_recipient_answers import letter
from test_parallel_wakes import MIA, NORA, _several, _wakes, as_, clean  # noqa: F401
from test_trust_and_strangers import _q, person, quiet, sql, status  # noqa: F401
from test_who_is_waiting import Chat, _due, chat, nora, reminders  # noqa: F401

THIRD, NODE = "permuser", "http://node.test"


@pytest.fixture
def runner(monkeypatch):
    for name in ("SN_CORE_API_URL", "AI_GATEWAY_URL", "BRIN_SELF_URL"):
        monkeypatch.setenv(name, NODE)
    monkeypatch.setenv("SN_SERVICE_AUTH_SECRET", "test-proof")
    monkeypatch.syspath_prepend(str(ROOT / "companions/brin"))
    import runner as r
    for name in ("CORE", "BRIN", "GATEWAY"):
        monkeypatch.setattr(r, name, NODE)

    async def nothing(*a, **k):
        return None
    for name in ("refresh_turn_ceiling", "_check_budget_warnings", "_emit"):
        monkeypatch.setattr(r, name, nothing)
    monkeypatch.setattr(r, "runner_call_timeout", lambda: 30)
    monkeypatch.setattr(r, "turn_ceiling", lambda: 30)
    return r


@pytest.fixture
def wake(runner, sql, as_, monkeypatch):
    """Run the agent's wake that was given `mid`, or the one for `conversation`."""
    import auth
    from routes import agents, desks, messages
    head, app = contextvars.ContextVar("head"), FastAPI()
    for mod in (agents, desks, messages):
        app.include_router(mod.router)
    names = {p.username: p for p in sql.people.values()}

    def who():
        h = head.get()
        return dataclasses.replace(names.get(h.get(b"remote-user", b"").decode(), sql.people["owner"]),
                                   turn_wake=h.get(b"x-sn-turn-wake", b"").decode() or None)
    app.dependency_overrides[auth.get_principal] = who

    async def door(scope, receive, send):
        head.set(dict(scope.get("headers") or []))
        await app(scope, receive, send)

    def run(final, mid=None, conversation=None, tool=None):
        client = httpx.AsyncClient(transport=httpx.ASGITransport(app=door), timeout=30)
        monkeypatch.setattr(runner, "_http", lambda: client)
        ran = []

        async def model(body: dict):
            ran.append(1)
            if tool:
                r = await client.post(f"{NODE}/api/messages/{tool[0]}", json=tool[1], headers={
                    "Remote-User": MIA, "X-SN-Turn-Trust": body["context"]["trust"],
                    "X-SN-Turn-Wake": body["context"]["user_id"]})
                assert r.status_code == 200, r.text
            return {"final_answer": final, "content": final}
        app.router.routes[:] = [r for r in app.router.routes if getattr(r, "path", "") != "/api/message"]
        app.post("/api/message")(model)
        nw = next(w for w in _wakes(as_) if (mid in w["ids"] if mid else w.get("conversation") == conversation))
        batch = runner._chat_batch({"next_wake": nw})
        ids = [m["id"] for m in batch] if batch else (nw["ids"] if nw.get("split") else None)
        asyncio.run(runner._launch(MIA, "runner-" + uuid.uuid4().hex[:8], None, "work", None, nw["ids"], ids,
                                   nw.get("desk") if batch else None, trust=nw.get("trust") or "minimal",
                                   talk=nw.get("conversation")))
        assert ran, "the wake did not run"
    return run


def _told(c):
    """The person asked, has no answer, and waits since an earlier turn."""
    mid = c.writes("Is it fresh?")
    c.sql(f"SELECT sn_core.hold_wait(ARRAY[{mid}::bigint])")
    assert status(c.sql, mid) == "awaiting_reply"
    return mid


def _given(why, chat, sql, as_, nora):
    """(the person's message, the letter the wake is given or None for the chat's own wake)."""
    here = {"origin": {"channel": "internal", "conversation": chat.key}}
    if why == "the answer to a question asked for them":
        asked = chat.writes("20% off?")
        assert chat.ask(NORA, "20%?").status_code == 200
        q = int(sql(f"SELECT max(id) FROM sn_core.messages WHERE recipient = {_q(NORA)}"))
        chat.ends("Waiting.")
        assert as_(nora).post("/api/messages/reply", headers=chat.headers(),
                              json={"to_message_id": q, "body": "Ten."}).status_code == 200
        return asked, None
    asked = _told(chat)
    if why == "a reminder about them":
        _wakes(as_)
        _due(sql, asked)
        return asked, None
    if why == "a colleague's got it":
        mine = letter(sql, MIA, NORA, "Restock first.", **here, reply_to_message_id=1)
        sql(f"UPDATE sn_core.message_state SET status = 'processed' WHERE message_id = {mine}")
        return asked, letter(sql, NORA, MIA, "Understood.", **here, reply_to_message_id=mine)
    if why == "a task":
        return asked, letter(sql, "system", MIA, "The node woke you for task #2.", kind="task", source="planner")
    return asked, letter(sql, NORA, MIA, "Stock is counted.")


FOR_THEM = ["the answer to a question asked for them", "a reminder about them"]
NOT_FOR_THEM = ["a colleague's got it", "a task", "news"]


@pytest.mark.parametrize("why", FOR_THEM + NOT_FOR_THEM)
def test_the_last_text_reaches_the_person_only_when_the_wake_was_for_them(why, chat, sql, as_, nora, wake):
    asked, mid = _given(why, chat, sql, as_, nora)
    text = "last " + uuid.uuid4().hex
    wake(text, mid, chat.key)
    assert (text in chat.shown()) is (why in FOR_THEM)
    assert status(sql, asked) == ("processed" if why in FOR_THEM else "awaiting_reply")


@pytest.mark.parametrize("last", ["NO_REPLY", ""])
@pytest.mark.parametrize("why", NOT_FOR_THEM)
def test_f128_silence_about_other_work_does_not_forget_the_person(why, last, chat, sql, as_, nora, wake):
    asked, mid = _given(why, chat, sql, as_, nora)
    wake(last, mid, chat.key)
    assert status(sql, asked) == "awaiting_reply"


@pytest.mark.parametrize("last", ["report", "NO_REPLY"])
@pytest.mark.parametrize("why", ["a task", "news"])
def test_f129_a_colleague_who_waits_since_an_earlier_turn_gets_no_report_and_is_not_forgotten(
        why, last, chat, sql, as_, nora, wake):
    waits = letter(sql, THIRD, MIA, "How many muffins?", needs_reply=True)
    sql("UPDATE sn_core.message_state SET status = 'awaiting_reply', handed_at = now(), handed_count = 1, "
        f"wake_next_at = now() + interval '1 hour' WHERE message_id = {waits}")
    _, mid = _given(why, chat, sql, as_, nora)
    wake(last, mid)
    assert status(sql, waits) == "awaiting_reply"
    assert sql(f"SELECT count(*) FROM sn_core.messages WHERE recipient = {_q(THIRD)}") == "0"


def test_a_letter_the_wake_was_given_is_answered_though_another_colleague_waits(chat, sql, wake):
    """Two who waited for the agent used to mean that neither got the text."""
    waits = letter(sql, THIRD, MIA, "How many muffins?", needs_reply=True)
    sql("UPDATE sn_core.message_state SET status = 'awaiting_reply', handed_at = now(), handed_count = 1, "
        f"wake_next_at = now() + interval '1 hour' WHERE message_id = {waits}")
    mid, text = letter(sql, NORA, MIA, "How many cups?", needs_reply=True), "Forty " + uuid.uuid4().hex
    wake(text, mid)
    assert json.loads(sql("SELECT json_agg(recipient) FROM sn_core.messages "
                          f"WHERE content LIKE {_q(text + '%')}")) == [NORA]
    assert (status(sql, mid), status(sql, waits)) == ("processed", "awaiting_reply")


def test_a_new_question_with_a_line_for_the_person_leaves_the_colleagues_seen_letter_open(chat, sql):
    chat.writes("Three lattes?")
    theirs = letter(sql, NORA, MIA, "Which order is it?", needs_reply=True,
                    origin={"channel": "internal", "conversation": chat.key})
    sql(f"UPDATE sn_core.message_state SET status = 'awaiting_reply' WHERE message_id = {theirs}")
    assert chat.ask(NORA, "Is 20% fine?").status_code == 200
    assert status(sql, theirs) == "awaiting_reply"
