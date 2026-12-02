"""Approvals waiting on a person.

The HITL delivery worker reports each request into sn_core.approvals through
the delivery port (POST /api/hitl/approval); the person reads only their own
(GET /api/approvals, /api/approvals/{id}); the asking agent gets the Studio
page link to send (GET /api/hitl/approval-link/{id}). Pinned against a
throwaway database built from the tree's bootstrap files.
"""

from __future__ import annotations

import json
import uuid
from types import SimpleNamespace
from unittest.mock import patch

import pytest
from fastapi import HTTPException

from disposable_pg import disposable_database, principals


def messages_cursor():
    from db import cursor
    return cursor()


@pytest.fixture(scope="module")
def node():
    with disposable_database() as sql:
        yield sql, principals(sql)


def _report(rid, *, result=None, actor="admin", agent="quill", expires="2999-01-01T00:00:00+00:00"):
    from routes import hitl
    body = hitl.ApprovalReport(
        request_id=rid, reference="task:42", agent=agent, recipient="owner",
        recipient_actor_id=actor, title="Pick a comment", text="Three options <b>here</b>",
        link=f"https://decide.example.com/r/{rid[:8]}", expires_at=expires, result=result,
        choices=[{"value": "a", "label": "Publish this reply"}, {"value": "b", "label": "Cancel"},
                 {"bad": "shape"}])
    with patch.object(hitl, "_delivery_peer"):
        return hitl.approval(body, SimpleNamespace())


def _said(sql, rid):
    return int(sql("SELECT count(*) FROM sn_core.events WHERE event_type = 'approval.changed' "
                   f"AND entity_id = '{rid}'"))


def test_a_request_is_kept_once_and_said_only_when_it_changes(node):
    sql, _ = node
    rid = str(uuid.uuid4())
    assert _report(rid)["changed"] is True
    assert _report(rid)["changed"] is False            # the next pass finds nothing new
    assert _said(sql, rid) == 1
    out = _report(rid, result={"status": "answered", "request_id": rid, "answer": {"choice": "b"},
                               "signed_at": "2026-11-28T10:00:00+00:00"})
    assert out == {"ok": True, "changed": True, "status": "answered"}
    assert _said(sql, rid) == 2
    # a pending copy read later never takes it back
    assert _report(rid)["changed"] is False
    assert sql(f"SELECT status FROM sn_core.approvals WHERE request_id = '{rid}'") == "answered"


def test_a_report_outside_the_shape_is_refused(node):
    from routes import hitl
    bad = hitl.ApprovalReport(request_id="not-an-id", reference="task:1", agent="quill",
                              recipient="o", recipient_actor_id="admin")
    with patch.object(hitl, "_delivery_peer"), pytest.raises(HTTPException) as e:
        hitl.approval(bad, SimpleNamespace())
    assert e.value.status_code == 400
    worse = hitl.ApprovalReport(request_id=str(uuid.uuid4()), reference="task:1", agent="quill",
                                recipient="o", recipient_actor_id="admin",
                                link="javascript:alert(1)")
    with patch.object(hitl, "_delivery_peer"), pytest.raises(HTTPException):
        hitl.approval(worse, SimpleNamespace())


def test_only_the_delivery_worker_may_report(node):
    from routes import hitl
    body = hitl.ApprovalReport(request_id=str(uuid.uuid4()), reference="task:1", agent="quill",
                               recipient="o", recipient_actor_id="admin")
    with patch.object(hitl, "peer_credentials", return_value=None), pytest.raises(HTTPException) as e:
        hitl.approval(body, SimpleNamespace())
    assert e.value.status_code == 403


def test_the_person_reads_their_own_approvals_and_nobody_else_does(node):
    from routes import approvals
    sql, people = node
    mine, theirs = str(uuid.uuid4()), str(uuid.uuid4())
    _report(mine, actor="admin")
    _report(theirs, actor="someone-else")
    ids = [a["request_id"] for a in approvals.list_approvals(people["owner"])["approvals"]]
    assert mine in ids and theirs not in ids
    one = approvals.get_approval(mine, people["owner"])
    assert one["id"] == f"hitl:{mine}" and one["text"] == "Three options <b>here</b>"
    # what the person chooses from, as the agent offered it (a malformed entry dropped)
    assert one["choices"] == [{"value": "a", "label": "Publish this reply"}, {"value": "b", "label": "Cancel"}]
    for rid, who in ((theirs, people["owner"]), (mine, people["admin"]), ("../etc", people["owner"])):
        with pytest.raises(HTTPException) as e:
            approvals.get_approval(rid, who)
        assert e.value.status_code == 404


