"""Whether an agent is at work is one record per agent and conversation.

It was two: the whole agent (a general wake, a task, a chat turn, Telegram and mail) and one
conversation of it, each with its own claim and release, and three services checked
again whether a conversation was taken. Whoever starts an agent now takes the same row.
"""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor

import pytest

from test_parallel_wakes import MIA, _letters, _runtime, _several, _start, _state, _wakes, as_, clean  # noqa: F401
from test_trust_and_strangers import _q, arrives, desk, pending, person, quiet, sql, status  # noqa: F401

A, B = "desk:a", "desk:b"


def _claim(as_, conversation, ref, **more):
    return _runtime(as_, "claim", ref=ref, conversation=conversation, **more)["claimed"]


def _in_database(sql, conversation, ref, seconds=300):
    """As the service of the fast channels takes it, which has no URL for core-api."""
    return sql(f"SELECT sn_core.claim_agent({_q(MIA)}, {_q(conversation)}, {_q(ref)}, {seconds})") in ("t", "true", "True", True)


@pytest.mark.parametrize("n", [1, 5])
def test_one_conversation_is_worked_once_whoever_starts(sql, as_, n):
    _several(sql, n)
    assert _claim(as_, A, "desk-a", person=True)             # a chat turn
    assert not _claim(as_, A, "runner-1")                    # the Runner
    assert not _in_database(sql, A, "dispatch:1")            # a fast channel
    _runtime(as_, "release", ref="desk-a")
    assert _in_database(sql, A, "dispatch:1")
    assert not _claim(as_, A, "runner-1") and not _claim(as_, A, "desk-a", person=True)


def test_all_at_the_same_moment_still_one(sql, as_):
    _several(sql)
    with ThreadPoolExecutor(8) as pool:
        got = list(pool.map(lambda i: _claim(as_, A, f"runner-{i}", person=i % 2 == 0), range(8)))
    assert sum(got) == 1


def test_a_claim_is_renewed_under_its_own_name(sql, as_):
    """It was given back and taken again: somebody else could take it in between."""
    assert _claim(as_, A, "desk-a", person=True, lease_seconds=5)
    assert _claim(as_, A, "desk-a", person=True, lease_seconds=900)
    assert sql(f"SELECT lease_until > now() + interval '10 minutes' FROM sn_core.agent_wakes WHERE ref = 'desk-a'") in ("t", "true", "True", True)
    assert _state(as_)[1] == 1


def test_a_release_gives_back_its_own_claim_and_no_other(sql, as_):
    """One release freed the agent whoever held it: a second turn went on while it read free."""
    _several(sql)
    assert _claim(as_, A, "desk-a", person=True) and _claim(as_, B, "runner-b")
    _runtime(as_, "release", ref="runner-somebody-else")
    assert _state(as_)[1] == 2
    _runtime(as_, "release", ref="desk-a")
    row, running = _state(as_)
    assert (running, row["status"], row["current_ref"]) == (1, "busy", "runner-b")
    _runtime(as_, "release", ref="runner-b")
    assert _state(as_)[0]["status"] == "free"


@pytest.mark.parametrize("n", [1, 5])
def test_work_on_the_whole_agent_runs_alone(sql, as_, n):
    _several(sql, n)
    assert _claim(as_, A, "runner-a")
    assert not _claim(as_, None, "runner-all")
    _runtime(as_, "release", ref="runner-a")
    assert _claim(as_, None, "runner-all")
    assert not _claim(as_, A, "runner-a") and not _in_database(sql, A, "dispatch:1")


def test_a_person_s_chat_turn_is_on_record_whatever_else_runs(sql, as_):
    """It runs anyway, a person waits. Refused, it was on no record, and a second run began beside it."""
    assert _claim(as_, None, "runner-all")
    assert _claim(as_, A, "desk-a", person=True) and _claim(as_, B, "desk-b", person=True)
    assert _state(as_)[1] == 3
    _runtime(as_, "release", ref="runner-all")
    assert not _claim(as_, None, "runner-all-2"), "two chats are still being answered"


def test_the_limit_counts_every_conversation(sql, as_):
    _several(sql, 2)
    assert _claim(as_, A, "desk-a", person=True) and _claim(as_, B, "runner-b")
    assert not _claim(as_, "desk:c", "runner-c")


@pytest.mark.parametrize("n", [1, 5])
def test_a_dead_service_costs_one_lease_and_no_more(sql, as_, n):
    _several(sql, n)
    assert _claim(as_, None, "runner-dead")
    sql("UPDATE sn_core.agent_wakes SET lease_until = now() - interval '1 second'")
    assert _state(as_)[1] == 0 and _claim(as_, A, "runner-a")


@pytest.mark.parametrize("n", [1, 5])
def test_only_the_work_a_task_is_for_takes_its_flag(sql, as_, n):
    """A chat turn took it down too, and the task was started by nobody."""
    _several(sql, n)
    assert as_("owner").post(f"/api/agents/{MIA}/wake", json={"source": "t"}).status_code == 200
    for how in (dict(conversation=A, person=True), dict(conversation=A, scope=[1]), dict(conversation=None, scope=[1])):
        assert _runtime(as_, "claim", ref="r", **how)["claimed"], how
        assert _runtime(as_, "release", ref="r")["still_pending"] is True, how
    assert [w["conversation"] for w in _wakes(as_)] == ["*"]
    assert _claim(as_, "*", "runner-task")
    assert _runtime(as_, "release", ref="runner-task")["still_pending"] is False
    assert _wakes(as_) == []


def test_a_task_a_dead_service_had_taken_is_not_lost(sql, as_):
    """The next release, of other work, took its flag down."""
    as_("owner").post(f"/api/agents/{MIA}/wake", json={"source": "t"})
    assert _claim(as_, "*", "runner-dead")
    sql("UPDATE sn_core.agent_wakes SET lease_until = now() - interval '1 second'")
    assert _claim(as_, "*", "runner-mail", scope=[1])
    assert _runtime(as_, "release", ref="runner-mail")["still_pending"] is True


def test_a_flag_raised_during_the_work_stays(sql, as_):
    as_("owner").post(f"/api/agents/{MIA}/wake", json={"source": "t"})
    assert _claim(as_, "*", "runner-task")
    sql("UPDATE sn_core.agent_runtime SET wake_requested_at = now() + interval '1 second'")
    assert _runtime(as_, "release", ref="runner-task")["still_pending"] is True


def test_a_message_in_work_is_not_reported_as_left_unread(sql, as_):
    """Its last reminder is being worked at this moment."""
    _several(sql)
    g = _letters(sql, 1)[0]
    ref = _start(as_, _wakes(as_)[0])
    sql(f"UPDATE sn_core.message_state SET handed_count = 9 WHERE message_id = {g['id']}")
    assert not (pending(as_, MIA) or {}).get("exhausted_ids")
    _runtime(as_, "release", ref=ref)
    assert pending(as_, MIA)["exhausted_ids"] == [g["id"]]


def test_a_wake_with_words_and_no_task_is_a_message(sql, as_):
    """The list of tasks that wait too long reached the agent as "open task #0"."""
    r = as_("owner").post(f"/api/agents/{MIA}/wake", json={
        "source": "planner", "reason": "stale_pending_review", "title": "2 stale tasks", "detail": "#5: A, #6: B"})
    assert r.status_code == 200, r.text
    assert sql(f"SELECT content FROM sn_core.messages WHERE id = {r.json()['message_id']}") == "2 stale tasks\n\n#5: A, #6: B"
    assert _wakes(as_)[0]["ids"] == [r.json()["message_id"]]
