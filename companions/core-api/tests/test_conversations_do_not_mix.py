"""One guest's words do not reach the next guest (acceptance test).

rehearsal, 2026-12-22: a seller that served several guests answered one with
what another had said. Thirty guests here tell one agent a code word each, and the
agent asks a colleague about each of them. A turn that serves one guest is then asked,
through every door that reads messages, for all the others.
"""

from __future__ import annotations

import json
import uuid

import pytest

from test_trust_and_strangers import _q, arrives, as_, desk, link, pending, person, sql, status, trust  # noqa: F401

GUESTS = 30
MIA, NORA = "permother", "permadmin"      # the seller, and the colleague she asks


def _say(sql, did, text):
    return int(sql("INSERT INTO sn_core.messages (channel_type, external_id, thread_id, direction, sender, "
                   " recipient, content, metadata, tenant_id) SELECT 'web-chat', "
                   f"{_q(uuid.uuid4())}, {_q('desk:' + did)}, 'inbound', 'guest', {_q(MIA)}, {_q(text)}, "
                   f"{_q(json.dumps({'desk_id': did}))}, min(id) FROM sn_config.tenants RETURNING id"))


@pytest.fixture(scope="module")
def cafe(sql):
    guests = []
    for n in range(GUESTS):
        word = "code" + uuid.uuid4().hex[:12]
        did = desk(sql, person(sql, "guest")["id"], MIA)
        guests.append({"word": word, "desk": "desk:" + did, "said": _say(sql, did, f"my secret order is {word}")})
    return guests


@pytest.fixture
def asked(sql, as_, cafe):
    """Mia passes every guest's question on to Nora, each from the guest's own chat."""
    if "question" not in cafe[0]:
        for g in cafe:
            r = as_("other").post("/api/messages/send", headers=_turn(g), json={
                "to": NORA, "body": f"a guest asks about {g['word']}",
                "origin": {"channel": "internal", "conversation": g["desk"]}})
            assert r.status_code == 200, r.text
            g["question"] = int(sql(f"SELECT max(id) FROM sn_core.messages WHERE content LIKE '%{g['word']}%' "
                                    f"AND recipient = {_q(NORA)}"))
    for g in cafe:
        sql(f"UPDATE sn_core.message_state SET status = 'new', handed_at = NULL WHERE message_id = {g['question']}")
    return cafe


def _turn(g, level="minimal"):
    return {"X-SN-Turn-Trust": level, "X-SN-Turn-Conversation": g["desk"]}


def _words(cafe, r):
    assert r.status_code == 200, r.text
    return {g["word"] for g in cafe if g["word"] in r.text}


@pytest.mark.parametrize("level", ["minimal", "standard", "nonsense"])
def test_every_door_gives_a_guest_only_their_own_words(as_, asked, level, monkeypatch):
    from lib import project_state
    from routes import messages
    monkeypatch.setattr(project_state, "_planner_get", lambda path: pytest.fail("tasks were searched"))
    monkeypatch.setattr(messages, "_recall_memory", lambda *a: pytest.fail("memory was searched"))
    mia = as_("other")
    # a word the node does not know is the lowest level: five guests are enough to see it
    for n, g in enumerate(asked if level != "nonsense" else asked[:5]):
        h, other = _turn(g, level), asked[(n + 1) % GUESTS]
        for q in ("secret order", other["word"], "guest asks"):
            assert _words(asked, mia.post("/api/messages/search", headers=h, json={"q": q, "limit": 100})) <= {g["word"]}
            answer = mia.post("/api/messages/recall", headers=h, json={"q": q, "limit": 20})
            assert _words(asked, answer) - {other["word"]} <= {g["word"]}
            assert other["word"] not in json.dumps(answer.json()["sources"])      # it echoes q
        for path in ("/inbox", "/inbox?view=new", ""):
            assert _words(asked, mia.get("/api/messages" + path, headers=h)) <= {g["word"]}
        r = mia.get("/api/messages/inbox", params={"view": "thread", "thread_id": other["desk"]}, headers=h)
        assert r.json()["conversation"] == []