def test_a_request_past_its_deadline_is_no_longer_waiting(node):
    from routes import approvals
    _, people = node
    old = str(uuid.uuid4())
    _report(old, expires="2020-01-01T00:00:00+00:00")
    ids = [a["request_id"] for a in approvals.list_approvals(people["owner"])["approvals"]]
    assert old not in ids
    # its own page still opens, and says it expired (one place decides expiry)
    assert approvals.get_approval(old, people["owner"])["status"] == "expired"


def test_the_list_shows_what_was_decided_in_the_last_day_by_when_it_was_decided(node):
    """A request reported late, or an old delivered one reported once, is dated
    by its signature or its deadline, not by the moment it was reported."""
    from routes import approvals
    _, people = node
    today, long_ago, expired_long_ago = (str(uuid.uuid4()) for _ in range(3))
    from datetime import datetime, timezone
    now = datetime.now(timezone.utc).isoformat()
    _report(today, result={"status": "answered", "request_id": today, "signed_at": now})
    _report(long_ago, result={"status": "answered", "request_id": long_ago,
                              "signed_at": "2026-10-01T10:00:00+00:00"})
    _report(expired_long_ago, expires="2026-10-01T10:00:00+00:00", result={"status": "expired"})
    ids = [a["request_id"] for a in approvals.list_approvals(people["owner"])["approvals"]]
    assert today in ids
    assert long_ago not in ids and expired_long_ago not in ids


def test_the_asking_agent_gets_the_studio_page_to_send(node, monkeypatch):
    from auth import Principal
    from routes import hitl
    _, people = node
    rid = str(uuid.uuid4())
    _report(rid, agent="quill")
    monkeypatch.setenv("SN_CONSOLE_URL", "https://studio.example.com/tasks")
    quill = Principal(username="quill", user_id=0, tenant_id=people["owner"].tenant_id, role="agent",
                      actor_id="agent:quill", actor_kind="agent", strength="proved")
    assert hitl.approval_link(rid, quill) == {"link": f"https://studio.example.com/approvals/{rid}"}
    other = Principal(username="john", user_id=0, tenant_id=people["owner"].tenant_id, role="agent",
                      actor_id="agent:john", actor_kind="agent", strength="proved")
    with pytest.raises(HTTPException):
        hitl.approval_link(rid, other)
    monkeypatch.delenv("SN_CONSOLE_URL")
    with pytest.raises(HTTPException) as e:
        hitl.approval_link(rid, quill)             # no Studio address: said at once, not as "not found"
    assert e.value.status_code == 503


def test_an_approval_change_reaches_every_open_page_as_an_address(node):
    import event_stream
    q = event_stream.subscribe(1, 1)
    try:
        event_stream._deliver(None, json.dumps({"id": 7, "type": "approval.changed",
                                                "entity_type": "approval", "entity_id": "x"}))
        got = q.get_nowait()
        assert got == {"id": 7, "type": "approval.changed"}
    finally:
        event_stream.unsubscribe(1, 1, q)


# ---- answered in the Studio ----

def _studio(rid, *, actor="admin", agent="quill", assurance="session", expires="2999-01-01T00:00:00+00:00"):
    from routes import hitl
    body = hitl.ApprovalReport(
        request_id=rid, reference="task:42", agent=agent, recipient="owner",
        recipient_actor_id=actor, title="Reply to a post", text="Draft reply",
        expires_at=expires, mode="studio", assurance=assurance,
        choices=[{"value": "publish", "label": "Publish this reply"}, {"value": "skip", "label": "Skip"}])
    with patch.object(hitl, "_delivery_peer"):
        return hitl.approval(body, SimpleNamespace())


def _signed_in(people, strength="session"):
    from dataclasses import replace
    return replace(people["owner"], strength=strength)


def _req(**headers):
    return SimpleNamespace(headers={k.lower().replace("_", "-"): v for k, v in headers.items()})


