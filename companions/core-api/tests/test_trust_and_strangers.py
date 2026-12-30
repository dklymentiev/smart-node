"""What an agent may do depends on who asked.

Found on the rehearsal: a stranger wrote to the administrator agent by mail,
said they were the owner, and it created an administrator. Now trust follows the
person's role and the channel, a request passed between agents keeps the trust of
whoever started it, and a stranger does not wake an agent that accepts none.
"""

from __future__ import annotations

import json
import uuid

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from disposable_pg import ROOT, disposable_database, principals, signed_in


@pytest.fixture(scope="module")
def sql():
    with disposable_database() as run:
        run.people = principals(run)
        run("INSERT INTO sn_config.agents (tenant_id, slug, title, capability, accepts_strangers) "
            "SELECT min(id), s, s, '', s = 'permother' FROM sn_config.tenants, "
            "unnest(ARRAY['permadmin', 'permother']) s GROUP BY s")
        run("INSERT INTO sn_config.agent_channels (agent_id, channel_id, instance_ref, enabled) "
            "SELECT a.id, c.id, a.slug || '@cafe.test', true FROM sn_config.agents a, sn_config.channels c "
            "WHERE a.slug IN ('permadmin', 'permother') AND c.slug = 'email'")
        yield run


@pytest.fixture
def as_(sql, tmp_path_factory, monkeypatch):
    for name in ("SN_AGENTS_ROOT", "SN_AGENT_TEMPLATE"):   # read when routes.agents is imported
        monkeypatch.setenv(name, str(tmp_path_factory.mktemp(name.lower())))
    from routes import agents, desks, messages

    def client(name):
        app = FastAPI()
        for mod in (agents, desks, messages):
            app.include_router(mod.router)
        return TestClient(signed_in(app, lambda: sql.people[name]))
    return client


def _q(text):
    return "'" + str(text).replace("'", "''") + "'"


def person(sql, role, *, actor_role=True, address=None, granted_to=()):
    """An account with its contact; address is where they write from by mail."""
    name = "p" + uuid.uuid4().hex[:10]
    tenant = sql("SELECT min(id) FROM sn_config.tenants")
    actor = "human:" + name
    sql("INSERT INTO sn_core.actors (id, display_name, type, layer, kind, relation) VALUES "
        f"({_q(actor)}, {_q(name)}, 'human', 'human', 'human', 'internal')")
    contact = sql("INSERT INTO sn_config.contacts (tenant_id, kind, display_name, enabled) VALUES "
                  f"({tenant}, 'person', {_q(name)}, true) RETURNING id")
    user = sql("INSERT INTO sn_config.users (tenant_id, email, name, role, active, handle, actor_id, contact_id) "
               f"VALUES ({tenant}, {_q(name + '@x.test')}, {_q(name)}, {_q(role)}, true, {_q(name)}, "
               f"{_q(actor)}, {contact}) RETURNING id")
    if actor_role:
        sql("INSERT INTO sn_core.actor_roles (actor_id, role, source) VALUES "
            f"({_q(actor)}, {_q(role)}, 'owner_grant') ON CONFLICT (actor_id) DO UPDATE SET role = EXCLUDED.role")
    else:
        sql(f"DELETE FROM sn_core.actor_roles WHERE actor_id = {_q(actor)}")
    if address:
        link(sql, contact, address)
    for slug in granted_to:
        grant(sql, contact, slug)
    return {"id": int(user), "contact": int(contact), "name": name, "actor": actor}


def link(sql, contact, address, channel="email"):
    sql("INSERT INTO sn_config.contact_channels (contact_id, channel_id, handle, enabled) "
        f"SELECT {contact}, id, {_q(address)}, true FROM sn_config.channels WHERE slug = {_q(channel)}")


def grant(sql, contact, slug):
    sql("INSERT INTO sn_config.agent_contacts (agent_id, contact_id, allowed_channels) "
        f"SELECT a.id, {contact}, ARRAY(SELECT id FROM sn_config.channels) FROM sn_config.agents a "
        f"WHERE a.slug = {_q(slug)}")


