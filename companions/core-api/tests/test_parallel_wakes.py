"""One agent, several conversations at once.

A seller with seven guests answered one letter at a time: half of the letters of a
rehearsal were never read (2026-12-24). Now each conversation is a wake of its own. What
must not come with it: a wake that reads or answers another wake's conversation.
"""

from __future__ import annotations

import json
import uuid
from concurrent.futures import ThreadPoolExecutor

import pytest

from test_trust_and_strangers import _q, arrives, as_, desk, pending, person, quiet, sql, status  # noqa: F401

MIA, NORA = "permother", "permadmin"


@pytest.fixture(autouse=True)
def clean(sql):
    yield
    sql("DELETE FROM sn_core.agent_wakes")
    sql("UPDATE sn_config.agents SET parallel_wakes = 1")


def _several(sql, n=5, slug=MIA):
    sql(f"UPDATE sn_config.agents SET parallel_wakes = {n} WHERE slug = {_q(slug)}")


def _letters(sql, n, to=MIA, for_chat=True):
    """n guests, each with a letter from a colleague about that guest's chat; for_chat False:
    a colleague's letter that is of the guest's conversation but not work for the chat."""
    out = []
    for _ in range(n):
        did, word = desk(sql, person(sql, "guest")["id"], to), "code" + uuid.uuid4().hex[:10]
        mid = int(sql("INSERT INTO sn_core.messages (channel_type, external_id, direction, sender, recipient, content, "
                      f" metadata, tenant_id) SELECT 'internal', {_q(uuid.uuid4())}, 'inbound', {_q(NORA)}, {_q(to)}, {_q(word)}, "
                      + _q(json.dumps({**({"origin": {"channel": "internal", "conversation": "desk:" + did}} if for_chat
                                          else {"turn_conversation": "desk:" + did}), "trust": "minimal", "needs_reply": True}))
                      + ", min(id) FROM sn_config.tenants RETURNING id"))
        out.append({"desk": "desk:" + did, "word": word, "id": mid})
    return out


def _runtime(as_, action, slug=MIA, **body):
    r = as_("owner").post(f"/api/agents/{slug}/runtime", json={"action": action, **body})
    assert r.status_code == 200, r.text
    return r.json()


def _wakes(as_, slug=MIA):
    a = pending(as_, slug)
    return [w for w in [a["next_wake"], *a["more_wakes"]] if w] if a else []


def _start(as_, nw, ref=None, slug=MIA):
    ref = ref or "runner-" + uuid.uuid4().hex[:8]
    ok = _runtime(as_, "claim", slug, ref=ref, handed=nw["ids"], scope=nw["ids"], conversation=nw["conversation"],
                  lease_seconds=900)["claimed"]
    return ref if ok else None


def _turn(ref):
    return {"X-SN-Turn-Trust": "minimal", "X-SN-Turn-Wake": ref}


def _state(as_, slug=MIA):
    d = as_("owner").get("/api/agents/state").json()
    return next(a for a in d["agents"] if a["slug"] == slug), d["running"]


def test_five_conversations_are_started_at_once_and_a_sixth_waits(sql, as_):
    _several(sql)
    six = _letters(sql, 6)
    wakes = _wakes(as_)
    assert [w["conversation"] for w in wakes] == [g["desk"] for g in six[:5]]
    refs = [_start(as_, w) for w in wakes]
    assert all(refs)
    row, running = _state(as_)
    assert row["status"] == "busy" and running == 5 and len(row["wakes"]) == 5
    assert _wakes(as_) == []
    _runtime(as_, "release", ref=refs[2], conversation=wakes[2]["conversation"])
    assert [w["conversation"] for w in _wakes(as_)] == [six[5]["desk"]]


def test_with_the_limit_of_one_they_go_one_after_another(sql, as_):
    three = _letters(sql, 3)
    a = pending(as_, MIA)
    assert a["more_wakes"] == [] and a["next_wake"]["conversation"] == three[0]["desk"]
    assert a["next_wake"]["ids"] == [three[0]["id"]]
    assert _runtime(as_, "claim", ref="runner-1", scope=[three[0]["id"]])["claimed"]
    assert pending(as_, MIA) is None
    assert not _runtime(as_, "claim", ref="runner-2", scope=[three[1]["id"]])["claimed"]