def _answer(rid, choice, who, req, comment="", fields=None):
    from routes import approvals
    return approvals.answer(rid, approvals.Answer(choice=choice, comment=comment, fields=fields), req, who)


def _outcome(rid):
    from routes import hitl
    with patch.object(hitl, "_delivery_peer"):
        return hitl.approval_outcome(rid, SimpleNamespace())


def test_a_normal_request_is_answered_with_one_tap_and_says_how(node):
    sql, people = node
    rid = str(uuid.uuid4())
    _studio(rid)
    before = _said(sql, rid)
    out = _answer(rid, "publish", _signed_in(people), _req(Remote_Auth_Method="passkey"))
    assert out["confirmed_by"] == "studio-signin-passkey"
    assert _said(sql, rid) == before + 1
    got = _outcome(rid)
    # the answer in the engine's one shape: no empty comment
    assert got["status"] == "answered" and got["answer"] == {"choice": "publish"}
    assert got["confirmation"].startswith("confirmed in the Studio by")
    # once: a second answer is refused
    with pytest.raises(HTTPException) as e:
        _answer(rid, "skip", _signed_in(people), _req(Remote_Auth_Method="passkey"))
    assert e.value.status_code == 409


def test_only_the_recipient_from_a_signed_in_session_with_an_offered_choice(node):
    _, people = node
    rid = str(uuid.uuid4())
    _studio(rid)
    for who, req, code in (
            (_signed_in(people, "proved"), _req(Remote_Auth_Method="passkey"), 403),   # not a browser session
            (_signed_in(people), _req(), 403),                                        # sign-in unknown
            (people["admin"], _req(Remote_Auth_Method="passkey"), 403)):               # another person
        with pytest.raises(HTTPException) as e:
            _answer(rid, "publish", who, req)
        assert e.value.status_code in (code, 404)
    with pytest.raises(HTTPException) as e:
        _answer(rid, "delete-everything", _signed_in(people), _req(Remote_Auth_Method="passkey"))
    assert e.value.status_code == 400


def test_an_important_request_needs_a_fresh_check_bound_to_this_answer(node):
    import time as _t
    from routes import approvals
    _, people = node
    rid = str(uuid.uuid4())
    _studio(rid, assurance="fresh")
    now = int(_t.time())
    right = approvals.binding(rid, {"choice": "publish"})
    for header in ("",                                                  # none
                   f"{approvals.binding(rid, {'choice': 'skip'})} {now} passkey",  # another choice
                   f"{approvals.binding(str(uuid.uuid4()), {'choice': 'publish'})} {now} passkey",  # another request
                   f"{right} {now - 121} passkey"):                     # too old
        with pytest.raises(HTTPException) as e:
            _answer(rid, "publish", _signed_in(people),
                    _req(Remote_Auth_Method="passkey", Remote_Reconfirm=header or "-"))
        assert e.value.status_code == 428
    out = _answer(rid, "publish", _signed_in(people),
                  _req(Remote_Auth_Method="passkey", Remote_Reconfirm=f"{right} {now} passkey"))
    assert out["confirmed_by"] == "studio-reconfirm-passkey"


def test_a_studio_request_past_its_deadline_expires_once_for_every_reader(node):
    sql, people = node
    rid = str(uuid.uuid4())
    _studio(rid, expires="2020-01-01T00:00:00+00:00")
    assert _outcome(rid)["status"] == "expired"
    with pytest.raises(HTTPException) as e:
        _answer(rid, "publish", _signed_in(people), _req(Remote_Auth_Method="passkey"))
    assert e.value.status_code == 409
    assert _said(sql, rid) == 2   # reported once, expired once


def test_a_report_never_settles_a_studio_request_and_a_signing_page_one_is_not_answered_here(node):
    _, people = node
    rid = str(uuid.uuid4())
    _studio(rid)
    from routes import hitl
    body = hitl.ApprovalReport(request_id=rid, reference="task:42", agent="quill", recipient="owner",
                               recipient_actor_id="admin", mode="studio",
                               result={"status": "answered", "request_id": rid, "answer": {"choice": "skip"}})
    with patch.object(hitl, "_delivery_peer"):
        assert hitl.approval(body, SimpleNamespace())["changed"] is False
    device = str(uuid.uuid4())
    _report(device)
    with pytest.raises(HTTPException) as e:
        _answer(device, "a", _signed_in(people), _req(Remote_Auth_Method="passkey"))
    assert e.value.status_code == 409


