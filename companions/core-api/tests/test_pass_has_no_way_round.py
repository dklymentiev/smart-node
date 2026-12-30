"""Ways round the pass of a turn that the review before 1.16.0 found."""

from __future__ import annotations

import psycopg2
import pytest

from test_chat_pass import _read, _turn_of
from test_conversations_do_not_mix import MIA, asked, cafe  # noqa: F401
from test_trust_and_strangers import _q, as_, desk, person, quiet, sql  # noqa: F401

NODE_WIDE = ["project_state", "project-state", "work_now", "node_summary", "mail"]


def _tool(sql, name, band=None):
    cols, vals = ("name, kind, title, band", f"{_q(name)}, 'api', 't', {_q(band)}") if band else \
                 ("name, kind, title", f"{_q(name)}, 'api', 't'")
    sql(f"DELETE FROM sn_core.tools WHERE name = {_q(name)}")
    sql(f"INSERT INTO sn_core.tools ({cols}) VALUES ({vals})")


def _offered(sql, trust):
    return set(sql(f"SELECT string_agg(name, ',') FROM sn_core.turn_tools({_q(trust)})").split(","))


def test_a_tool_that_reads_the_whole_node_is_offered_to_no_guest_and_no_user(sql):
    for name in NODE_WIDE:
        _tool(sql, name)
    for trust in ("minimal", "standard"):
        assert not _offered(sql, trust) & set(NODE_WIDE)
    assert set(NODE_WIDE) <= _offered(sql, "full")


def test_the_band_an_administrator_chose_is_kept(sql):
    _tool(sql, "doci_purge", "admin")
    _tool(sql, "doci_look")
    _tool(sql, "something_new")
    bands = "SELECT band FROM sn_core.tools WHERE name = "
    assert [sql(bands + _q(n)) for n in ("doci_purge", "doci_look", "something_new")] == ["admin", "guest", "admin"]


def test_a_turn_lists_and_cancels_the_reminders_of_its_chat_only(sql, as_, asked):
    import auth
    from fastapi import FastAPI
    from fastapi.testclient import TestClient
    from disposable_pg import signed_in
    from routes import reminders
    g, other = asked[0], asked[1]
    for x in (g, other):
        sql("INSERT INTO sn_core.reminders (agent_slug, desk_id, text, due_at, created_by, owner_user_id) "
            f"VALUES ({_q(MIA)}, {_q(x['desk'][5:])}, {_q('call ' + x['word'])}, now() + interval '1 day', {_q(MIA)}, 1)")
    ids = {x["word"]: sql(f"SELECT id FROM sn_core.reminders WHERE text = {_q('call ' + x['word'])}") for x in (g, other)}
    app = FastAPI()
    app.include_router(reminders.router)
    mia = TestClient(signed_in(app, lambda: sql.people["other"]))
    h = {"X-SN-Turn-Trust": "standard", "X-SN-Turn-Conversation": g["desk"]}
    assert [r["text"] for r in mia.get("/api/reminders", headers=h).json()["reminders"]] == ["call " + g["word"]]
    assert mia.delete(f"/api/reminders/{ids[other['word']]}", headers=h).status_code == 404
    assert mia.delete(f"/api/reminders/{ids[g['word']]}", headers=h).status_code == 200
    made = mia.post("/api/reminders", headers=h, json={"text": "again", "in_minutes": 5, "desk_id": g["desk"][5:]})
    assert made.status_code == 201, made.text
    assert mia.get("/api/reminders").json()["reminders"], "without a turn the node sees them all"


def test_a_slug_used_again_after_archiving_is_claimed(sql):
    sql("INSERT INTO sn_config.agents (tenant_id, slug, title, capability, archived_at) "
        "SELECT min(id), 'again', 'A', '', now() FROM sn_config.tenants; "
        "INSERT INTO sn_config.agents (tenant_id, slug, title, capability) "
        "SELECT min(id), 'again', 'A', '' FROM sn_config.tenants")
    assert sql("SELECT sn_core.claim_agent('again', 'desk:1', 'r1', 60)") == "t"
    assert sql("SELECT sn_core.claim_agent('again', 'desk:2', 'r2', 60)") == "f", "one at a time is still the rule"


def test_the_pass_reads_a_conversation_by_its_index(sql, asked):
    from db import cursor
    with _turn_of(asked[0]), cursor() as cur:
        cur.execute("SET LOCAL enable_seqscan = off")
        cur.execute("EXPLAIN SELECT id FROM sn_core.messages")
        plan = " ".join(r["QUERY PLAN"] for r in cur.fetchall())
    assert "messages_conversation_idx" in plan, plan


@pytest.mark.parametrize("query", [
    "SELECT 1 FROM sn_config.secrets", "SELECT 1 FROM sn_config.secret_versions", "SELECT 1 FROM sn_config.guest_keys",
    "UPDATE sn_core.actor_roles SET role = 'admin'", "UPDATE sn_config.users SET role = 'admin'",
    "INSERT INTO sn_config.role_permissions (role, permission) VALUES ('guest', 'x')"])
def test_a_held_turn_has_no_keys_and_gives_no_rights(asked, query):
    from db import cursor
    with _turn_of(asked[0]), pytest.raises(psycopg2.errors.InsufficientPrivilege), cursor() as cur:
        cur.execute(query)


@pytest.mark.parametrize("trust", ["full", None])
def test_a_chat_that_is_not_there_holds_the_turn(asked, trust):
    gone = {"desk": "desk:00000000-0000-0000-0000-000000000000"}
    for g in (gone, {"desk": "desk:" + asked[0]["desk"][5:].upper()}):
        with _turn_of(g, trust=trust):
            assert _read("SELECT id FROM sn_core.messages") == []


def test_what_one_turn_collected_is_not_given_to_another(sql, monkeypatch):
    """The 30-second cache of project state: a held turn does not get an administrator's copy."""
    from fastapi import FastAPI
    from fastapi.testclient import TestClient
    from disposable_pg import signed_in
    from routes import project_state as route
    made = []
    monkeypatch.setattr(route.collector, "collect", lambda *a: made.append(1) or {"project": {"n": len(made)}})
    monkeypatch.setattr(route.agent_day_lib, "collect", lambda *a: made.append(1) or {"n": len(made)})
    app = FastAPI()
    app.include_router(route.router)
    c = TestClient(signed_in(app, lambda: sql.people["admin"]))
    held = {"X-SN-Turn-Trust": "minimal", "X-SN-Turn-Conversation": "desk:x"}
    for path in ("collect?slug=cache-test&since=2026-01-01&until=2026-01-02", "agent-day?hours=3"):
        url = f"{route.router.prefix}/{path}"
        first, again, other = c.get(url), c.get(url), c.get(url, headers=held)
        assert first.status_code == 200, first.text
        assert first.json() == again.json() != other.json()