def test_one_conversation_is_never_worked_twice_at_once(sql, as_):
    _several(sql)
    g = _letters(sql, 1)[0]
    nw = _wakes(as_)[0]
    with ThreadPoolExecutor(8) as pool:
        got = [r for r in pool.map(lambda _: _start(as_, nw), range(8)) if r]
    assert len(got) == 1
    # a second letter of the same chat waits for the wake that is running
    sql("INSERT INTO sn_core.messages (channel_type, external_id, direction, sender, recipient, content, metadata, tenant_id) "
        f"SELECT channel_type, {_q(uuid.uuid4())}, direction, sender, recipient, 'more', metadata, tenant_id "
        f"FROM sn_core.messages WHERE id = {g['id']}")
    assert _wakes(as_) == []
    _runtime(as_, "release", ref=got[0], conversation=g["desk"])
    assert [w["conversation"] for w in _wakes(as_)] == [g["desk"]]


def test_many_claims_at_the_same_moment_never_pass_the_limit(sql, as_):
    _several(sql, 3)
    guests = _letters(sql, 9)
    with ThreadPoolExecutor(9) as pool:
        got = list(pool.map(lambda g: _start(as_, {"ids": [g["id"]], "conversation": g["desk"]}), guests))
    assert len([r for r in got if r]) == 3


@pytest.fixture
def five(sql, as_):
    _several(sql)
    guests = _letters(sql, 5)
    for g, nw in zip(guests, _wakes(as_)):
        g["ref"] = _start(as_, nw)
    return guests


def test_a_wake_reads_its_own_conversation_and_no_other(five, as_):
    for g in five:
        for r in (as_("other").get("/api/messages/inbox?limit=100", headers=_turn(g["ref"])),
                  as_("other").get("/api/messages?limit=1000", headers=_turn(g["ref"])),
                  as_("other").post("/api/messages/search", headers=_turn(g["ref"]), json={"q": "code"})):
            assert r.status_code == 200, r.text
            assert [x["word"] for x in five if x["word"] in r.text] in ([g["word"]], []), g
        assert g["word"] in as_("other").get("/api/messages/inbox?limit=100", headers=_turn(g["ref"])).text


def test_a_wake_answers_its_own_letter_and_no_other(five, as_, sql):
    first, second = five[0], five[1]
    r = as_("other").post("/api/messages/reply", headers=_turn(first["ref"]),
                          json={"to_message_id": second["id"], "body": "not mine"})
    assert r.status_code in (404, 409), r.text
    r = as_("other").post("/api/messages/dismiss", headers=_turn(first["ref"]), json={"message_id": second["id"]})
    assert r.status_code == 404, r.text
    assert status(sql, second["id"]) != "processed"
    r = as_("other").post("/api/messages/reply", headers=_turn(first["ref"]),
                          json={"to_message_id": first["id"], "body": "mine"})
    assert r.status_code == 200, r.text


@pytest.mark.parametrize("trust", ["trusted", "full"])
def test_a_wake_trusted_more_is_held_to_its_letters_too(five, as_, trust):
    r = as_("other").post("/api/messages/reply", headers={**_turn(five[0]["ref"]), "X-SN-Turn-Trust": trust},
                          json={"to_message_id": five[1]["id"], "body": "not mine"})
    assert r.status_code in (404, 409), r.text


def test_a_turn_that_names_no_wake_or_an_ended_one_reads_nothing(five, as_):
    _runtime(as_, "release", ref=five[0]["ref"], conversation=five[0]["desk"])
    for headers in ({"X-SN-Turn-Trust": "minimal"}, _turn("runner-unknown"), _turn(five[0]["ref"])):
        text = as_("other").get("/api/messages/inbox?limit=100", headers=headers).text
        assert not [g for g in five if g["word"] in text], headers


def test_what_a_wake_sends_belongs_to_its_own_conversation(five, as_, sql):
    r = as_("other").post("/api/messages/send", headers=_turn(five[3]["ref"]), json={"to": NORA, "body": "how much for it"})
    assert r.status_code == 200, r.text
    assert sql("SELECT conversation FROM sn_core.messages WHERE content = 'how much for it' ORDER BY id DESC LIMIT 1") == five[3]["desk"]
    r = as_("other").post("/api/messages/send", headers=_turn(five[3]["ref"]), json={"to": five[0]["desk"], "body": "x"})
    assert r.status_code == 403, r.text


def test_the_end_of_one_wake_leaves_the_others_running(five, as_):
    for left, g in zip((4, 3, 2, 1, 0), five):
        _runtime(as_, "release", ref=g["ref"], conversation=g["desk"])
        row, running = _state(as_)
        assert (running, row["status"]) == (left, "busy" if left else "free")