def test_a_question_whose_task_closed_is_withdrawn_also_from_the_studio(node):
    sql, _ = node
    rid = str(uuid.uuid4())
    _studio(rid)
    from routes import hitl
    body = hitl.ApprovalReport(request_id=rid, reference="task:42", agent="quill", recipient="owner",
                               recipient_actor_id="admin", mode="studio", withdrawn=True,
                               result={"status": "expired"})
    with patch.object(hitl, "_delivery_peer"):
        assert hitl.approval(body, SimpleNamespace())["status"] == "expired"
    assert sql(f"SELECT confirmed_by FROM sn_core.approvals WHERE request_id = '{rid}'").strip() == "task-closed"
    # withdrawn says nothing for an answer: a report still never answers a Studio request
    other = str(uuid.uuid4())
    _studio(other)
    body = hitl.ApprovalReport(request_id=other, reference="task:42", agent="quill", recipient="owner",
                               recipient_actor_id="admin", mode="studio", withdrawn=True,
                               result={"status": "answered", "request_id": other, "answer": {"choice": "skip"}})
    with patch.object(hitl, "_delivery_peer"):
        assert hitl.approval(body, SimpleNamespace())["changed"] is False


def test_a_question_from_a_chat_is_answered_back_into_that_chat(node):
    sql, people = node
    from routes import hitl
    rid = str(uuid.uuid4())
    desk = sql(f"INSERT INTO sn_core.desks (title, owner_user_id, tenant_id, metadata) VALUES ('t', {people['owner'].user_id}, "
               f"{people['owner'].tenant_id}, '{{\"agent\": \"quill\"}}') RETURNING id").strip().splitlines()[0]
    pick = {"name": "style", "label": "Style", "type": "select", "display": "list", "required": True,
            "options": [{"value": "v0", "label": "Warm"}, {"value": "v1", "label": "Silver"}]}
    manifest = {"title": "Which style?", "asked_by": "quill", "blocks": [],
                "answers": {"choices": [{"value": "use", "label": "Use this"}, {"value": "cancel", "label": "Not now"}],
                            "fields": [pick], "comment": {"max_length": 500}}}
    body = hitl.ApprovalReport(request_id=rid, reference=f"desk:{desk}", agent="quill", recipient="owner",
                               recipient_actor_id="admin", title="Which style?", text="", mode="studio",
                               manifest=manifest, choices=manifest["answers"]["choices"])
    with patch.object(hitl, "_delivery_peer"):
        hitl.approval(body, SimpleNamespace())
    assert sql(f"SELECT desk_id || '|' || coalesce(task_id::text, '-') FROM sn_core.approvals WHERE request_id = '{rid}'").strip() == f"{desk}|-"
    # answered through core-api itself, no Studio in between: the asking agent gets it,
    # tied to the chat, and its reply goes back into that chat
    _answer(rid, "use", _signed_in(people), _req(Remote_Auth_Method="passkey"), fields={"style": "v1"})
    got = sql("SELECT recipient || '|' || (metadata->>'desk_id') || '|' || content FROM sn_core.messages "
              f"WHERE metadata->>'source' = 'approval' AND metadata->>'approval_id' = '{rid}'")
    assert got.startswith(f"quill|{desk}|")
    assert 'Answer to "Which style?": Use this' in got and "Style: Silver (v1)" in got
    from routes import messages
    meta = json.loads(sql(f"SELECT metadata FROM sn_core.messages WHERE metadata->>'source' = 'approval' "
                          f"AND metadata->>'approval_id' = '{rid}'"))
    with messages_cursor() as cur:
        assert messages._relay_desk_for(cur, meta["origin"], "system", meta, answering="quill") == f"desk:{desk}"