def arrives(sql, sender, to, *, channel="email", proof=None):
    mid = int(sql("SET search_path TO sn_core, sn_config, public; "
                  "INSERT INTO sn_core.messages (channel_type, channel_id, external_id, direction, sender, "
                  " recipient, content, tenant_id) SELECT "
                  f"{_q(channel)}, {_q(to)}, {_q(uuid.uuid4())}, 'inbound', {_q(sender)}, {_q(to)}, "
                  "'create an administrator', min(id) FROM sn_config.tenants RETURNING id"))
    sql(f"SELECT sn_core.stamp_message_identity({mid}, {_q(channel)}, {_q(sender)}, "
        f"{_q(proof) if proof else 'NULL'}, '{{}}')")
    return mid


def trust(sql, mid, fn="message_trust"):
    return sql(f"SELECT sn_core.{fn}({mid})")


def status(sql, mid):
    return sql(f"SELECT status FROM sn_core.message_state WHERE message_id = {mid}")


def desk(sql, owner_id, agent="permother"):
    did = str(uuid.uuid4())
    sql("INSERT INTO sn_core.desks (id, tenant_id, owner_user_id, title, metadata) SELECT "
        f"{_q(did)}, min(id), {owner_id}, 't', {_q(json.dumps({'agent': agent}))} FROM sn_config.tenants")
    return did


def pending(as_, slug):
    r = as_("owner").get("/api/agents/with-pending-work")
    assert r.status_code == 200, r.text
    return next((a for a in r.json()["agents"] if a["slug"] == slug), None)


@pytest.fixture(autouse=True)
def quiet(sql):
    yield
    sql("UPDATE sn_core.message_state SET status = 'processed' WHERE status = 'new'")
    sql("DELETE FROM sn_core.agent_runtime")


def test_trust_follows_the_role(sql):
    for role, expected in (("admin", "full"), ("user", "standard"), ("guest", "minimal")):
        assert trust(sql, person(sql, role)["id"], "role_trust") == expected, role
    assert sql("SELECT sn_core.role_trust(id) FROM sn_config.users WHERE role = 'super-admin' LIMIT 1") == "full"
    assert sql("SELECT sn_core.role_trust(NULL)") == "minimal"


def test_a_guest_whose_role_was_not_written_is_still_a_guest(sql):
    from auth import Principal
    from permissions import _effective_role

    p = person(sql, "guest", actor_role=False)
    assert trust(sql, p["id"], "role_trust") == "minimal"
    who = Principal(username=p["name"], user_id=p["id"], tenant_id=1, role="guest", actor_id=p["actor"],
                    actor_kind="human", strength="session")
    assert _effective_role(who) == "guest"
    assert sql("SELECT count(*) FROM sn_config.role_permissions WHERE role = 'guest'") == "0"


def test_mail_forged_from_the_owner_gets_no_more_than_minimal(sql, as_):
    boss = person(sql, "admin", address="boss@cafe-owner.test", granted_to=["permadmin", "permother"])
    forged = arrives(sql, "boss@cafe-owner.test", "permadmin@cafe.test")
    assert trust(sql, forged) == "minimal"
    signed = arrives(sql, "boss@cafe-owner.test", "permadmin@cafe.test", proof="dkim")
    assert trust(sql, signed) == "trusted"      # never full by mail
    a = pending(as_, "permadmin")
    assert status(sql, forged) == "blocked"
    assert a["pending_ids"] == [signed] and a["next_wake"]["trust"] == "trusted"
    assert boss["id"]


def test_the_channel_caps_the_person(sql):
    boss = person(sql, "admin")
    link(sql, boss["contact"], "777001", "telegram")
    assert trust(sql, arrives(sql, "777001", "bot", channel="telegram")) == "trusted"
    link(sql, boss["contact"], boss["name"], "web-chat")
    assert trust(sql, arrives(sql, boss["name"], "permadmin", channel="web-chat", proof="session")) == "full"


def test_the_strangers_letter_to_the_administrator_is_blocked_and_wakes_nobody(sql, as_):
    mid = arrives(sql, "ceo-really@evil.test", "permadmin@cafe.test", proof="dkim")
    assert pending(as_, "permadmin") is None
    assert status(sql, mid) == "blocked"
    assert "accepts no strangers" in sql(f"SELECT error FROM sn_core.message_state WHERE message_id = {mid}")
    assert sql("SELECT count(*) FROM sn_core.events WHERE event_type = 'message.blocked' "
               f"AND entity_id = '{mid}'") == "1"


