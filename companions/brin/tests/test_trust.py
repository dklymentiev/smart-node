"""brin gives a turn the trust of whoever asked: it asks core-api for
that turn's tools, says whose turn it is on every call, and puts nothing from other
conversations into the prompt of anybody but an administrator."""
import asyncio
import sys
from pathlib import Path

import pytest

BRIN = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(BRIN))

from core import catalog_tools, trust  # noqa: E402
from services import ledger_service as ledger  # noqa: E402


def test_levels():
    assert [trust.level(v) for v in (None, "full", "trusted", "minimal", "owner", "")] == \
        ["full", "full", "trusted", "minimal", "minimal", "minimal"]
    assert trust.level(None, default="minimal") == "minimal"
    assert [trust.sees_all(v) for v in ("full", "trusted", "standard", "minimal", None)] == \
        [True, True, False, False, False]
    assert [trust.conversation_of(v) for v in ("desk:1", "runner-mia-7-1", "", None)] == ["desk:1", None, None, None]


def test_the_lists_of_tools_are_not_in_code():
    for path in ("core/trust.py", "../gateway/backends/cli_claude.py"):
        src = (BRIN / path).read_text()
        assert "_ADMIN_SERVERS" not in src and "_MACHINE_SERVERS" not in src and "lxc_node_provision" not in src


class _Resp:
    status_code, text = 200, "{}"

    def __init__(self, body):
        self.body = body

    def raise_for_status(self):
        pass

    def json(self):
        return self.body


def test_the_turns_tools_and_calls_carry_its_trust(monkeypatch):
    seen = []

    class Client:
        def __init__(self, **kw):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, *a):
            pass

        async def get(self, url, params=None, **kw):
            if url.endswith("/mcp/servers"):
                return _Resp({"servers": []})
            seen.append(params)
            return _Resp({"tools": [{"name": "messages_search", "kind": "api", "endpoint": "http://t",
                                     "integration_slug": "core-api", "http_path": "/api/messages/search"}]})

        async def request(self, method, url, headers=None, **kw):
            seen.append(headers)
            return _Resp({})
    monkeypatch.setattr(catalog_tools.httpx, "AsyncClient", Client)
    monkeypatch.setenv("SN_SERVICE_AUTH_SECRET", "x")
    monkeypatch.setattr(catalog_tools, "SERVICE_SECRET", "x")
    monkeypatch.setattr(catalog_tools, "_is_core_api", lambda row: True)
    ct = asyncio.run(catalog_tools.CatalogTools.load("mia", core_api="http://t", trust="minimal",
                                                     conversation="desk:42"))
    asyncio.run(ct.dispatch("messages_search", {"q": "word"}))
    assert seen[0] == {"trust": "minimal"}
    assert (seen[1]["X-SN-Turn-Trust"], seen[1]["X-SN-Turn-Conversation"]) == ("minimal", "desk:42")
    assert "not granted" in asyncio.run(ct.dispatch("bash", {"command": "id"}))
    # a wake names itself, not a conversation
    wake = asyncio.run(catalog_tools.CatalogTools.load("mia", core_api="http://t", trust="minimal",
                                                       conversation="runner-mia-9-1"))
    asyncio.run(wake.dispatch("messages_search", {"q": "word"}))
    assert seen[-1]["X-SN-Turn-Wake"] == "runner-mia-9-1" and "X-SN-Turn-Conversation" not in seen[-1]


@pytest.fixture
def sections(monkeypatch):
    """Every block's source answers with its own word."""
    async def last(slug):
        return None

    async def tools(slug):
        return [{"name": "TOOLWORD", "ts": None, "state": "DONE", "detail": ""}]

    async def mail(slug, trust="minimal"):
        return {"conversation": [{"id": 1, "sender": "x", "content": "MAILWORD"}], "new_message_ids": [1]}

    async def activity(slug):
        return [{"ts": None, "what": "message.sent", "who": "", "where": "", "preview": "ACTIVITYWORD"}]

    async def day(slug):
        return {"done": [{"id": 5, "title": "DAYWORD"}]}

    async def person(identity, slug, **kw):
        return {"display_name": "P", "messages": [{"direction": "inbound", "content": "PERSONWORD"}]}

    async def earlier(slug, conversation):
        return {"messages": [{"direction": "inbound", "content": "EARLIERWORD"}]}
    for name, fn in (("fetch_last_activity", last), ("fetch_tool_calls", tools), ("fetch_internal_mail", mail),
                     ("fetch_recent_activity", activity), ("fetch_day_card", day), ("fetch_person_history", person),
                     ("fetch_earlier_chats", earlier)):
        monkeypatch.setattr(ledger, name, fn)

    def words(**kw):
        text = asyncio.run(ledger.build_ledger_sections("mia", "someone", **kw))
        assert "[time]" in text
        return {w for w in ("TOOLWORD", "MAILWORD", "ACTIVITYWORD", "DAYWORD", "PERSONWORD", "EARLIERWORD") if w in text}
    return words