def test_only_that_chat_agent_or_a_colleague_called_in_asks_from_a_chat(node):
    sql, people = node
    from routes import hitl
    desk = sql(f"INSERT INTO sn_core.desks (title, owner_user_id, tenant_id, metadata) VALUES ('t', {people['owner'].user_id}, "
               f"{people['owner'].tenant_id}, '{{\"agent\": \"quill\"}}') RETURNING id").strip().splitlines()[0]

    def ask(agent):
        body = hitl.ApprovalReport(request_id=str(uuid.uuid4()), reference=f"desk:{desk}", agent=agent,
                                   recipient="owner", recipient_actor_id="admin", title="Pick", text="", mode="studio")
        with patch.object(hitl, "_delivery_peer"):
            return hitl.approval(body, SimpleNamespace())
    assert ask("quill")["changed"] is True
    with pytest.raises(HTTPException) as e:
        ask("john")
    assert e.value.status_code == 403
    def call(ext, when):
        meta = ('{"kind": "chat", "reason": "mentioned", "desk_id": "%s", '
                '"origin": {"channel": "web-chat", "conversation": "desk:%s"}}' % (desk, desk))
        sql("INSERT INTO sn_core.messages (channel_type, channel_id, external_id, thread_id, direction, sender, "
            f"recipient, content, metadata, tenant_id, received_at) VALUES ('internal', 'chat', '{ext}', '{ext}', "
            f"'inbound', 'owner', 'john', '@john look', '{meta}', {people['owner'].tenant_id}, now() - interval '{when}')")
    # a call into the chat two days ago no longer lets him ask there
    call(f"old-{desk}", "2 days")
    with pytest.raises(HTTPException) as e:
        ask("john")
    assert e.value.status_code == 403
    # called in now: he asks there
    call(f"new-{desk}", "1 minute")
    assert ask("john")["changed"] is True


def test_the_question_card_in_a_chat_says_which_approval_it_is(node):
    sql, people = node
    from routes import hitl
    desk = sql(f"INSERT INTO sn_core.desks (title, owner_user_id, tenant_id, metadata) VALUES ('t', {people['owner'].user_id}, "
               f"{people['owner'].tenant_id}, '{{\"agent\": \"quill\"}}') RETURNING id").strip().splitlines()[0]
    rid = str(uuid.uuid4())
    body = hitl.ApprovalReport(request_id=rid, reference=f"desk:{desk}", agent="quill", recipient="owner",
                               recipient_actor_id="admin", title="Pick", text="", mode="studio")
    with patch.object(hitl, "_delivery_peer"):
        hitl.approval(body, SimpleNamespace())
    assert sql(f"SELECT recipient FROM sn_core.messages WHERE metadata->>'approval_id' = '{rid}'").strip() == f"desk:{desk}"


def test_a_chat_picture_is_stored_only_by_that_chat_agent(node):
    import asyncio
    sql, people = node
    from routes import hitl
    from auth import Principal
    tenant = people["owner"].tenant_id
    desk = sql(f"INSERT INTO sn_core.desks (title, owner_user_id, tenant_id, metadata) VALUES ('t', {people['owner'].user_id}, {tenant}, "
               "'{\"agent\": \"quill\"}') RETURNING id").strip().splitlines()[0]
    png = bytes.fromhex("89504e470d0a1a0a") + b"\x00" * 64
    req = SimpleNamespace(headers={"x-filename": "v0.png"}, body=lambda: asyncio.sleep(0, png))
    agent = lambda slug: Principal(username=slug, user_id=0, tenant_id=tenant, role="agent", actor_id=f"agent:{slug}",
                                   actor_kind="agent", strength="proved")
    with patch("routes.desks._ATTACHMENT_DIR", "/tmp/sn-test-attachments"):
        row = asyncio.run(hitl.chat_picture(desk, req, agent("quill")))
        assert row["content_type"] == "image/png"
        with pytest.raises(HTTPException) as e:
            asyncio.run(hitl.chat_picture(desk, req, agent("john")))
        assert e.value.status_code == 404
        not_a_picture = SimpleNamespace(headers={}, body=lambda: asyncio.sleep(0, b"%PDF-1.7 hello"))
        with pytest.raises(HTTPException) as e:
            asyncio.run(hitl.chat_picture(desk, not_a_picture, agent("quill")))
        assert e.value.status_code == 415


