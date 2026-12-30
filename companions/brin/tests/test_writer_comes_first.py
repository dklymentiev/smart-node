"""Who is writing is settled before the message may ask anything of the node.

Seen in the code on 2026-12-24: a chat turn without a name was taken for the owner's, and
`/agent list`, `@specialist`, a workflow's trigger words and the fast answer from the
agent's inbox were all served before, or without, asking who writes.
"""
import asyncio
import os
import sys
from pathlib import Path

import pytest

for name in ("SN_CORE_API_URL", "PLANNER_API_URL", "AI_GATEWAY_URL"):
    os.environ.setdefault(name, "http://127.0.0.1:1")
os.environ.setdefault("SN_SERVICE_AUTH_SECRET", "test")
os.environ.setdefault("BRIN_API_KEY", "test")
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import main  # noqa: E402
from fastapi import HTTPException  # noqa: E402

DESK = "desk:11111111-1111-1111-1111-111111111111"


class Reached(Exception):
    """The message got as far as being routed to an agent."""


@pytest.fixture
def node(monkeypatch):
    """core-api's answer about the writer, and what the turn did."""
    import httpx
    did = {"asked": [], "routed": [], "fast": 0, "says": {"trust": "full"}}

    class Client:
        def __init__(self, **kw):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, *a):
            pass

        async def put(self, url, json=None, **kw):
            did["asked"].append(json)
            return httpx.Response(200, json=did["says"], request=httpx.Request("PUT", url))

    async def nothing(*a, **kw):
        return None

    async def fast(*a, **kw):
        did["fast"] += 1

    async def route(message, context=None, **kw):
        did["routed"].append((message, kw))
        raise Reached()

    monkeypatch.setattr(httpx, "AsyncClient", Client)
    monkeypatch.setattr(main, "_service_headers", lambda: {})
    for name in ("refresh_turn_ceiling", "_desk_turn_begin", "_desk_turn_end", "_desk_event"):
        monkeypatch.setattr(main, name, nothing)
    monkeypatch.setattr(main, "fetch_tail", lambda *a: _value(("", None)))
    monkeypatch.setattr(main, "record_person", lambda *a, **kw: _value((1, [])))
    monkeypatch.setattr(main, "try_fast_path", fast)
    monkeypatch.setattr(main.router, "route", route)
    return did


async def _value(v):
    return v


def say(text, call="send_message", **context):
    req = main.MessageRequest(message=text, agent="mia", channel="web-chat", context={"user_id": DESK, **context})
    return asyncio.run(getattr(main, call)(req))


@pytest.mark.parametrize("call", ["send_message", "send_message_async"])
@pytest.mark.parametrize("context", [{}, {"studio_user": ""}, {"studio_user": "  "}])
def test_a_chat_turn_without_a_writer_is_refused(node, context, call):
    with pytest.raises(HTTPException) as e:
        say("hello", call, **context)
    assert e.value.status_code == 403 and not node["asked"] and not node["routed"]


def test_a_writer_the_node_does_not_know_is_refused(node):
    node["says"] = {"admitted": False, "reason": "unknown_writer"}
    with pytest.raises(HTTPException) as e:
        say("hello", studio_user="nobody-here")
    assert e.value.status_code == 403 and "who is writing" in e.value.detail and not node["routed"]


@pytest.mark.parametrize("text", ["/agent list", "/agent", "/agent mia", "@admin-specialist restart", "brainstorm"])
def test_a_guests_words_only_reach_the_agent(node, text):
    node["says"] = {"trust": "minimal"}
    with pytest.raises(Reached):
        say(text, studio_user="guest-1")
    assert node["routed"] == [(text, {"shortcuts": False})] and node["fast"] == 0


def test_the_owner_still_has_the_commands_and_the_fast_answer(node):
    assert say("/agent list", studio_user="admin").status_code == 200
    assert not node["routed"]
    with pytest.raises(Reached):
        say("hello", studio_user="admin")
    assert node["fast"] == 1 and node["routed"] == [("hello", {"shortcuts": True})]


def test_a_stranger_in_a_messenger_has_no_commands_either(node):
    with pytest.raises(Reached):
        say("/agent list", user_id="telegram:7", trust="minimal")


def test_the_router_takes_no_shortcut_for_a_stranger(tmp_path):
    from core.router import Router
    from models.actions import ReinWorkflow
    (tmp_path / "brainstorm").mkdir()

    class Loader:
        def get(self, name):
            return name in ("main", "admin-specialist")

        def list(self):
            return []
    r = Router(Loader(), flows_dir=str(tmp_path))

    def go(text, **kw):
        return asyncio.run(r.route(text, {}, **kw))
    assert isinstance(go("brainstorm names"), ReinWorkflow)
    assert go("@admin-specialist hi").specialist_id == "admin-specialist"
    for text in ("brainstorm names", "@admin-specialist hi"):
        got = go(text, shortcuts=False)
        assert (got.specialist_id, got.message, got.allow_commands) == ("main", text, False)
