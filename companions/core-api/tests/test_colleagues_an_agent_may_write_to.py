"""Whom an agent may begin to write to inside the node: the contacts granted to it on the
channel "internal", the same catalogue and grants as for people outside.

In a rehearsal 5% of the letters went round the chain of command: sellers wrote to the
owner and to themselves. The rule stood in the instruction only.
"""
from __future__ import annotations

import dataclasses

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from test_trust_and_strangers import _q, sql  # noqa: F401

MIA, NORA, FRANK = "permother", "permadmin", "permuser"


@pytest.fixture
def node(sql, tmp_path, monkeypatch):
    for name in ("SN_AGENTS_ROOT", "SN_AGENT_TEMPLATE"):
        monkeypatch.setenv(name, str(tmp_path))
    import auth
    from routes import agents, contacts, messages
    sql(f"INSERT INTO sn_config.agents (tenant_id, slug, title, capability) SELECT min(id), {_q(FRANK)}, 'Frank', '' "
        f"FROM sn_config.tenants WHERE NOT EXISTS (SELECT 1 FROM sn_config.agents WHERE slug = {_q(FRANK)})")

    def client(name, **changed):
        app = FastAPI()
        for r in (agents.router, contacts.router, contacts.agent_contacts_router, messages.router):
            app.include_router(r)
        app.dependency_overrides[auth.get_principal] = lambda: dataclasses.replace(sql.people[name], **changed)
        return TestClient(app)
    yield client
    sql("DELETE FROM sn_config.agent_contacts; DELETE FROM sn_config.contacts WHERE kind = 'agent'")


def _write(node, who, to, **changed):
    return node(who, **changed).post("/api/messages/send", json={"to": to, "body": "A word?"})


def _allow(node, slug, colleague):
    c = node("owner").post("/api/contacts", json={"display_name": colleague.title(), "kind": "agent",
                                                  "channels": [{"channel": "internal", "handle": colleague}]})
    assert c.status_code == 201, c.text
    done = node("owner").put(f"/api/agents/{slug}/contacts/{c.json()['contact']['id']}", json={"channels": ["internal"]})
    assert done.status_code == 200, done.text
    return c.json()["contact"]["id"]


def test_nobody_set_anything_up_and_every_colleague_can_be_written_to(node):
    assert [_write(node, "other", to).status_code for to in (NORA, FRANK, MIA)] == [200, 200, 200]


def test_with_a_colleague_granted_only_that_one_and_nothing_is_sent_to_the_others(node, sql):
    _allow(node, MIA, NORA)
    assert _write(node, "other", NORA).status_code == 200
    before = sql("SELECT count(*) FROM sn_core.messages")
    for to in (FRANK, MIA):                                     # to itself neither
        no = _write(node, "other", to)
        assert no.status_code == 403 and f"you may write to {NORA}, not to {to}" in no.json()["detail"], no.text
    assert sql("SELECT count(*) FROM sn_core.messages") == before
    assert _write(node, "admin", FRANK).status_code == 200      # the others are as free as before
    assert _write(node, "owner", MIA).status_code == 200


def test_who_was_asked_may_answer_whoever_asked(node, sql):
    _allow(node, MIA, NORA)
    asked = node("user").post("/api/messages/send", json={"to": MIA, "body": "How many cups?", "origin": {"channel": "internal", "conversation": "desk:x"}})
    assert asked.status_code == 200, asked.text
    r = node("other").post("/api/messages/reply", json={"to_message_id": asked.json()["id"], "body": "Six."})
    assert r.status_code == 200, r.text                         # by the number of the question
    no = _write(node, "other", FRANK)                           # a letter of its own needs the contact
    assert no.status_code == 403 and "inbox_reply" in no.json()["detail"], no.text



def test_a_contact_switched_off_closes_and_does_not_open_all(node, sql):
    cid = _allow(node, MIA, NORA)
    assert node("owner").patch(f"/api/contacts/{cid}", json={"enabled": False}).status_code == 200
    no = _write(node, "other", NORA)
    assert no.status_code == 403 and "you may write to nobody" in no.json()["detail"]


def test_the_voice_line_still_hands_work_to_its_own_agent(node):
    _allow(node, MIA, NORA)
    assert _write(node, "other", MIA, acting_service="voice").status_code == 200


def test_internal_mail_is_no_channel_to_bind(node):
    got = [c["channel_slug"] for c in node("owner").get(f"/api/agents/{MIA}/channels").json()["channels"]]
    assert "email" in got and "internal" not in got


@pytest.mark.parametrize("how", ["archived", "narrowed to nothing", "handle removed"])
def test_the_last_colleague_taken_away_closes_and_does_not_open_all(node, how):
    cid = _allow(node, MIA, NORA)
    owner = node("owner")
    if how == "archived":
        done = owner.delete(f"/api/contacts/{cid}")
    elif how == "narrowed to nothing":
        done = owner.put(f"/api/agents/{MIA}/contacts/{cid}", json={"channels": []})
    else:
        ch = next(c for c in owner.get("/api/contacts").json()["contacts"] if c["id"] == cid)["channels"][0]["id"]
        done = owner.delete(f"/api/contacts/{cid}/channels/{ch}")
    assert done.status_code == 200, done.text
    assert [_write(node, "other", to).status_code for to in (NORA, FRANK)] == [403, 403]
    left = owner.get(f"/api/agents/{MIA}/contacts").json()["contacts"]
    assert [(c["id"], c["archived"]) for c in left] == [(cid, how == "archived")], "what closes the agent can be seen"


def test_a_customer_narrowed_to_nothing_says_nothing_about_colleagues(node):
    owner = node("owner")
    c = owner.post("/api/contacts", json={"display_name": "Ann", "kind": "customer",
                                          "channels": [{"channel": "email", "handle": "ann@example.com"}]})
    assert c.status_code == 201, c.text
    cid = c.json()["contact"]["id"]
    assert owner.put(f"/api/agents/{MIA}/contacts/{cid}", json={"channels": []}).status_code == 200
    assert _write(node, "other", FRANK).status_code == 200
    assert owner.delete(f"/api/contacts/{cid}").status_code == 200