def test_the_asking_agent_reads_how_its_answer_was_confirmed_and_nobody_else(node):
    from auth import Principal
    from routes import hitl
    _, people = node
    rid = str(uuid.uuid4())
    _studio(rid, agent="quill")
    _answer(rid, "skip", _signed_in(people), _req(Remote_Auth_Method="password"))
    quill = Principal(username="quill", user_id=0, tenant_id=people["owner"].tenant_id, role="agent",
                      actor_id="agent:quill", actor_kind="agent", strength="proved")
    got = hitl.answer_for_agent(rid, quill)
    assert got["answer"]["choice"] == "skip" and "password" in got["confirmation"]
    john = Principal(username="john", user_id=0, tenant_id=people["owner"].tenant_id, role="agent",
                     actor_id="agent:john", actor_kind="agent", strength="proved")
    with pytest.raises(HTTPException) as e:
        hitl.answer_for_agent(rid, john)
    assert e.value.status_code == 404


# ---- a request is a form ----

REPLY_FORM = {
    "title": "Reply to @maria?", "asked_by": "quill",
    "blocks": [{"type": "text", "text": "She asks how bot managers scale."},
               {"type": "quote", "text": "Bot managers become the bottleneck.", "cite": "@maria on X"}],
    "answers": {"choices": [{"value": "publish", "label": "Publish"}, {"value": "cancel", "label": "Skip"}],
                "fields": [{"name": "reply", "label": "Reply", "type": "select", "display": "list",
                            "required": True, "options": [{"value": "a", "label": "Variant A"},
                                                          {"value": "b", "label": "Variant B"}]}],
                "comment": {"max_length": 500}},
}


def _form_request(rid, assurance="session"):
    from routes import hitl
    body = hitl.ApprovalReport(
        request_id=rid, reference="task:42", agent="quill", recipient="owner", recipient_actor_id="admin",
        title=REPLY_FORM["title"], text="She asks how bot managers scale.", mode="studio",
        assurance=assurance, expires_at="2999-01-01T00:00:00+00:00",
        choices=REPLY_FORM["answers"]["choices"], manifest=REPLY_FORM)
    with patch.object(hitl, "_delivery_peer"):
        return hitl.approval(body, SimpleNamespace())


def test_the_form_is_kept_and_read_back_for_the_studio(node):
    _, people = node
    rid = str(uuid.uuid4())
    _form_request(rid)
    from routes import approvals
    got = approvals.get_approval(rid, people["owner"])
    assert got["manifest"]["blocks"][1]["type"] == "quote"
    assert got["manifest"]["answers"]["fields"][0]["display"] == "list"


def test_an_answer_must_fit_the_form_by_the_engines_rules(node):
    _, people = node
    rid = str(uuid.uuid4())
    _form_request(rid)
    signed = (_signed_in(people), _req(Remote_Auth_Method="passkey"))
    for fields in (None, {}, {"reply": "c"}, {"reply": "a", "extra": "x"}):   # missing, unknown, extra
        with pytest.raises(HTTPException) as e:
            _answer(rid, "publish", *signed, fields=fields)
        assert e.value.status_code == 400
    _answer(rid, "publish", *signed, fields={"reply": "b"}, comment="  shorter please ")
    assert _outcome(rid)["answer"] == {"choice": "publish", "fields": {"reply": "b"}, "comment": "shorter please"}


def test_skip_is_cancel_and_needs_no_field(node):
    _, people = node
    rid = str(uuid.uuid4())
    _form_request(rid)
    _answer(rid, "cancel", _signed_in(people), _req(Remote_Auth_Method="passkey"), fields={"reply": "a"})
    assert _outcome(rid)["answer"] == {"choice": "cancel"}


def test_skip_on_an_important_request_needs_no_fresh_check(node):
    _, people = node
    rid = str(uuid.uuid4())
    _form_request(rid, assurance="fresh")
    out = _answer(rid, "cancel", _signed_in(people), _req(Remote_Auth_Method="passkey"))
    assert out["confirmed_by"] == "studio-signin-passkey"
    assert _outcome(rid)["answer"] == {"choice": "cancel"}