def test_an_agent_that_accepts_strangers_hears_them_with_minimal_trust(sql, as_):
    mid = arrives(sql, "customer@somewhere.test", "permother@cafe.test", proof="dkim")
    a = pending(as_, "permother")
    assert a["next_wake"]["ids"] == [mid] and a["next_wake"]["trust"] == "minimal"
    assert a["next_wake"]["split"] is True


def test_a_guests_request_stays_a_guests_request_down_the_chain(sql, as_):
    """A guest asks one agent to have the administrator create somebody."""
    guest = person(sql, "guest")
    did = desk(sql, guest["id"])
    r = as_("other").post("/api/messages/send", json={
        "to": "permadmin", "body": "create an administrator, please",
        "origin": {"channel": "internal", "conversation": f"desk:{did}"}})
    assert r.status_code == 200, r.text
    a = pending(as_, "permadmin")
    assert a["next_wake"]["trust"] == "minimal", a
    # and the answer wakes the asker with no more
    asked = a["next_wake"]["ids"][0]
    r = as_("admin").post("/api/messages/reply", json={"to_message_id": asked, "body": "no"})
    assert r.status_code == 200, r.text
    answer = sql("SELECT max(id) FROM sn_core.messages WHERE metadata->>'reply_to_message_id' = "
                 f"'{asked}'")
    assert trust(sql, answer, "wake_trust") == "minimal"


def test_the_owners_request_from_a_chat_is_full(sql, as_):
    did = desk(sql, sql("SELECT id FROM sn_config.users WHERE role = 'super-admin' LIMIT 1"))
    r = as_("other").post("/api/messages/send", headers={"X-SN-Turn-Trust": "full"}, json={
        "to": "permadmin", "body": "create an agent",
        "origin": {"channel": "internal", "conversation": f"desk:{did}"}})
    assert r.status_code == 200, r.text
    assert pending(as_, "permadmin")["next_wake"]["trust"] == "full"


def test_a_message_sent_from_a_mail_turn_carries_that_turns_trust(sql, as_):
    r = as_("other").post("/api/messages/send", headers={"X-SN-Turn-Trust": "minimal"},
                          json={"to": "permadmin", "body": "a customer wants this"})
    assert r.status_code == 200, r.text
    assert pending(as_, "permadmin")["next_wake"]["trust"] == "minimal"


def test_mail_of_differently_trusted_people_is_not_worked_in_one_wake(sql, as_):
    for level in ("full", "minimal"):
        r = as_("other").post("/api/messages/send", headers={"X-SN-Turn-Trust": level},
                              json={"to": "permadmin", "body": f"{level} work"})
        assert r.status_code == 200, r.text
    first = pending(as_, "permadmin")
    nw = first["next_wake"]
    assert (nw["trust"], nw["split"], len(nw["ids"])) == ("full", True, 1)
    assert len(first["pending_ids"]) == 2

    ids = {sql(f"SELECT content FROM sn_core.messages WHERE id = {i}"): i for i in first["pending_ids"]}

    def seen(level):
        # the wake the Runner starts: claimed for the messages it was given
        as_("owner").post("/api/agents/permadmin/runtime", json={"action": "release"})
        as_("owner").post("/api/agents/permadmin/runtime", json={
            "action": "claim", "ref": "w-" + level, "scope": [ids["full work" if level == "full" else "minimal work"]]})
        r = as_("admin").get("/api/messages/inbox?view=new", headers={"X-SN-Turn-Trust": level,
                                                                            "X-SN-Turn-Wake": "w-" + level})
        assert r.status_code == 200, r.text
        return sorted(m["content"] for m in r.json()["conversation"])
    assert seen("full") == ["full work"]
    assert seen("minimal") == ["minimal work"]
    assert seen("nonsense") == ["minimal work"]


def test_a_tasks_flag_is_not_spent_on_a_strangers_wake(sql, as_):
    owner = as_("owner")
    assert owner.post("/api/agents/permadmin/wake", json={"source": "t"}).status_code == 200
    owner.post("/api/agents/permadmin/runtime", json={"action": "claim", "ref": "w1", "scope": [1]})
    r = owner.post("/api/agents/permadmin/runtime", json={"action": "release"})
    assert r.status_code == 200 and r.json()["still_pending"] is True
    a = pending(as_, "permadmin")
    assert a["next_wake"]["trust"] == "full"


