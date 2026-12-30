"""The MCP servers of an agent's session tell core-api whose turn it is."""

import asyncio
import importlib.util
from pathlib import Path

import httpx
import pytest

COMPANIONS = Path(__file__).resolve().parents[2]


@pytest.mark.parametrize("server, tool", [("brin/mcp_project_state.py", lambda m: m._get("/api/x")),
                                          ("core-api/mcp_reminders.py", lambda m: m._call("GET", ""))])
@pytest.mark.parametrize("env, said", [
    ({}, {"x-sn-turn-trust": "minimal"}),
    ({"SN_MESSAGE_ORIGIN_TRUST": "standard", "SN_MESSAGE_TURN_CONVERSATION": "desk:1"},
     {"x-sn-turn-trust": "standard", "x-sn-turn-conversation": "desk:1"}),
    ({"SN_MESSAGE_ORIGIN_TRUST": "full", "SN_MESSAGE_TURN_WAKE": "runner-mia-7-1"},
     {"x-sn-turn-trust": "full", "x-sn-turn-wake": "runner-mia-7-1"})])
def test_the_request_names_the_turn(server, tool, env, said, monkeypatch, tmp_path):
    for name in ("SN_MESSAGE_ORIGIN_TRUST", "SN_MESSAGE_TURN_CONVERSATION", "SN_MESSAGE_TURN_WAKE"):
        monkeypatch.delenv(name, raising=False)
    for name, value in env.items():
        monkeypatch.setenv(name, value)
    monkeypatch.setenv("SN_CORE_API_SOCKET", str(tmp_path / "none"))
    monkeypatch.setenv("SN_CORE_API_URL", "http://core.test")
    spec = importlib.util.spec_from_file_location("server_under_test", COMPANIONS / server)
    m = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(m)
    got = []
    client, answer = httpx.AsyncClient, lambda r: got.append(r) or httpx.Response(200, json={})
    monkeypatch.setattr(m.httpx, "AsyncClient",
                        lambda **kw: client(transport=httpx.MockTransport(answer)))
    asyncio.run(tool(m))
    assert {k: v for k, v in got[0].headers.items() if k.startswith("x-sn-turn-")} == said
