"""Announcements and urgent letters: a fact true for every conversation, and a letter that must not queue."""
from __future__ import annotations

from datetime import datetime, timedelta, timezone

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from test_parallel_wakes import MIA, NORA, _letters, _several, _start, _wakes, as_, clean  # noqa: F401
from test_trust_and_strangers import _q, desk, pending, person, quiet, sql  # noqa: F401


@pytest.fixture
def board(sql, monkeypatch):
    monkeypatch.setenv("SN_PROXY_AUTH_SECRET", "proof")
    import auth
    from routes import announcements

    def client(name):
        app = FastAPI()
        app.include_router(announcements.router)
        app.dependency_overrides[auth.get_principal] = lambda: sql.people[name]
        return TestClient(app)
    yield client
    sql("DELETE FROM sn_core.announcements")


def _seen(board, name):
    return [n["body"] for n in board(name).get("/api/announcements").json()["announcements"]]


def test_an_announcement_is_seen_by_those_it_names_until_it_is_taken_down(board, sql):
    put = board("owner").put("/api/announcements/milk", json={"agents": [MIA], "body": "No  milk\ntoday."})
    assert put.status_code == 200 and put.json()["changed"] and put.json()["visibility"] == "internal", put.text
    assert _seen(board, "other") == ["No milk today."] and _seen(board, "admin") == []
    again = board("owner").put("/api/announcements/milk", json={"agents": [MIA], "body": "No milk today."})
    assert not again.json()["changed"]                          # the same words again are no event
    board("owner").put("/api/announcements/milk", json={"agents": [MIA, NORA], "body": "Milk at noon."})
    assert _seen(board, "other") == _seen(board, "admin") == _seen(board, "owner") == ["Milk at noon."]
    assert board("owner").delete("/api/announcements/milk").json()["changed"]
    assert _seen(board, "other") == [] and not board("owner").delete("/api/announcements/milk").json()["changed"]
    assert sql("SELECT string_agg(event_type, ',' ORDER BY id) FROM sn_core.events WHERE entity_type = 'announcement'") == \
        "announcement.put_up,announcement.put_up,announcement.taken_down"


def test_an_announcement_for_all_is_seen_by_every_agent(board):
    assert board("owner").put("/api/announcements/mail", json={"agents": "all", "body": "Mail is down."}).status_code == 200
    assert _seen(board, "other") == _seen(board, "admin") == ["Mail is down."]
    assert board("owner").get("/api/announcements").json()["announcements"][0]["agents"] == "all"
    assert not board("owner").put("/api/announcements/mail", json={"agents": "all", "body": "Mail is down."}).json()["changed"]
    for wrong in (None, "everybody"):                          # nobody is addressed by mistake
        assert board("owner").put("/api/announcements/x", json={"agents": wrong, "body": "x"}).status_code == 422
    assert board("owner").put("/api/announcements/x", json={"body": "x"}).status_code == 422


def test_an_agent_with_the_role_of_an_administrator_gets_only_its_own(board, sql):
    """Everything there is would come into its turns as if meant for it."""
    from dataclasses import replace
    board("owner").put("/api/announcements/milk", json={"agents": [MIA], "body": "No milk."})
    sql.people["agent-admin"] = replace(sql.people["admin"], role="admin", actor_kind="agent")
    sql.people["human-admin"] = replace(sql.people["agent-admin"], actor_kind="human")
    assert _seen(board, "agent-admin") == [] and _seen(board, "human-admin") == ["No milk."]


def test_an_internal_announcement_is_left_out_where_a_guest_may_learn_it(board):
    def put(**more):
        return board("owner").put("/api/announcements/cost", json={"agents": [MIA], "body": "Beans cost more.", **more})
    public = lambda: [a["name"] for a in board("other").get("/api/announcements?public=true").json()["announcements"]]
    assert put().status_code == 200 and _seen(board, "other") == ["Beans cost more."] and public() == []
    assert put(visibility="public").json()["changed"] and public() == ["cost"]
    assert put(visibility="secret").status_code == 422


