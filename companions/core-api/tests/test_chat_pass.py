"""A turn holds a pass for one conversation, and the database keeps to it.

Which conversation a turn may read was checked in the code of each route: a route that
forgot the check showed one guest's words to the next. Now the node opens the turn with a
pass, and these tests go round the routes' code on purpose: a plain SELECT, INSERT or
UPDATE with no check of its own meets the same wall.
"""

from __future__ import annotations

import uuid

import psycopg2
import pytest

from test_conversations_do_not_mix import MIA, NORA, _say, _words, asked, cafe  # noqa: F401
from test_trust_and_strangers import _q, as_, desk, person, quiet, sql  # noqa: F401


def _turn_of(g, trust="minimal", agent=MIA, wake=None):
    import db
    return db.turn(agent=agent, wake=wake, conversation=g["desk"] if g else None, trust=trust)


def _read(query, *args):
    from db import cursor
    with cursor() as cur:
        cur.execute(query, args)
        return cur.fetchall()


def _seen(cafe):
    text = " ".join(r["content"] for r in _read("SELECT content FROM sn_core.messages WHERE content IS NOT NULL"))
    return {g["word"] for g in cafe if g["word"] in text}


def test_a_plain_select_in_a_guests_turn_finds_only_that_chat(sql, asked):
    g = asked[0]
    with _turn_of(g):
        assert _seen(asked) == {g["word"]}
        assert _read("SELECT id FROM sn_core.messages WHERE id = %s", asked[1]["said"]) == []
        assert [r["id"] for r in _read("SELECT id::text AS id FROM sn_core.desks")] == [g["desk"][5:]]
        assert _read("SELECT 1 FROM sn_core.message_state WHERE message_id = %s", asked[1]["said"]) == []
    assert _seen(asked) == {g["word"] for g in asked}       # the node itself, on the same connection


def test_a_plain_insert_into_another_chat_is_refused(sql, asked):
    from db import cursor
    g, other = asked[0], asked[1]
    line = ("INSERT INTO sn_core.messages (channel_type, external_id, thread_id, direction, sender, recipient, "
            " content, tenant_id) VALUES ('web-chat', %s, %s, 'outbound', %s, 'guest', 'planted', 1)")
    with _turn_of(g):
        with pytest.raises(psycopg2.errors.InsufficientPrivilege), cursor(commit=True) as cur:
            cur.execute("SET LOCAL search_path TO sn_core, sn_config, public")
            cur.execute(line, (str(uuid.uuid4()), other["desk"], MIA))
        with cursor(commit=True) as cur:
            cur.execute("SET LOCAL search_path TO sn_core, sn_config, public")
            cur.execute(line, (str(uuid.uuid4()), g["desk"], MIA))
    assert sql("SELECT string_agg(conversation, ',') FROM sn_core.messages WHERE content = 'planted'") == g["desk"]


def test_a_plain_update_does_not_close_another_chats_message(sql, asked):
    from db import cursor
    other = asked[1]
    with _turn_of(asked[0]), cursor(commit=True) as cur:
        cur.execute("UPDATE sn_core.message_state SET status = 'processed' WHERE message_id = %s", (other["question"],))
        assert cur.rowcount == 0
    assert sql(f"SELECT status FROM sn_core.message_state WHERE message_id = {other['question']}") == "new"


def test_a_file_of_another_chat_is_not_there(sql, asked):
    made = {}
    for g in asked[:2]:
        made[g["desk"]] = sql("INSERT INTO sn_core.message_attachments (desk_id, channel_type, filename, status) VALUES "
                              f"({_q(g['desk'][5:])}, 'web-chat', 'menu.txt', 'approved') RETURNING id")
    with _turn_of(asked[0]):
        assert [str(r["id"]) for r in _read("SELECT id FROM sn_core.message_attachments WHERE filename = 'menu.txt'")
                ] == [made[asked[0]["desk"]]]


@pytest.mark.parametrize("trust", ["full", "trusted", None])
def test_a_guests_chat_is_a_guests_chat_whatever_the_turn_calls_itself(as_, asked, trust):
    """The node decides by whose chat it is; a header cannot widen it."""
    g = asked[2]
    with _turn_of(g, trust):
        assert _seen(asked) == {g["word"]}
    h = {"X-SN-Turn-Conversation": g["desk"], **({"X-SN-Turn-Trust": trust} if trust else {})}
    r = as_("other").post("/api/messages/search", headers=h, json={"q": "secret order", "limit": 100})
    assert _words(asked, r) == {g["word"]}