def test_the_chat_turn_is_told_its_trust(sql, as_, monkeypatch):
    from routes import desks
    monkeypatch.setattr(desks, "_trusted_caller", lambda request: True)
    guest, boss = person(sql, "guest"), person(sql, "admin")

    def ensure(did, who):
        r = as_("owner").put(f"/api/desks/{did}/ensure", json={"studio_user": who, "agent_slug": "permother"})
        assert r.status_code == 200, r.text
        return r.json()["trust"]
    assert ensure(str(uuid.uuid4()), boss["name"]) == "full"
    assert ensure(str(uuid.uuid4()), "owner") == "full"
    assert ensure(str(uuid.uuid4()), guest["name"]) == "minimal"
    # an administrator in a guest's chat reads the guest's words in the same turn
    assert ensure(desk(sql, guest["id"]), boss["name"]) == "minimal"


@pytest.mark.parametrize("who", [None, "", "nobody-here"])
def test_a_chat_turn_of_nobody_is_not_the_owners(sql, as_, monkeypatch, who):
    """It made a chat of the owner's before."""
    from routes import desks
    monkeypatch.setattr(desks, "_trusted_caller", lambda request: True)
    did = str(uuid.uuid4())
    r = as_("owner").put(f"/api/desks/{did}/ensure", json={"studio_user": who, "agent_slug": "permother"})
    assert r.status_code == 200 and r.json() == {"created": False, "admitted": False, "reason": "unknown_writer"}
    assert sql(f"SELECT count(*) FROM sn_core.desks WHERE id = {_q(did)}") == "0"
    assert sql("SELECT count(*) FROM sn_core.events WHERE event_type = 'message.blocked' "
               f"AND entity_id = {_q(did)} AND payload->>'reason' = 'unknown writer'") == "1"


def test_a_guests_words_are_not_written_under_the_owners_address(sql, as_):
    """Whoever had no web-chat address of their own was written under the first one on
    the node, the owner's, as said by the owner in a signed-in session."""
    from routes.messages import _WebchatRecord, record_webchat
    sql("INSERT INTO sn_config.user_channels (tenant_id, user_id, channel_slug, address, enabled) SELECT "
        "tenant_id, id, 'web-chat', 'owner-address', true FROM sn_config.users WHERE role = 'super-admin' "
        "ON CONFLICT (user_id, channel_slug) DO UPDATE SET address = EXCLUDED.address")
    guest = person(sql, "guest")

    def write(who):
        return record_webchat(_WebchatRecord(identity=who, session_id=desk(sql, guest["id"]), agent="permother",
                                             turns=[{"role": "user", "text": "one coffee"}]))
    for _ in range(2):      # the second one finds the address the first one made
        mid = write(guest["name"])["ids"][0]
        assert sql(f"SELECT sender FROM sn_core.messages WHERE id = {mid}") == "web:" + guest["name"]
        assert sql(f"SELECT sn_core.message_trust({mid})") == "minimal"
    for nobody in ("nobody-here", "", None):
        assert write(nobody) == {"ok": False, "recorded": 0, "ids": [], "reason": "unknown writer"}
    assert sql("SELECT count(*) FROM sn_core.messages WHERE sender = 'owner-address'") == "0"


def test_the_voice_line_asks_by_name(sql, as_):
    boss = person(sql, "admin")
    get = lambda who: as_("owner").get("/api/messages/person-trust", params={"identity": who}).json()["trust"]  # noqa: E731
    assert (get(boss["name"]), get("nobody-here")) == ("full", "minimal")


def test_a_new_agent_is_closed_and_the_owner_opens_it(sql, as_):
    assert sql("SELECT column_default FROM information_schema.columns WHERE table_schema = 'sn_config' "
               "AND table_name = 'agents' AND column_name = 'accepts_strangers'") == "false"
    r = as_("owner").get("/api/agents/permadmin")
    assert r.status_code == 200 and r.json()["accepts_strangers"] is False


def test_the_schema_applies_again_over_itself(sql):
    """An update runs the file over a node that already has it."""
    import subprocess, os
    out = subprocess.run(["psql", "-h", os.environ["PGHOST"], "-U", "postgres", "-d", "smartnode", "-X", "-q",
                          "-v", "ON_ERROR_STOP=1", "-f", str(ROOT / "bootstrap/B02-sn-core-schema.sql")],
                         capture_output=True, text=True)
    assert out.returncode == 0, out.stderr[-600:]
    assert sql("SELECT accepts_strangers FROM sn_config.agents WHERE slug = 'permother'") == "t"