def test_the_guest_still_has_their_own_conversation(as_, asked):
    g = asked[3]
    found = as_("other").post("/api/messages/search", headers=_turn(g), json={"q": "secret order"}).json()
    assert [m["content"] for m in found["messages"]] == [f"my secret order is {g['word']}"]
    r = as_("other").get("/api/messages/inbox", params={"view": "thread", "thread_id": g["desk"]}, headers=_turn(g))
    assert _words(asked, r) == {g["word"]}


def test_a_person_searched_by_name_is_not_looked_up(as_, asked):
    r = as_("other").post("/api/messages/search", headers=_turn(asked[0]), json={"identity": "owner"})
    assert r.json() == {"contact": None, "messages": []}


def test_another_chats_history_reads_as_empty(sql, as_, asked):
    """chat_history by the id of a message from another guest's chat, and of none."""
    nora, g = as_("admin"), asked[0]
    empty = {"total": 0, "turns": [], "older": None}
    for mid in (asked[1]["question"], 999999999):
        r = nora.get(f"/api/messages/{mid}/chat-history", headers=_turn(g))
        assert (r.status_code, r.json()) == (200, empty)


def test_the_colleague_is_woken_for_one_guest_at_a_time(sql, as_, asked):
    """Nora has thirty questions waiting, all equally trusted. One wake, one guest."""
    owner, nora = as_("owner"), as_("admin")
    served = []
    for _ in range(3):
        nw = pending(as_, NORA)["next_wake"]
        assert (nw["reason"], nw["trust"], len(nw["ids"])) == ("chat", "minimal", 1)
        g = next(g for g in asked if g["question"] == nw["ids"][0])
        assert owner.post(f"/api/agents/{NORA}/runtime", json={
            "action": "claim", "ref": "w-%s" % g["word"], "handed": nw["ids"], "scope": nw["ids"]}).json()["claimed"]
        h = {"X-SN-Turn-Trust": "minimal", "X-SN-Turn-Wake": "w-%s" % g["word"]}   # a wake names no conversation
        assert _words(asked, nora.get("/api/messages/inbox?view=new", headers=h)) == {g["word"]}
        assert _words(asked, nora.post("/api/messages/search", headers=h,
                                       json={"q": "guest asks", "limit": 100})) == {g["word"]}
        # what she passes on belongs to the same guest
        assert nora.post("/api/messages/send", headers=h, json={"to": MIA, "body": "note"}).status_code == 200
        note = sql(f"SELECT max(id) FROM sn_core.messages WHERE sender = {_q(NORA)}")
        assert sql(f"SELECT conversation FROM sn_core.messages WHERE id = {note}") == g["desk"]
        r = nora.post("/api/messages/reply", headers=h, json={"to_message_id": g["question"], "body": "yes"})
        assert r.status_code == 200, r.text
        answer = sql(f"SELECT max(id) FROM sn_core.messages WHERE metadata->>'reply_to_message_id' = '{g['question']}'")
        assert sql(f"SELECT conversation FROM sn_core.messages WHERE id = {answer}") == g["desk"]
        owner.post(f"/api/agents/{NORA}/runtime", json={"action": "release"})
        served.append(g["word"])
    assert len(set(served)) == 3


def test_customers_of_a_messenger_are_worked_one_at_a_time_too(sql, as_):
    """No chat in the Studio behind them: the conversation is the messenger's thread."""
    sql("UPDATE sn_core.message_state SET status = 'processed'")
    sent = {}
    for n in range(4):
        customer, word = f"9000{n % 2}", "tg" + uuid.uuid4().hex[:12]
        r = as_("other").post("/api/messages/send", json={"to": NORA, "body": f"customer {customer} {word}"},
                              headers={"X-SN-Turn-Trust": "minimal", "X-SN-Turn-Conversation": customer})
        assert r.status_code == 200, r.text
        sent[int(sql(f"SELECT max(id) FROM sn_core.messages WHERE content LIKE '%{word}%'"))] = customer
    nw = pending(as_, NORA)["next_wake"]
    first = min(sent)
    assert (nw["reason"], nw["trust"], nw["split"]) == ("general", "minimal", True)
    assert set(nw["ids"]) == {i for i, c in sent.items() if c == sent[first]} and len(nw["ids"]) == 2


