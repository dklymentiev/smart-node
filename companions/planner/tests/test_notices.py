"""What a person reads when the planner tells them about a task.

The planner words its own notices (core-api delivers, the caller
says what). The subject carries the task number and says what happened, by the
task's new status. Motivated by task 610: a data-import task the runner closed
as done reached the owner as "New task assigned: ... It's waiting for you to
review and approve".
"""
import pytest

from planner.notices import word

T = "Monthly stock import"


def _status(stage, **kw):
    return word("status_changed", task_id=610, title=T, to_status=stage, **kw)


def test_task_610_done_says_done_and_asks_nothing():
    n = _status("done", close_outcome="completed")
    assert n["subject"] == f"Task #610 done: {T}"
    assert "review" not in n["text"].lower() and "approve" not in n["text"].lower()
    assert n["link"] == {"kind": "task", "id": 610}


@pytest.mark.parametrize("stage, subject", [
    ("pending_review", f"Task #610 done, waiting for your review: {T}"),
    ("awaiting_approval", f"Task #610 waiting for approval: {T}"),
    ("in_progress", f"Task #610 started: {T}"),
    ("escalated", f"Task #610 needs a decision: {T}"),
    ("open", f"Task #610 is open: {T}"),
])
def test_each_status_has_its_own_subject(stage, subject):
    assert _status(stage)["subject"] == subject


def test_a_closed_task_names_how_it_ended():
    assert _status("rejected", close_outcome="not_possible")["subject"] == \
        f"Task #610 closed (not possible): {T}"
    assert _status("rejected", close_outcome="cancelled")["subject"] == \
        f"Task #610 closed (cancelled): {T}"


def test_a_waiting_task_says_what_it_waits_on():
    n = _status("blocked", wait_reason="person")
    assert n["subject"] == f"Task #610 is waiting: {T}"
    assert "waiting on a person" in n["text"]


def test_an_unknown_status_is_named_not_guessed():
    assert _status("incident_x")["subject"] == f"Task #610 is now incident x: {T}"


def test_assignment_mention_review_and_recurrence():
    assert word("assigned", task_id=5, title="X")["subject"] == "Task #5 assigned to you: X"
    assert word("reviewer_assigned", task_id=5, title="X")["subject"] == \
        "Task #5: you are the reviewer: X"
    m = word("mentioned", task_id=5, title="X", detail="comment 9 by dev: look here")
    assert m["subject"] == "You were mentioned on task #5: X"
    assert "comment 9 by dev: look here" in m["text"]
    assert word("recurring_due", task_id=5, title="X")["subject"] == "Task #5 is due again: X"


def test_the_messenger_text_is_short():
    n = _status("done", close_outcome="completed")
    assert n["short_text"] == n["subject"]


def test_no_task_means_no_link():
    assert word("stale_pending_review", task_id=0, title="2 stale tasks")["link"] is None
