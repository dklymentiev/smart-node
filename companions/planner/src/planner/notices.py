"""What a person reads when the planner tells them about a task.

core-api's POST /api/notify only delivers: the caller sends the
subject, the text, a short text for messengers and the link as kind and id.
The planner is the caller that knows what happened to a task, so its words
live here, in one place, and every channel says the same thing.

The subject carries the task number and says what happened, by the task's new
status. It used to be "New task assigned: <title>" with "It's waiting for you
to review and approve" for almost every event: task 610, a data-import task
the runner had closed as done, reached the owner that way.

``to_status`` is the stage name the pipeline speaks (pending_review, done ...);
``wait_reason`` and ``close_outcome`` are the dictionary codes that say the
rest (migration 0010). Labels for the seeded codes are below; a code a node
added is shown with its underscores as spaces rather than guessed at.
"""
from __future__ import annotations

_WAITS = {
    "approval": "awaiting approval",
    "review": "in review",
    "owner": "waiting for the owner's decision",
    "person": "waiting on a person",
    "dependency": "waiting on another task",
    "schedule": "scheduled for later",
    "error": "stopped by an error",
}

_OUTCOMES = {
    "completed": "done",
    "cancelled": "cancelled",
    "rejected": "rejected",
    "not_possible": "not possible",
    "duplicate": "duplicate",
}


def _label(code: str | None, labels: dict[str, str]) -> str:
    return labels.get(code or "", (code or "").replace("_", " "))


def _status_words(n: int, to_status: str | None, wait_reason: str | None,
                  close_outcome: str | None) -> tuple[str, str]:
    """(what the subject says, what the text says) for a task that moved."""
    stage = to_status or ""
    if stage == "pending_review":
        return ("done, waiting for your review",
                f"The work on task #{n} is done and waits for your review.")
    if stage == "awaiting_approval":
        return ("waiting for approval",
                f"Task #{n} waits for approval before the work starts.")
    if stage == "in_progress":
        return "started", f"Work on task #{n} has started."
    if stage == "escalated":
        return ("needs a decision",
                f"Task #{n} is stopped until a decision is made on what to do.")
    if stage == "blocked":
        why = _label(wait_reason, _WAITS) or "waiting"
        return "is waiting", f"Task #{n} is waiting ({why})."
    if stage == "open":
        return "is open", f"Task #{n} is open and waits to be taken."
    if stage == "done":
        return "done", f"Task #{n} is done. Nothing is needed from you."
    if stage == "rejected":
        how = _label(close_outcome, _OUTCOMES) or "closed"
        return f"closed ({how})", f"Task #{n} was closed: {how}."
    name = stage.replace("_", " ") or "changed"
    return f"is now {name}", f"Task #{n} is now {name}."


def word(event: str, *, task_id: int, title: str = "", to_status: str | None = None,
         wait_reason: str | None = None, close_outcome: str | None = None,
         detail: str = "") -> dict:
    """The notice for one event on one task: subject, text, short_text, link."""
    n = task_id
    title = (title or "").strip()
    detail = (detail or "").strip()
    if event == "assigned":
        subject = f"Task #{n} assigned to you"
        text = f"Task #{n} was assigned to you."
    elif event == "reviewer_assigned":
        subject = f"Task #{n}: you are the reviewer"
        text = f"You were made the reviewer of task #{n}."
    elif event == "mentioned":
        subject = f"You were mentioned on task #{n}"
        text = f"You were mentioned in a comment on task #{n}."
    elif event == "recurring_due":
        subject = f"Task #{n} is due again"
        text = f"Recurring task #{n} is due again."
    elif event == "stale_in_progress_escalated":
        subject = f"Task #{n} stalled: it needs a decision"
        text = f"Nobody has worked on task #{n} for a while, and the reminders are over."
    elif event == "status_changed":
        what, text = _status_words(n, to_status, wait_reason, close_outcome)
        subject = f"Task #{n} {what}"
    else:
        subject = f"Task #{n}: {event.replace('_', ' ')}" if n else event.replace("_", " ")
        text = subject + "."
    if title:
        subject = f"{subject}: {title}"
        text = f"{text}\n\n{title}"
    # The planner's summary for these three is only the status code; for the
    # others (which comment, which cycle) it is what the person needs to read.
    if detail and event not in ("assigned", "reviewer_assigned", "status_changed"):
        text = f"{text}\n\n{detail}"
    return {
        "subject": subject[:200],
        "text": text,
        "short_text": subject[:200],
        "link": {"kind": "task", "id": n} if n else None,
    }