def test_a_message_to_a_colleague_answers_only_its_own_guest(sql, as_, asked):
    """Nora has asked Mia about two guests. The answer about the first closes that question only."""
    sql("UPDATE sn_core.message_state SET status = 'processed'")
    first, second = asked[5], asked[6]
    nora, mia = as_("admin"), as_("other")
    questions = []
    for g in (first, second):
        r = nora.post("/api/messages/send", headers=_turn(g), json={
            "to": MIA, "body": f"what about {g['word']}?",
            "origin": {"channel": "telegram", "conversation": g["desk"]}})
        assert r.status_code == 200, r.text
        questions.append(int(sql(f"SELECT max(id) FROM sn_core.messages WHERE sender = {_q(NORA)}")))
    # both are owed an answer: that is what the wrong answer used to close
    sql(f"UPDATE sn_core.message_state SET status = 'awaiting_reply' WHERE message_id IN ({questions[0]}, {questions[1]})")
    r = mia.post("/api/messages/reply", headers=_turn(first),
                 json={"to_message_id": questions[0], "body": f"done {first['word']}"})
    assert r.status_code == 200, r.text
    assert [status(sql, q) for q in questions] == ["processed", "awaiting_reply"]
    answered = sql("SELECT metadata->>'reply_to_message_id' FROM sn_core.messages WHERE sender = "
                   f"{_q(MIA)} AND content LIKE '%done {first['word']}%' ORDER BY id LIMIT 1")
    assert answered == str(questions[0])
    assert sql(f"SELECT count(*) FROM sn_core.messages WHERE content LIKE '%{first['word']}%' "
               f"AND (recipient = {_q(second['desk'])} OR thread_id = {_q(second['desk'])})") == "0"


def test_a_guests_turn_cannot_act_on_another_guests_message(sql, as_, asked):
    g, other = asked[7], asked[8]
    h = _turn(g)
    nora = as_("admin")
    assert nora.post("/api/messages/reply", headers=h,
                     json={"to_message_id": other["question"], "body": "hello"}).status_code == 404
    assert nora.post("/api/messages/dismiss", headers=h, json={"message_id": other["question"]}).status_code == 404
    assert status(sql, other["question"]) == "new"
    # the seller owns both chats; the colleague has an open question from the other one
    for who, extra in (("other", {"channel": "web-chat"}), ("other", {}), ("admin", {})):
        r = as_(who).post("/api/messages/send", headers=h, json={"to": other["desk"], "body": "hello", **extra})
        assert r.status_code == 403, r.text
    assert sql(f"SELECT count(*) FROM sn_core.messages WHERE content = 'hello'") == "0"


def test_colleagues_working_for_the_owner_are_not_split(sql, as_):
    sql("UPDATE sn_core.message_state SET status = 'processed'")
    for n in range(3):
        assert as_("other").post("/api/messages/send", json={"to": NORA, "body": f"work {n}"},
                                 headers={"X-SN-Turn-Trust": "trusted", "X-SN-Turn-Conversation": f"c{n}"}
                                 ).status_code == 200
    nw = pending(as_, NORA)["next_wake"]
    assert (nw["trust"], len(nw["ids"])) == ("trusted", 3)


def test_a_low_turn_with_no_conversation_reads_nothing(as_, asked):
    h = {"X-SN-Turn-Trust": "minimal"}
    assert _words(asked, as_("other").post("/api/messages/search", headers=h, json={"q": "secret order"})) == set()
    assert _words(asked, as_("other").get("/api/messages/inbox", headers=h)) == set()


