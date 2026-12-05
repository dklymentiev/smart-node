"""A provider's API address is the node's configuration (sn_config.providers.api_base_url),
never code: the gateway calls what the row says and fails clearly when the row says nothing."""
import asyncio
import json
import os

os.environ.setdefault("SMARTNODE_DB_DSN", "dbname=test-only")

import httpx  # noqa: E402
import pytest  # noqa: E402

import anthropic_relay  # noqa: E402
import openai_relay  # noqa: E402
import provider_address  # noqa: E402
from models import Message  # noqa: E402
from providers.anthropic import AnthropicProvider  # noqa: E402
from providers.gemini import GeminiProvider  # noqa: E402
from providers.openrouter import OpenRouterProvider  # noqa: E402


def _rows(monkeypatch, table):
    """sn_config.providers as the reader sees it: slug -> api_base_url."""
    # Patched where the reader looks it up: conftest drops stub modules between
    # test files, so `db` here can be a newer module object than the reader's.
    asked = []

    def query(sql, args=None, fetch=False, as_dict=False):
        assert "FROM sn_config.providers" in sql
        asked.append(args[0])
        return [{"api_base_url": table[args[0]]}] if args[0] in table else []
    monkeypatch.setattr(provider_address.db, "query", query)
    provider_address.forget()
    return asked


def _sent(provider, answer):
    seen = []

    def handler(request):
        seen.append(request)
        return answer
    provider._client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    return seen


def test_the_address_is_the_rows_without_a_trailing_slash(monkeypatch):
    _rows(monkeypatch, {"gemini": "http://router.local/google/v1beta/"})
    assert provider_address.base_url("gemini") == "http://router.local/google/v1beta"


def test_a_provider_without_an_address_fails_and_says_where_to_set_it(monkeypatch):
    _rows(monkeypatch, {"gemini": None})
    with pytest.raises(RuntimeError, match="gemini has no API address.*AI Gateway settings"):
        provider_address.base_url("gemini")
    with pytest.raises(RuntimeError, match="openrouter has no API address"):
        provider_address.base_url("openrouter")


def test_the_address_is_read_once_a_minute_and_a_change_applies_after(monkeypatch):
    table = {"openrouter": "https://one.example/v1"}
    asked = _rows(monkeypatch, table)
    assert provider_address.base_url("openrouter") == "https://one.example/v1"
    table["openrouter"] = "https://two.example/v1"
    assert provider_address.base_url("openrouter") == "https://one.example/v1"
    assert asked == ["openrouter"]
    provider_address.forget()
    assert provider_address.base_url("openrouter") == "https://two.example/v1"


def test_each_provider_calls_the_address_in_its_row(monkeypatch):
    _rows(monkeypatch, {"openrouter": "http://router.local/or/v1",
                        "gemini": "http://router.local/google/v1beta",
                        "anthropic": "http://router.local/anthropic"})
    msgs = [Message(role="user", content="hi")]

    p = OpenRouterProvider(api_key="k")
    seen = _sent(p, httpx.Response(200, json={"id": "x", "choices": [{"message": {"content": "ok"}}],
                                              "usage": {"prompt_tokens": 1, "completion_tokens": 1}}))
    asyncio.run(p.chat(msgs, model="m"))
    assert str(seen[0].url) == "http://router.local/or/v1/chat/completions"

    g = GeminiProvider(api_key="k")
    seen = _sent(g, httpx.Response(200, json={"candidates": [{"content": {"parts": [{"text": "ok"}]}}],
                                              "usageMetadata": {"promptTokenCount": 1, "candidatesTokenCount": 1}}))
    asyncio.run(g.chat(msgs, model="gemini-x"))
    assert str(seen[0].url) == "http://router.local/google/v1beta/models/gemini-x:generateContent"

    a = AnthropicProvider(api_key="k")
    seen = _sent(a, httpx.Response(200, json={"id": "x", "content": [{"text": "ok"}],
                                              "usage": {"input_tokens": 1, "output_tokens": 1}}))
    asyncio.run(a.chat(msgs, model="claude-x"))
    assert str(seen[0].url) == "http://router.local/anthropic/v1/messages"


def test_the_claude_cli_default_upstream_is_the_anthropic_row(monkeypatch):
    _rows(monkeypatch, {"anthropic": "http://router.local/anthropic"})
    assert anthropic_relay.upstream_of(None) == "http://router.local/anthropic"
    assert anthropic_relay.Route("claude-cli", "http://router.local/anthropic").is_default


def test_the_429_fallback_goes_to_the_openrouter_row(monkeypatch):
    _rows(monkeypatch, {"openrouter": "http://router.local/or/api/v1"})
    monkeypatch.setattr(anthropic_relay, "FALLBACK_MODEL", "vendor/fallback")
    monkeypatch.setattr(anthropic_relay.secrets_store, "get_provider_key", lambda provider: "or-key")
    url, headers, body = anthropic_relay._fallback_target(
        "https://api.anthropic.com/v1/messages", {"authorization": "Bearer t"},
        json.dumps({"model": "claude-x", "messages": []}).encode())
    assert url == "http://router.local/or/api/v1/messages"
    assert headers["host"] == "router.local" and headers["x-api-key"] == "or-key"
    assert json.loads(body)["model"] == "vendor/fallback"


def test_flints_vendor_address_is_its_row(monkeypatch):
    table = {"openai": "http://router.local/openai/v1"}

    def query(sql, args=None, fetch=False, as_dict=False):
        if "cli_providers" in sql:
            return [{"env_vars": {"FLINT_PROVIDER": "openai", "OPENAI_API_KEY": "k"}}]
        return [{"api_base_url": table.get(args[0])}]
    monkeypatch.setattr(provider_address.db, "query", query)
    provider_address.forget()
    route = openai_relay._load_route("flint-cli")
    assert route.base_url == "http://router.local/openai/v1" and route.key == "k"