def test_work_for_the_whole_agent_waits_for_its_conversations_and_they_for_it(five, as_, sql):
    # a task, or a general wake: it reads more than one conversation
    assert not _runtime(as_, "claim", ref="runner-general")["claimed"]
    for g in five:
        _runtime(as_, "release", ref=g["ref"], conversation=g["desk"])
    assert _runtime(as_, "claim", ref="runner-general")["claimed"]
    g = _letters(sql, 1)[0]
    assert _wakes(as_) == []
    assert _start(as_, {"ids": [g["id"]], "conversation": g["desk"]}) is None


def test_steady_letters_do_not_keep_the_node_s_own_work_from_starting(sql, as_):
    _several(sql)
    before = _letters(sql, 1, for_chat=False)
    mail = int(sql("INSERT INTO sn_core.messages (channel_type, external_id, direction, sender, recipient, content, metadata, tenant_id) "
                   f"SELECT 'system', {_q(uuid.uuid4())}, 'inbound', 'node', {_q(MIA)}, 'count the stock', '{{}}', min(id) "
                   "FROM sn_config.tenants RETURNING id"))
    assert sql(f"SELECT sn_core.wake_trust({mail})") == "full"
    _letters(sql, 2, for_chat=False)
    first = _wakes(as_)
    assert [w["ids"] for w in first] == [[before[0]["id"]]]       # what is behind the node's own work waits
    ref = _start(as_, first[0])
    assert _wakes(as_) == []
    _runtime(as_, "release", ref=ref, conversation=first[0]["conversation"])
    sql(f"UPDATE sn_core.message_state SET status = 'processed' WHERE message_id = {before[0]['id']}")
    assert [w["ids"] for w in _wakes(as_)] == [[mail]] and _wakes(as_)[0]["conversation"] == "*"


def test_a_chat_turn_does_not_stop_the_other_conversations(sql, as_):
    _several(sql)
    a, b = _letters(sql, 2)
    assert _runtime(as_, "claim", ref="desk-c", conversation="desk:c", person=True)["claimed"]
    refs = [_start(as_, w) for w in _wakes(as_)]
    assert len(refs) == 2 and all(refs)
    _runtime(as_, "release", ref="desk-c")            # the chat turn ends, the wakes go on
    row, running = _state(as_)
    assert row["status"] == "busy" and running == 2


def test_a_dead_wake_frees_its_own_place_only(five, as_, sql):
    sql(f"UPDATE sn_core.agent_wakes SET lease_until = now() - interval '1 second' WHERE ref = {_q(five[0]['ref'])}")
    assert _state(as_)[1] == 4
    new = _letters(sql, 2)
    assert [w["conversation"] for w in _wakes(as_)] == [new[0]["desk"]]


def test_an_unanswered_letter_is_reminded_while_the_others_go_on(five, as_, sql):
    g = five[0]
    _runtime(as_, "release", ref=g["ref"], conversation=g["desk"])
    assert _wakes(as_) == []                                     # it has just been seen
    sql(f"UPDATE sn_core.message_state SET handed_at = now() - interval '5 minutes' WHERE message_id = {g['id']}")
    assert _wakes(as_) == []                                     # and its wake has just ended
    sql("ALTER TABLE sn_core.agent_wakes DISABLE TRIGGER agent_wakes_touch")
    sql(f"UPDATE sn_core.agent_wakes SET updated_at = now() - interval '5 minutes' WHERE ref = {_q(g['ref'])}")
    sql("ALTER TABLE sn_core.agent_wakes ENABLE TRIGGER agent_wakes_touch")
    assert [w["ids"] for w in _wakes(as_)] == [[g["id"]]]


def test_a_spent_budget_starts_no_more_conversations(five, as_, sql):
    _runtime(as_, "budget_suspend", ref="2099-01-01T00:00:00+00:00", conversation=five[0]["desk"])
    assert _state(as_)[0]["status"] == "busy"
    _runtime(as_, "release", ref=five[0]["ref"], conversation=five[0]["desk"])
    _letters(sql, 1)
    assert _wakes(as_) == []


def test_the_owner_sets_how_many(sql, as_):
    r = as_("owner").put(f"/api/agents/{MIA}", json={"parallel_wakes": 5})
    assert r.status_code == 200, r.text
    assert as_("owner").get(f"/api/agents/{MIA}").json()["parallel_wakes"] == 5
    assert as_("owner").put(f"/api/agents/{MIA}", json={"parallel_wakes": 0}).status_code == 422