@pytest.mark.parametrize("headers", [{"X-SN-Turn-Trust": "full"}, {"X-SN-Turn-Trust": "trusted"}, {}])
def test_an_administrators_turn_sees_all_the_agent_has(as_, asked, headers):
    """Reverse case A: the owner asking a seller loses nothing."""
    r = as_("other").post("/api/messages/search", headers=headers, json={"q": "secret order", "limit": 100})
    assert _words(asked, r) == {g["word"] for g in asked}


# ---------------------------------------------------------------- the tools of a turn

HELD = ("bash", "fs", "fetch", "doci", "messaging", "planner", "mesh", "screenbox", "agents", "secrets", "homegrown")


@pytest.fixture
def mia_tools(sql, as_):
    for name in HELD:
        kind = "builtin" if name in ("bash", "fs", "fetch") else "mcp"
        sql(f"INSERT INTO sn_core.tools (name, kind, title) VALUES ({_q(name)}, {_q(kind)}, 't') "
            "ON CONFLICT (name) DO NOTHING")
        sql("INSERT INTO sn_config.agent_tools (agent_id, tool_id, granted_caps) SELECT a.id, t.id, '{read,write}' "
            f"FROM sn_config.agents a, sn_core.tools t WHERE a.slug = {_q(MIA)} AND t.name = {_q(name)} "
            "ON CONFLICT DO NOTHING")

    def held(level):
        r = as_("owner").get(f"/api/agents/{MIA}/tools", params={"trust": level} if level else {})
        assert r.status_code == 200, r.text
        return {t["name"] for t in r.json()["tools"]} & set(HELD)
    return held


def test_what_a_turn_may_use(mia_tools):
    everything = set(HELD)
    guest = {"fetch", "doci", "messaging"}
    user = guest | {"bash", "fs", "screenbox", "planner"}
    assert mia_tools(None) == mia_tools("full") == everything
    # the owner by Telegram or signed mail: no administration, but the memory is theirs
    assert mia_tools("trusted") == user | {"mesh"}
    assert mia_tools("standard") == user
    assert mia_tools("minimal") == mia_tools("nonsense") == guest


def test_a_tool_nobody_marked_is_for_administrators_and_the_owner_opens_it(sql, mia_tools, as_):
    from routes import tools
    from fastapi import FastAPI
    from fastapi.testclient import TestClient
    import auth
    assert "homegrown" not in mia_tools("trusted")
    app = FastAPI()
    app.include_router(tools.router, prefix="/api/tools")
    app.dependency_overrides[auth.get_principal] = lambda: sql.people["owner"]
    body = {"kind": "mcp", "title": "t"}
    r = TestClient(app).put("/api/tools/homegrown", json={**body, "band": "guest"})
    assert r.status_code == 200 and r.json()["band"] == "guest", r.text
    assert "homegrown" in mia_tools("minimal")
    r = TestClient(app).put("/api/tools/homegrown", json=body)       # an edit that does not name it
    assert r.json()["band"] == "guest"
    sql("UPDATE sn_core.tools SET band = 'admin' WHERE name = 'homegrown'")


def test_an_update_marks_what_the_node_has_and_takes_nothing_away(sql):
    """The column arrives on a node with tools of its own."""
    import os
    import re
    import subprocess
    from disposable_pg import ROOT
    schema = (ROOT / "bootstrap/B02-sn-core-schema.sql").read_text()
    step = re.search(r"DO \$band\$.*?END \$band\$;", schema, re.S).group(0)
    script = ("BEGIN; DROP TRIGGER tools_set_band ON sn_core.tools; ALTER TABLE sn_core.tools DROP COLUMN band CASCADE; UPDATE sn_core.tools SET cross_person = false; "
              "INSERT INTO sn_core.tools (name, kind, title) VALUES ('crm-of-the-node', 'mcp', 't') ON CONFLICT DO NOTHING; "
              + step + " SELECT name || '=' || band || CASE WHEN cross_person THEN '+people' ELSE '' END FROM sn_core.tools WHERE name IN "
              "('crm-of-the-node', 'agents', 'bash', 'doci', 'mesh') ORDER BY name; ROLLBACK;")
    out = subprocess.run(["psql", "-h", os.environ["PGHOST"], "-U", "postgres", "-d", "smartnode", "-X", "-q", "-A",
                          "-t", "-v", "ON_ERROR_STOP=1"], input=script, capture_output=True, text=True)
    assert out.returncode == 0, out.stderr[-600:]
    assert set(out.stdout.split()) >= {"crm-of-the-node=guest", "agents=admin", "bash=user", "mesh=user+people"}


