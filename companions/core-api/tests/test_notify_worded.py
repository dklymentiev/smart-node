"""/api/notify as an agnostic delivery service.

The caller words the notice: subject, text, an optional short text for
messengers, an optional link given as kind and id. core-api resolves the
person, takes the channels the person has on (a caller may only narrow them),
builds the link from the node's console address and queues one row per
channel. It knows nothing of tasks, statuses or mentions, and a worded notice
never wakes an agent: waking is POST /api/agents/{slug}/wake.

Motivated by task 610: a data-import task the runner closed as done reached
the owner as "New task assigned: ... It's waiting for you to review and
approve", because core-api worded every event it did not know that way.

The old shape (task_id, event, title, summary) keeps working unchanged while
callers move over: a node's own flows still send it.
"""
import uuid

import pytest
from fastapi import HTTPException

from disposable_pg import disposable_database

CONSOLE = "https://studio.example.test/tasks"


@pytest.fixture(scope="module")
def db():
    with disposable_database() as sql:
        tenant = int(sql("SELECT min(id) FROM sn_config.tenants"))
        sql("INSERT INTO sn_config.agents (tenant_id, slug, title, capability) "
            f"VALUES ({tenant}, 'helper', 'Helper', '')")
        yield sql


@pytest.fixture
def person(db, monkeypatch):
    """A person with email and Telegram on; the module's sender and console set."""
    from routes import notifications
    monkeypatch.setattr(notifications, "_EMAIL_SENDER", "desk@example.test")
    monkeypatch.setattr(notifications, "_TASK_URL_BASE", CONSOLE)
    monkeypatch.setattr(notifications, "_render_notification_html", lambda *a, **k: None)
    monkeypatch.setattr(notifications, "_render_html", lambda *a, **k: None, raising=False)
    tenant = int(db("SELECT min(id) FROM sn_config.tenants"))
    email = f"p{uuid.uuid4().hex[:8]}@example.test"
    uid = int(db(f"INSERT INTO sn_config.users (tenant_id, email, name, role) "
                 f"VALUES ({tenant}, '{email}', 'Pat Doe', 'admin') RETURNING id"))
    for slug, addr in (("email", email), ("telegram", "12345")):
        db("INSERT INTO sn_config.user_channels (id, tenant_id, user_id, channel_slug, address, enabled) "
           f"VALUES ((SELECT coalesce(max(id), 0) + 1 FROM sn_config.user_channels), "
           f"{tenant}, {uid}, '{slug}', '{addr}', true)")
    return email


def _rows(recipient_like):
    import db as dbmod
    with dbmod.cursor() as cur:
        cur.execute("SELECT channel_type, recipient, content, metadata FROM sn_core.messages "
                    "WHERE metadata->>'source' IN ('notify', 'planner') AND "
                    "(recipient = %s OR channel_type = 'telegram' AND content LIKE %s) ORDER BY id",
                    (recipient_like, "%" + recipient_like + "%"))
        return cur.fetchall()


def _notify(**fields):
    from routes.notifications import NotifyRequest, notify
    return notify(NotifyRequest(**fields), principal=None)


def test_the_callers_subject_and_text_are_what_the_person_gets(person):
    out = _notify(assignee=person, subject="Task #610 done: Monthly stock import",
                  text="Task #610 is done. Nothing is needed from you.",
                  link={"kind": "task", "id": 610}, source="planner")
    assert sorted(out["sent"]) == ["email", "telegram"]
    import db as dbmod
    with dbmod.cursor() as cur:
        cur.execute("SELECT content, metadata FROM sn_core.messages WHERE channel_type = 'email' "
                    "AND recipient = %s", (person,))
        mail = cur.fetchone()
    assert mail["metadata"]["subject"] == "Task #610 done: Monthly stock import"
    assert mail["content"].startswith("Task #610 is done. Nothing is needed from you.")
    assert f"{CONSOLE}/610" in mail["content"], "core-api builds the link from kind and id"
    assert "review and approve" not in mail["content"]
    assert mail["metadata"]["source"] == "planner"


def test_a_messenger_gets_the_short_text(person):
    _notify(assignee=person, subject="Task #7 started: X", text="A long text about task 7.",
            short_text="Task #7 started", link={"kind": "task", "id": 7})
    import db as dbmod
    with dbmod.cursor() as cur:
        cur.execute("SELECT content FROM sn_core.messages WHERE channel_type = 'telegram' "
                    "ORDER BY id DESC LIMIT 1")
        tg = cur.fetchone()["content"]
    assert tg.startswith("Task #7 started") and "long text" not in tg
    assert f"{CONSOLE}/7" in tg


def test_a_caller_may_narrow_the_channels_but_not_widen_them(person, db):
    out = _notify(assignee=person, subject="s", text="t", channels=["telegram"])
    assert out["sent"] == ["telegram"]
    db(f"UPDATE sn_config.user_channels SET enabled = false WHERE address = '12345'")
    out = _notify(assignee=person, subject="s", text="t", channels=["telegram"])
    assert out["sent"] == [], "a channel the person turned off is not used"


def test_a_worded_notice_never_wakes_an_agent(db):
    out = _notify(assignee="helper", subject="Task #9 assigned to you: X", text="t",
                  link={"kind": "task", "id": 9})
    assert out["woke"] is None
    assert int(db("SELECT count(*) FROM sn_core.messages WHERE recipient = 'helper' "
                  "AND metadata->>'source' = 'planner'")) == 0


def test_subject_without_text_or_text_without_subject_is_refused():
    from pydantic import ValidationError
    from routes.notifications import NotifyRequest
    with pytest.raises(ValidationError):
        NotifyRequest(assignee="x", text="only text")
    with pytest.raises(ValidationError):
        NotifyRequest(assignee="x")


def test_the_old_shape_still_works_and_its_subject_is_kept(person):
    out = _notify(assignee=person, task_id=11, event="hitl.question", title="Import the stock?",
                  summary="s", subject="Approval needed: Import the stock?")
    assert "email" in out["sent"]
    import db as dbmod
    with dbmod.cursor() as cur:
        cur.execute("SELECT metadata FROM sn_core.messages WHERE channel_type = 'email' "
                    "AND recipient = %s ORDER BY id DESC LIMIT 1", (person,))
        assert cur.fetchone()["metadata"]["subject"] == "Approval needed: Import the stock?"


def test_a_task_wake_is_one_message_per_agent_and_task(db):
    from routes.agents import WakeRequest, agent_wake
    first = agent_wake("helper", WakeRequest(source="planner", reason="assigned", task_id=42,
                                             title="Count the stock"))
    again = agent_wake("helper", WakeRequest(source="planner", reason="status_changed", task_id=42,
                                             title="Count the stock"))
    assert first["woke"] == "helper" and first["message_id"] == again["message_id"]
    assert again["already_waiting"] is True
    text = db(f"SELECT content FROM sn_core.messages WHERE id = {first['message_id']}")
    assert "task #42" in text and "Count the stock" in text


def test_waking_someone_who_is_not_an_agent_is_404(db):
    from routes.agents import WakeRequest, agent_wake
    with pytest.raises(HTTPException) as e:
        agent_wake("nobody", WakeRequest(source="planner", reason="assigned", task_id=1))
    assert e.value.status_code == 404