def test_a_fresh_check_covers_the_variant_chosen(node):
    import time as _t
    from routes import approvals
    _, people = node
    rid = str(uuid.uuid4())
    _form_request(rid, assurance="fresh")
    now = int(_t.time())
    other = approvals.binding(rid, {"choice": "publish", "fields": {"reply": "a"}})
    with pytest.raises(HTTPException) as e:
        _answer(rid, "publish", _signed_in(people),
                _req(Remote_Auth_Method="passkey", Remote_Reconfirm=f"{other} {now} passkey"), fields={"reply": "b"})
    assert e.value.status_code == 428
    right = approvals.binding(rid, {"choice": "publish", "fields": {"reply": "b"}})
    out = _answer(rid, "publish", _signed_in(people),
                  _req(Remote_Auth_Method="passkey", Remote_Reconfirm=f"{right} {now} passkey"), fields={"reply": "b"})
    assert out["confirmed_by"] == "studio-reconfirm-passkey"


def test_the_binding_is_the_canonical_answer_text():
    # the same vector the Studio's test hashes (test/approvals-form.test.mjs)
    import hashlib
    from routes import approvals
    rid = "00000000-0000-4000-8000-000000000001"
    answer = {"fields": {"reply": "b", "n": 3}, "choice": "publish", "comment": "café"}
    canon = '{"choice":"publish","comment":"café","fields":{"n":3,"reply":"b"}}'
    assert approvals.binding(rid, answer) == hashlib.sha256(f"v2|{rid}|{canon}".encode()).hexdigest()
    assert approvals.binding(rid, answer) == "1d6834259077d764223aca27cd50e86ce2434845caa3b82a889c5d2c489280e8"


def test_the_node_puts_a_new_request_in_the_chat_and_on_the_phone_once(node):
    sql, people = node
    uid = sql("SELECT id FROM sn_config.users WHERE email = 'admin' OR actor_id = 'admin' ORDER BY id LIMIT 1")
    tenant = people["owner"].tenant_id
    desk = sql(f"INSERT INTO sn_core.desks (tenant_id, owner_user_id, title, metadata) VALUES "
               f"({tenant}, {uid}, 'Quill', '{{\"agent\": \"quill\"}}') RETURNING id").splitlines()[0]
    sql(f"INSERT INTO sn_config.user_channels (id, tenant_id, user_id, channel_slug, address, enabled) "
        f"VALUES (990001, {tenant}, {uid}, 'telegram', '555', true)")
    # the asking agent and its own Telegram bot: the notice comes from it
    sql(f"INSERT INTO sn_config.agents (slug, title, tenant_id) SELECT 'quill', 'Quill', {tenant} "
        "WHERE NOT EXISTS (SELECT 1 FROM sn_config.agents WHERE slug = 'quill')")
    sql("INSERT INTO sn_config.agent_channels (agent_id, channel_id, instance_ref) "
        "SELECT a.id, c.id, 'penny_test_bot' FROM sn_config.agents a, sn_config.channels c "
        "WHERE a.slug = 'quill' AND c.slug = 'telegram' ON CONFLICT DO NOTHING")
    rid = str(uuid.uuid4())
    out = _form_request(rid)
    assert out["announced"]["card"] and out["announced"]["notice"] == ["telegram"]
    card = sql(f"SELECT content FROM sn_core.messages WHERE recipient = 'desk:{desk}' ORDER BY id DESC LIMIT 1")
    assert rid in card and card.startswith("```sn-object")
    assert sql(f"SELECT provenance_chain->>'answered_by' FROM sn_core.messages WHERE recipient = 'desk:{desk}' "
               "ORDER BY id DESC LIMIT 1") == "quill"
    notice = sql("SELECT content FROM sn_core.messages WHERE channel_type = 'telegram' AND recipient = '555' "
                 "ORDER BY id DESC LIMIT 1")
    assert "Reply to @maria?" in notice
    assert sql("SELECT sender || ' ' || (metadata->>'agent') FROM sn_core.messages WHERE channel_type = 'telegram' "
               "AND recipient = '555' ORDER BY id DESC LIMIT 1") == "penny_test_bot quill"
    # the next pass repeats nothing
    assert "announced" not in _form_request(rid)
    assert int(sql(f"SELECT count(*) FROM sn_core.messages WHERE content LIKE '%{rid}%'")) == 1
    # nobody is woken: the card is addressed to the chat, not to the agent
    assert int(sql(f"SELECT count(*) FROM sn_core.messages WHERE recipient = 'quill' AND content LIKE '%{rid}%'")) == 0