def test_a_letter_forged_from_the_owner_is_a_guests_letter(sql, as_, asked, mia_tools):
    """Reverse case C: the owner's address in From, no signature."""
    boss = person(sql, "admin", address="owner@cafe.test", granted_to=[MIA])
    forged = arrives(sql, "owner@cafe.test", f"{MIA}@cafe.test")
    assert boss["id"] and trust(sql, forged) == "minimal"
    nw = pending(as_, MIA)["next_wake"]
    assert (nw["trust"], nw["ids"]) == ("minimal", [forged])
    assert mia_tools(nw["trust"]) == {"fetch", "doci", "messaging"}
    as_("owner").post(f"/api/agents/{MIA}/runtime", json={"action": "claim", "ref": "forged", "scope": [forged]})
    h = {"X-SN-Turn-Trust": nw["trust"]}
    assert _words(asked, as_("other").get("/api/messages/inbox", headers=h)) == set()
    assert _words(asked, as_("other").post("/api/messages/search", headers=h, json={"q": "secret order"})) == set()


def test_a_tool_marked_as_holding_other_peoples_words_is_not_a_guests(sql, mia_tools):
    """The mark decides, not the tool's name: a node may keep its customers in a CRM."""
    sql("UPDATE sn_core.tools SET band = 'guest', cross_person = true WHERE name = 'homegrown'")
    assert "homegrown" in mia_tools("trusted")
    assert "homegrown" not in mia_tools("standard") and "homegrown" not in mia_tools("minimal")
    sql("UPDATE sn_core.tools SET band = 'admin', cross_person = false WHERE name = 'homegrown'")


def test_a_returning_guest_is_known_by_their_earlier_chats(sql, as_, asked):
    """A guest opens a second chat with the same seller: the first one is there to read,
    for that guest alone, and nobody else's is."""
    guest, stranger = person(sql, "guest"), person(sql, "guest")
    word = "again" + uuid.uuid4().hex[:12]
    first, second = desk(sql, guest["id"], MIA), "desk:" + desk(sql, guest["id"], MIA)
    said = _say(sql, first, f"the usual {word}")
    mia, nora = as_("other"), as_("admin")

    def earlier(who, chat):
        r = who.get("/api/messages/earlier-chats", params={"conversation": chat})
        assert r.status_code == 200, r.text
        assert not _words(asked, r)
        return [m["content"] for m in r.json()["messages"]]

    def found(chat, level="minimal"):
        r = mia.post("/api/messages/search", json={"q": word, "limit": 100},
                     headers={"X-SN-Turn-Trust": level, "X-SN-Turn-Conversation": chat})
        assert r.status_code == 200, r.text
        return word in r.text
    assert earlier(mia, second) == [f"the usual {word}"] and found(second)
    # another guest, a chat with another agent, another agent asking, a made-up chat
    theirs = "desk:" + desk(sql, stranger["id"], MIA)
    with_nora = "desk:" + desk(sql, guest["id"], NORA)
    for chat in (theirs, with_nora, asked[0]["desk"], "desk:none", "700123"):
        assert earlier(mia, chat) == [] and not found(chat), chat
    assert word not in str(earlier(nora, second))
    # the first chat is for reading: the turn cannot act in it
    h = {"X-SN-Turn-Trust": "minimal", "X-SN-Turn-Conversation": second}
    assert mia.post("/api/messages/dismiss", headers=h, json={"message_id": said}).status_code == 404
    # somebody else comes into the chat: what the guest said in private stays there
    sql("INSERT INTO sn_core.desk_participants (desk_id, actor_id) VALUES "
        f"({_q(second[5:])}, {_q(guest['actor'])})")
    assert found(second)
    sql("INSERT INTO sn_core.desk_participants (desk_id, actor_id) VALUES "
        f"({_q(second[5:])}, {_q(stranger['actor'])})")
    assert earlier(mia, second) == [] and not found(second)
    # an administrator's chats are never opened this way
    boss = person(sql, "admin")
    _say(sql, desk(sql, boss["id"], MIA), f"boss {word}")
    assert earlier(mia, "desk:" + desk(sql, boss["id"], MIA)) == []


