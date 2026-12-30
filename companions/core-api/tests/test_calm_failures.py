"""What a chat shows when an answer did not come.

The owner, 2026-12-24, of "This turn ended with an error before an answer was ready":
he does not want to see such a line at all. Everybody reads one calm sentence; what a
manager can solve is said to a manager; why is said to a manager in debug mode.
"""
from __future__ import annotations

import pytest

from test_parallel_wakes import NORA, as_, clean  # noqa: F401
from test_trust_and_strangers import _q, person, quiet, sql  # noqa: F401
from test_who_is_waiting import Chat, chat, nora, reminders  # noqa: F401

PLAIN = "Could not answer. Your message is saved."
SECRET = "RuntimeError: provider silent at /opt/secret"
CODES = ["failed", "too_long", "agent_stopped", "spending_limit", "time_limit", "a code nobody knows", None]


def _fails(chat, code="failed", state="errored", text="This turn ended with an error", **more):
    from routes.messages import _WebchatRecord, record_webchat
    failure = {"code": code, "reason": SECRET} if code else None
    return record_webchat(_WebchatRecord(session_id=chat.id, agent=chat.agent, answering=chat.asked,
                                         turn_state=state, failure=failure,
                                         turns=[{"role": "assistant", "text": text}], **more))


def _last(chat, **reader):
    import db
    from routes.desks import desk_rows
    with db.cursor() as cur:
        cur.execute("SELECT tenant_id FROM sn_core.desks WHERE id::text = %s", (chat.id,))
        return desk_rows(cur, chat.id, cur.fetchone()["tenant_id"], **reader)[-1]


@pytest.mark.parametrize("code", CODES)
def test_a_guest_never_reads_why(chat, code):
    chat.writes("two coffees")
    _fails(chat, code)
    for debug in (False, True):
        row = _last(chat, debug=debug)
        assert "debug" not in row and "secret" not in str(row) and "error" not in row["content"].lower()
        assert row["content"] == row["failure"]["text"]
        if code != "too_long":      # a guest can start a new chat, the rest is not theirs to solve
            assert row["failure"] == {"code": "failed", "text": PLAIN, "action": "retry"}


@pytest.mark.parametrize("code, action", [("agent_stopped", "agent"), ("spending_limit", "limits"),
                                          ("time_limit", "limits"), ("too_long", "new-chat"), ("failed", "retry")])
def test_a_manager_reads_what_to_do_and_why_only_in_debug_mode(chat, code, action):
    chat.writes("two coffees")
    _fails(chat, code)
    row = _last(chat, manager=True)
    assert row["failure"]["action"] == action and "debug" not in row and "secret" not in str(row)
    assert _last(chat, manager=True, debug=True)["debug"] == SECRET


def test_an_answer_that_came_late_says_why_only_in_debug_mode(chat):
    from routes.messages import _WebchatRecord, record_webchat
    chat.writes("two coffees")
    record_webchat(_WebchatRecord(session_id=chat.id, agent=chat.agent, answering=chat.asked, turn_state="completed",
                                  trouble="waited 14 s for a free process: 6/6",
                                  turns=[{"role": "assistant", "text": "Ten percent."}]))
    row = _last(chat, manager=True)
    assert row["content"] == "Ten percent." and "failure" not in row and "debug" not in row
    assert "6/6" in _last(chat, manager=True, debug=True)["debug"]
    assert "debug" not in _last(chat, debug=True)


def test_a_turn_that_worked_and_said_nothing_is_a_failure_not_a_silence(chat):
    chat.writes("two coffees")
    _fails(chat, state="completed", text="")
    row = _last(chat)
    assert row["content"] == PLAIN and "silent" not in row


def test_a_turn_that_failed_after_its_answer_went_out_shows_nothing(chat, as_, nora):
    """It asked a colleague and told the person so, then died: the answer is on its way."""
    chat.writes("Forty percent?")
    assert chat.ask(NORA, "May I give 40%?").status_code < 300
    assert _fails(chat)["report"] is True
    assert PLAIN not in chat.shown()


def test_the_switch_is_one_for_the_node_and_off_by_default(sql):
    from routes.node_settings import DebugInput, about, set_debug
    assert about()["debug"] is False
    try:
        set_debug(DebugInput(on=True))
        assert about()["debug"] is True
    finally:
        set_debug(DebugInput(on=False))


def test_the_history_asks_the_role_and_the_switch(chat, monkeypatch):
    from types import SimpleNamespace as NS
    from routes import desks
    from routes.node_settings import DebugInput, set_debug
    chat.writes("two coffees")
    _fails(chat, "agent_stopped")
    reader = NS(tenant_id=chat.owner.get("tenant_id") or 1, role="user", actor_id=None)
    set_debug(DebugInput(on=True))
    try:
        assert desks.desk_history(chat.id, reader)["messages"][-1]["failure"]["text"] == PLAIN
        monkeypatch.setattr(desks, "check_permission", lambda p, name: NS(allowed=name == "limits.write"))
        got = desks.desk_history(chat.id, reader)["messages"][-1]
        assert got["failure"]["code"] == "agent_stopped" and got["debug"] == SECRET
    finally:
        set_debug(DebugInput(on=False))