def test_an_announcement_ends_by_itself(board, sql):
    soon = (datetime.now(timezone.utc) + timedelta(minutes=5)).isoformat()
    assert board("owner").put("/api/announcements/sale", json={"agents": [MIA], "body": "Sale.", "until": soon}).status_code == 200
    assert _seen(board, "other") == ["Sale."]
    sql("UPDATE sn_core.announcements SET until = now() - interval '1 second'")
    assert _seen(board, "other") == []
    for until in ("2020-01-01T00:00:00Z", "2099-01-01T00:00:00"):       # in the past; without a time zone
        assert board("owner").put("/api/announcements/sale", json={"agents": [MIA], "body": "x", "until": until}).status_code == 400


def test_fifty_at_most_and_what_has_ended_makes_room(board, sql):
    def put(name):
        return board("owner").put("/api/announcements/" + name, json={"agents": [MIA], "body": "x"}).status_code
    assert {put(f"n{i}") for i in range(50)} == {200}
    assert put("one-more") == 409 and put("n7") == 200           # the same name again is a change, not one more
    sql("UPDATE sn_core.announcements SET until = now() - interval '1 second' WHERE name = 'n3'")
    assert put("one-more") == 200
    assert sql("SELECT count(*) FROM sn_core.announcements WHERE name = 'n3'") == "0"


def test_an_agent_puts_up_nothing_and_a_wrong_name_is_refused(board):
    for who in ("other", "admin"):
        assert board(who).put("/api/announcements/x", json={"agents": [MIA], "body": "x"}).status_code == 403
        assert board(who).delete("/api/announcements/x").status_code == 403
    assert board("owner").put("/api/announcements/x", json={"agents": [MIA, "nobody-here"], "body": "x"}).status_code == 404
    for body in ({"agents": [], "body": "x"}, {"agents": [MIA], "body": ""}, {"agents": [MIA], "body": "  "}, {"agents": [MIA], "body": "x" * 501}):
        assert board("owner").put("/api/announcements/x", json=body).status_code in (400, 422), body


def _send(as_, trust, **more):
    r = as_("admin").post("/api/messages/send", json={"to": MIA, "body": "hello", **more}, headers={"X-SN-Turn-Trust": trust})
    assert r.status_code == 200, r.text
    return r.json()


def test_only_a_turn_of_an_administrator_marks_a_letter_urgent(as_, sql):
    marked = lambda m: sql(f"SELECT metadata->>'urgent' FROM sn_core.messages WHERE id = {m['id']}") == "true"
    assert marked(_send(as_, "full", urgent=True)) and marked(_send(as_, "trusted", urgent=True))
    assert not marked(_send(as_, "full"))
    for trust in ("minimal", "standard"):
        m = _send(as_, trust, urgent=True)
        assert not marked(m) and "not as urgent" in m["note"]


def _urgent(sql, letter):
    return int(sql("INSERT INTO sn_core.messages (channel_type, external_id, direction, sender, recipient, content, metadata, tenant_id) "
                   "SELECT channel_type, gen_random_uuid()::text, direction, sender, recipient, content, metadata || '{\"urgent\": true}', tenant_id "
                   f"FROM sn_core.messages WHERE id = {letter['id']} RETURNING id"))


@pytest.mark.parametrize("several", (False, True))
def test_an_urgent_letter_about_a_chat_goes_before_older_chats(sql, as_, several):
    if several:
        _several(sql, 2)
    four = _letters(sql, 4)
    mid = _urgent(sql, four[3])
    first = pending(as_, MIA)["next_wake"]
    assert first["urgent"]
    assert mid in first["ids"] and first["desk"] == four[3]["desk"][5:]
    if several:
        assert [w["conversation"] for w in _wakes(as_)] == [four[3]["desk"], four[0]["desk"]]


def test_an_urgent_letter_of_no_chat_goes_before_the_chats_and_takes_only_itself(sql, as_):
    chats = _letters(sql, 3)
    plain, hurry = _send(as_, "full")["id"], _send(as_, "full", urgent=True)["id"]
    nw = pending(as_, MIA)["next_wake"]
    assert nw["urgent"], "the Runner gives it a place first on a full node"
    assert nw["reason"] == "general" and nw["ids"][0] == hurry and not {c["id"] for c in chats} & set(nw["ids"])
    assert nw["split"] and set(nw["ids"]) <= {plain, hurry}


def test_thirty_conversations_at_once_are_allowed(sql, as_):
    _several(sql, 30)
    _letters(sql, 31)
    assert len(_wakes(as_)) == 30
    assert "agents_parallel_wakes_check" in str(pytest.raises(pytest.fail.Exception, _several, sql, 31).value)