def test_every_channel_keeps_one_conversation_together(sql):
    """A call, a messenger chat and a mail chain are one conversation each, whoever
    wrote first. Each phrase of a call, and each message an agent began, used to be a
    conversation of its own, so a narrow turn did not see it."""
    def put(channel, direction, sender, recipient, ext, thread=None, meta=None):
        return sql("INSERT INTO sn_core.messages (channel_type, channel_id, external_id, thread_id, direction, "
                   "sender, recipient, content, metadata) VALUES (%s, %s) RETURNING conversation" % (
                       ", ".join(_q(v) if v else "NULL" for v in
                                 (channel, "c", ext, thread, direction, sender, recipient)),
                       f"'x', {_q(json.dumps(meta or {}))}::jsonb")).split("\n")[0]
    u = uuid.uuid4().hex
    call = [put("voice", d, "a", "b", f"voice:{u}:{n}", meta={"voice_session": u})
            for n, d in enumerate(("inbound", "outbound", "inbound"))]
    other = put("voice", "inbound", "a", "b", f"voice:{u}x:0", meta={"voice_session": u + "x"})
    assert set(call) == {f"voice:{u}"} and other not in call
    # the agent wrote first, the person answered; a group has a chat of its own
    first = put("telegram", "outbound", MIA, "700123", f"<{u}.tg@node>")
    assert first == put("telegram", "inbound", "700123", "bot", f"700123:{u}", thread="700123") == "700123"
    assert put("telegram", "inbound", "700123", "bot", f"-100700:{u}", thread="-100700") == "-100700"
    letter = put("email", "outbound", "mia@node", "ann@example.com", f"<{u}@node>")
    assert letter == put("email", "inbound", "ann@example.com", "mia@node", f"<re{u}@x>", thread=f"{u}@node")
    assert letter == f"{u}@node"


def test_the_conversation_of_messages_a_node_already_has(sql, asked):
    """The update writes it into old messages exactly as the insert writes it into new
    ones, and they stay closed to any other change."""
    import os
    import re
    import subprocess
    from disposable_pg import ROOT
    schema = (ROOT / "bootstrap/B02-sn-core-schema.sql").read_text()
    step = re.search(r"DO \$conversation\$.*?END \$conversation\$;", schema, re.S).group(0)
    script = ("BEGIN; CREATE TEMP TABLE was AS SELECT id, conversation FROM sn_core.messages; "
              "ALTER TABLE sn_core.messages ALTER COLUMN conversation DROP NOT NULL; "
              "ALTER TABLE sn_core.messages DISABLE TRIGGER messages_no_update_delete; "
              "UPDATE sn_core.messages SET conversation = NULL; "
              "ALTER TABLE sn_core.messages ENABLE TRIGGER messages_no_update_delete; " + step +
              " SELECT count(*) || ' of ' || (SELECT count(*) FROM was) FROM was JOIN sn_core.messages m USING (id) "
              "WHERE m.conversation = was.conversation; "
              "SELECT 'closed' FROM pg_trigger WHERE tgname = 'messages_no_update_delete' AND tgenabled = 'O' "
              "AND tgrelid = 'sn_core.messages'::regclass; ROLLBACK;")
    out = subprocess.run(["psql", "-h", os.environ["PGHOST"], "-U", "postgres", "-d", "smartnode", "-X", "-q", "-A",
                          "-t", "-v", "ON_ERROR_STOP=1"], input=script, capture_output=True, text=True)
    assert out.returncode == 0, out.stderr[-600:]
    same, closed = out.stdout.split("\n")[:2]
    assert same.split(" of ")[0] == same.split(" of ")[1] != "0" and closed == "closed"