def test_a_wake_for_a_guests_letter_is_a_guests_turn_whatever_it_calls_itself(sql, as_, asked):
    g = asked[3]
    assert as_("owner").post(f"/api/agents/{NORA}/runtime", json={
        "action": "claim", "ref": "pass-1", "handed": [g["question"]], "scope": [g["question"]]}).json()["claimed"]
    with _turn_of(None, "full", NORA, "pass-1"):
        assert _seen(asked) == {g["word"]}
    with _turn_of(None, "minimal", MIA, "pass-1"):          # somebody else's wake opens nothing
        assert _seen(asked) == set()
    as_("owner").post(f"/api/agents/{NORA}/runtime", json={"action": "release"})
    with _turn_of(None, "minimal", NORA, "pass-1"):          # nor one that is over
        assert _seen(asked) == set()


def test_the_owners_turn_and_the_node_see_everything(sql, asked):
    boss = {"desk": "desk:" + desk(sql, int(sql("SELECT min(id) FROM sn_config.users WHERE role = 'super-admin'")), MIA)}
    everything = {g["word"] for g in asked}
    with _turn_of(boss, "full"):
        assert _seen(asked) == everything
    assert _seen(asked) == everything


def test_the_other_services_of_the_node_are_not_held(sql, asked):
    """The mail service reads the table under a database account of its own."""
    word = asked[4]["word"]
    seen = sql("CREATE ROLE sn_post_test; GRANT USAGE ON SCHEMA sn_core TO sn_post_test; "
               "GRANT SELECT ON sn_core.messages TO sn_post_test; SET ROLE sn_post_test; "
               f"SELECT count(*) > 0 FROM sn_core.messages WHERE content LIKE '%{word}%'; RESET ROLE; "
               "DROP OWNED BY sn_post_test; DROP ROLE sn_post_test")
    assert "t" in seen.split()


def test_no_door_shows_another_guests_words(sql, as_, asked):
    """Every GET of these routers, whether or not its author thought of guests."""
    from routes import desks, messages
    g, other = asked[5], asked[6]
    h = {"X-SN-Turn-Trust": "minimal", "X-SN-Turn-Conversation": g["desk"]}
    mia, tried = as_("other"), 0
    fill = {"desk_id": other["desk"][5:], "message_id": other["question"], "mid": other["said"], "id": other["desk"][5:]}
    params = {"conversation": other["desk"], "identity": "guest", "thread_id": other["desk"], "view": "thread",
              "contact_id": 1, "q": "secret order", "limit": 50}
    for route in [*messages.router.routes, *desks.router.routes]:
        if "GET" not in route.methods or "stream" in route.path:
            continue
        path = route.path
        for name in route.param_convertors:
            path = path.replace("{%s}" % name, str(fill.get(name, other["said"])))
        r = mia.get(path, headers=h, params=params)
        assert {x["word"] for x in asked if x["word"] in r.text} <= {g["word"]}, path
        tried += 1
    assert tried > 10


def test_a_returning_guest_is_still_known(sql, as_):
    """Search in a guest's turn reaches that same guest's earlier chat, and nobody else's."""
    who = person(sql, "guest")["id"]
    first, now, word = desk(sql, who, MIA), desk(sql, who, MIA), "back" + uuid.uuid4().hex[:10]
    _say(sql, first, f"I am allergic to {word}")
    h = {"X-SN-Turn-Trust": "minimal", "X-SN-Turn-Conversation": "desk:" + now}
    r = as_("other").post("/api/messages/search", headers=h, json={"q": f"allergic {word}"})
    assert word in r.text
    assert word not in as_("other").get("/api/messages", headers=h).text


def test_a_letter_of_a_guests_turn_goes_out_and_is_not_a_way_into_a_chat(sql, as_, asked):
    """To a colleague and to a person outside as before; an origin named by hand opens no chat."""
    g, other = asked[7], asked[8]
    h = {"X-SN-Turn-Trust": "minimal", "X-SN-Turn-Conversation": g["desk"]}
    r = as_("other").post("/api/messages/send", headers=h, json={"to": "milk@supplier.test", "body": "ten litres"})
    assert r.status_code == 200, r.text
    r = as_("other").post("/api/messages/send", headers=h, json={"to": NORA, "body": "forged origin", "origin": {
        "channel": "internal", "conversation": other["desk"]}})
    assert r.status_code == 403 and other["desk"] not in r.text
    assert sql("SELECT count(*) FROM sn_core.messages WHERE content = 'forged origin'") == "0"