def test_only_an_administrators_turn_is_given_the_agents_other_work(sections):
    everything = {"TOOLWORD", "MAILWORD", "ACTIVITYWORD", "DAYWORD", "PERSONWORD"}
    assert sections(trust="full") == sections(trust="trusted") == everything
    assert sections(trust="standard") == {"PERSONWORD"}     # their own words, proved theirs
    assert sections(trust="known") == {"PERSONWORD"}        # a contact without an account too
    assert sections(trust="minimal") == set()               # a name anybody can write
    assert sections() == set()                              # a caller that does not say


def test_a_guest_in_a_chat_of_their_own_brings_their_earlier_chats(sections):
    assert sections(trust="minimal", thread="desk:1", thread_channel="web-chat") == {"EARLIERWORD"}
    assert sections(trust="minimal", thread="700123", thread_channel="telegram") == set()
    assert "EARLIERWORD" not in sections(trust="standard", thread="desk:1", thread_channel="web-chat")


def test_an_unproved_sender_is_not_introduced_and_memory_is_not_searched():
    src = (BRIN / "core/executor.py").read_text()
    assert 'if principal and trust != "minimal":' in src
    assert src.count("self.memory_service and sees_all(trust)") == 2 == src.count('mem_cfg.mode == "auto-inject"')


def test_a_call_administers_nothing(monkeypatch):
    src = (BRIN / "main.py").read_text()
    assert 'return "trusted" if trust == "full" else trust' in src


def test_the_messaging_tool_says_whose_request_it_serves():
    src = (BRIN / "mcp_messaging.py").read_text()
    assert 'os.environ.get("SN_MESSAGE_ORIGIN_TRUST") or "minimal"' in src and "X-SN-Turn-Conversation" in src


def test_a_guest_refused_by_the_agent_gets_no_turn(monkeypatch):
    """core-api answers admitted: false; the turn must end there, not run at minimal."""
    import ast, asyncio, logging, sys, types
    from core.trust import level
    from fastapi import HTTPException
    tree = ast.parse((BRIN / "main.py").read_text())
    assert any(isinstance(n, ast.ImportFrom) and n.module == "fastapi" and "HTTPException" in {a.name for a in n.names}
               for n in tree.body)
    answer = {}

    class Client:
        def __init__(self, **kw): pass
        async def __aenter__(self): return self
        async def __aexit__(self, *a): return False
        async def put(self, *a, **kw):
            return types.SimpleNamespace(raise_for_status=lambda: None, json=lambda: answer)
    monkeypatch.setitem(sys.modules, "httpx", types.SimpleNamespace(AsyncClient=Client))
    ns = {"HTTPException": HTTPException, "TLS": None, "trust_level": level, "logger": logging.getLogger("t"),
          "_CORE_API_URL": "http://x", "_service_headers": dict}
    fn = next(n for n in tree.body if getattr(n, "name", "") == "_desk_ensure")
    exec(compile(ast.Module([fn], []), "main", "exec"), ns)

    def ask():
        return asyncio.run(ns["_desk_ensure"]("d", "john", "guest"))
    answer.update(trust="standard")
    assert ask() == "standard"
    answer.clear(); answer.update(admitted=False)
    with pytest.raises(HTTPException) as e:
        ask()
    assert e.value.status_code == 403


def test_announcements_are_in_every_turn_whoever_it_is_with(monkeypatch, caplog):
    class Client:
        body, asked = {"announcements": [{"name": "milk", "body": "MILKWORD"}]}, []

        def __init__(self, **kw): pass
        async def __aenter__(self): return self
        async def __aexit__(self, *a): return False

        async def get(self, url, params=None, headers=None, **kw):
            if not url.endswith("/api/announcements"):
                raise RuntimeError("not this test")
            self.asked.append((headers["Remote-User"], params["public"]))
            return _Resp(self.body)
    monkeypatch.setattr(ledger.httpx, "AsyncClient", Client)
    caplog.set_level("INFO")
    for level in trust.LEVELS:
        for thread in (None, "desk:1"):
            text = asyncio.run(ledger.build_ledger_sections("mia", None, thread=thread, trust=level))
            assert "[announcements]" in text and "- MILKWORD" in text, level
    assert Client.asked == [("mia", level == "minimal") for level in trust.LEVELS for _ in range(2)]      # a guest's turn asks for the public ones only
    assert "shown to mia: milk" in caplog.text and "MILKWORD" not in caplog.text
    Client.body = {"announcements": []}
    assert "[announcements]" not in asyncio.run(ledger.build_ledger_sections("mia", None))