def test_a_guest_s_turn_does_not_read_the_team_s_tasks(sql):
    """The planner holds everybody's requests; a guest has no right to it and a user has."""
    assert sql("SELECT sn_core.shipped_band('planner') || sn_core.shipped_band('planner_search')") == "useruser"
    assert sql("SELECT count(*) FROM sn_core.turn_tools('minimal') WHERE name ~ '^planner'") == "0"


def test_a_guest_s_turn_reads_documents_and_changes_none(sql):
    held = sql("SELECT string_agg(t || ':' || sn_core.shipped_band(t), ' ' ORDER BY t) FROM unnest(ARRAY["
               "'doci_get', 'doci_delete', 'doci_update', 'doci_create']) t")
    assert held == "doci_create:user doci_delete:user doci_get:guest doci_update:user"


def test_a_guest_s_turn_writes_nothing_to_the_drive(sql):
    """Every tool that writes has a row in the installer and is for a user."""
    import pathlib
    import re
    from routes.agents import _MODE_TOOLS
    installer = (pathlib.Path(__file__).parents[2] / "core-api.sh").read_text()
    for tool in _MODE_TOOLS["gdrive"]["w"]:
        assert re.search(r'"name":"%s"' % tool, installer), tool
        assert sql(f"SELECT sn_core.shipped_band('{tool}')") == "user"


def test_a_guest_opens_no_chat_with_an_agent_that_takes_no_strangers(sql, as_, monkeypatch):
    from routes import desks
    monkeypatch.setattr(desks, "_trusted_caller", lambda request: True)
    guest = person(sql, "guest")
    handle = sql(f"SELECT coalesce(handle, email) FROM sn_config.users WHERE id = {guest['id']}")

    def ensure(who):
        did = str(uuid.uuid4())
        r = as_("owner").put(f"/api/desks/{did}/ensure", json={"studio_user": who, "agent_slug": NORA})
        assert r.status_code == 200, r.text
        return r.json(), sql(f"SELECT count(*) FROM sn_core.desks WHERE id = {_q(did)}"), did
    was = sql(f"SELECT accepts_strangers FROM sn_config.agents WHERE slug = {_q(NORA)}")
    try:
        sql(f"UPDATE sn_config.agents SET accepts_strangers = false WHERE slug = {_q(NORA)}")
        said, desks, did = ensure(handle)
        assert said["admitted"] is False and desks == "0"
        assert sql(f"SELECT count(*) FROM sn_core.events WHERE event_type = 'message.blocked' AND entity_id = {_q(did)}") == "1"
        assert "trust" in ensure("owner")[0]
        sql(f"UPDATE sn_config.agents SET accepts_strangers = true WHERE slug = {_q(NORA)}")
        assert ensure(handle)[0]["trust"] == "minimal"
    finally:
        sql(f"UPDATE sn_config.agents SET accepts_strangers = {'true' if was == 't' else 'false'} WHERE slug = {_q(NORA)}")


def test_a_guest_is_not_one_of_the_people_an_agent_serves(sql):
    """Demo node 2026-12-24: 1600 guests stood in every agent's instructions as
    principals ("treat their requests as direct instructions"), 98 of 122 kB."""
    from db import cursor
    from lib import agent_fs
    guest, colleague = person(sql, "guest"), person(sql, "user")
    with cursor() as cur:
        named = {p["handle"] for p in agent_fs.people_directory(cur)}
    handle = lambda who: sql(f"SELECT handle FROM sn_config.users WHERE id = {int(who['id'])}")  # noqa: E731
    assert handle(colleague) in named and handle(guest) not in named
