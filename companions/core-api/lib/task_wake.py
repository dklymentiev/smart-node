"""Wake an agent for one task: an internal message that names the task.

Called by POST /api/agents/{slug}/wake when the caller names a task, and by
the old shape of POST /api/notify while callers move over to that call.

WHY. A task used to reach an agent as one timestamp, agent_runtime
.wake_requested_at. The planner sent the task id, and it was dropped: the agent
woke to a fixed sentence, had to guess which task was meant, and several
requests raised while it was busy collapsed into one mark. On 2026-10-10 an
agent woken for a task looked for its open tasks, found none because the task
was already in progress, and went back to sleep with the work untouched.

The owner's decision: the reason for a wake is a record with content, and the
record is an internal message from the node. The Runner already wakes a free
agent for a new message and leaves a busy one alone, and its wake sentence
already says: a waiting message that names a task is the task to work on. So
the inbox becomes the agent's queue of work and the answer to "why was it
woken".

One open message per (agent, task) (one mark per subject):
the planner tells about one write that changes both status and assignee
twice, and a second message for the same task would only be a second thing to
close.
"""
import email.utils
import os

from psycopg2.extras import Json

REASONS = {
    "assigned": "it was assigned to you",
    "reviewer_assigned": "you were made its reviewer",
    "status_changed": "its status changed",
    "stale_pending_review": "it has been waiting for review for a long time",
    "mentioned": "a comment on it is addressed to you",
    "recurring_due": "it is a recurring task and its next cycle came due",
}


def task_wake_message(cur, agent: str, tenant_id: int, *, task_id: int, reason: str,
                      title: str = "", detail: str = "") -> tuple[int, bool]:
    """Write the wake message for ``agent`` and ``task_id``, or find the open one.

    Returns (message id, True when a new message was written).
    """
    # Two tells for one write arrive together, each in its own transaction,
    # and each used to look before the other had committed: both found nothing
    # and both wrote, two messages for one task. The lock makes the second
    # wait for the first to commit, so it sees the message and stops.
    cur.execute("SELECT pg_advisory_xact_lock(hashtext(%s))",
                ("task-wake:%s:%s" % (agent, task_id),))
    cur.execute(
        "SELECT m.id FROM sn_core.messages m "
        "JOIN sn_core.message_state ms ON ms.message_id = m.id "
        "WHERE m.channel_type = 'internal' AND m.sender = 'system' AND m.recipient = %s "
        "  AND m.metadata->>'source' = 'planner' AND m.metadata->>'task_id' = %s "
        "  AND ms.status IN ('new', 'routed') "
        "ORDER BY m.id DESC LIMIT 1",
        (agent, str(task_id)))
    waiting = cur.fetchone()
    if waiting is not None:
        return waiting["id"], False
    why = REASONS.get(reason, reason)
    if reason == "mentioned" and (detail or "").strip():
        # Which comment, and whose: the planner sends it as the detail.
        why += " (%s)" % detail.strip()
    title = (title or "").strip()
    text = (
        "The node woke you for task #%d%s, because %s. Work on THAT task: open task #%d, "
        "read its description and its comments (if a workflow runs the task, your "
        "instructions are the latest work order in the comments), and do what it asks. "
        "Close this message when you have taken the task; it needs no reply."
        % (task_id, (" (%s)" % title) if title else "", why, task_id))
    return _write(cur, agent, tenant_id, text,
                  {"source": "planner", "kind": "task", "task_id": task_id, "reason": reason}), True


def report_message(cur, agent: str, tenant_id: int, *, source: str, reason: str, title: str, detail: str) -> int:
    """A wake that names no task but says something (a list of tasks that wait too long):
    the words are the message."""
    return _write(cur, agent, tenant_id, "\n\n".join(x.strip() for x in (title, detail) if x.strip()),
                  {"source": source, "kind": "report", "reason": reason})


def _write(cur, agent: str, tenant_id: int, text: str, metadata: dict) -> int:
    ext = email.utils.make_msgid(domain=os.environ.get("SMART_NODE_DOMAIN") or "smart-node.local")
    cur.execute(
        "INSERT INTO sn_core.messages "
        "  (channel_type, channel_id, external_id, thread_id, direction, sender, "
        "   recipient, content, content_type, metadata, tenant_id) "
        "VALUES ('internal', 'system', %s, %s, 'inbound', 'system', %s, %s, "
        "        'text/plain', %s, %s) RETURNING id",
        (ext, ext, agent, text, Json(metadata), tenant_id))
    return cur.fetchone()["id"]
