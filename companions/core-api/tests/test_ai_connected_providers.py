"""The AI page lists what is connected, not what has a price: a node that worked on its own model server showed five strangers and "degraded" (2026-12-25)."""
from contextlib import contextmanager
from types import SimpleNamespace

import pytest
import routes.ai as ai

REF = "gateway.flint-cli.api_key"  # the name of a stored secret, not a value
OWN = {"slug": "flint-cli", "enabled": True, "env_vars": {"FLINT_PROVIDER": "openai", "FLINT_BASE_URL": "http://10.0.0.5:8000/v1", "OPENAI_API_KEY": f"secret:{REF}"}}
CLAUDE = {"slug": "claude-cli", "enabled": True, "env_vars": {"CLAUDE_CODE_OAUTH_TOKEN": "secret:claude.token"}}


@pytest.fixture
def status(monkeypatch):
    def ask(rows=(OWN, CLAUDE), secrets=(REF,), calls=(100, 90), cli="unavailable"):
        answers = {"FROM sn_config.model_pricing": [{"provider": "claude-cli", "models": ["sonnet"]}, {"provider": "openai", "models": ["gpt"]}],
                   "FROM sn_config.cli_providers": list(rows), "FROM sn_config.secrets": [{"ref": r} for r in secrets],
                   "FROM sn_config.models": [{"provider": "flint-cli", "model": "our-model"}],
                   "FROM sn_core.model_calls": [{"provider": "flint-cli", "n": calls[0], "good": calls[1]}] if calls[0] else [],
                   "FROM sn_config.providers": [{"slug": "claude-cli", "display_name": "Anthropic", "api_base_url": None}]}

        class Cur:
            def execute(self, q, p=None): self.rows = next((v for k, v in answers.items() if k in q), [])
            def fetchall(self): return self.rows
            def fetchone(self): return {"n": 0}

        @contextmanager
        def cursor(*a, **kw): yield Cur()
        monkeypatch.setattr(ai, "cursor", cursor)
        monkeypatch.setattr(ai, "_gateway_health", lambda: {"status": "degraded", "providers": {"cli": {"status": cli}, "openai": {"status": "not_configured"}}})
        r = ai.ai_status(principal=SimpleNamespace(cross_tenant=True, tenant_id=1))
        return r["summary"], {p["id"]: p for p in r["providers"]}
    return ask


def test_own_server_has_a_card_and_an_unconnected_claude_is_no_fault(status):
    s, p = status()
    assert list(p)[0] == "flint-cli" and (p["flint-cli"]["name"], p["flint-cli"]["models"], p["flint-cli"]["runtime_status"], p["flint-cli"]["calls"]) == ("Own model server", ["our-model"], "ok", 100)
    assert "10.0.0.5" not in str(p) and p["claude-cli"]["runtime_status"] == "not_configured"
    assert (s["status"], s["providers_ok"], s["providers_total"]) == ("healthy", 1, 1)


def test_a_server_that_answers_nothing_is_a_fault_and_a_quiet_one_is_not(status):
    s, p = status(calls=(12, 0))
    assert p["flint-cli"]["runtime_status"] == "unavailable" and s["status"] == "degraded"
    s, p = status(calls=(0, 0))
    assert p["flint-cli"]["runtime_status"] == "configured" and s["status"] == "healthy"


def test_a_connected_claude_that_fails_is_still_a_fault(status):
    s, p = status(secrets=(REF, "claude.token"))
    assert p["claude-cli"]["runtime_status"] == "unavailable" and s["status"] == "degraded"


def test_nothing_connected(status):
    s, p = status(rows=(CLAUDE, {"slug": "flint-cli", "enabled": True, "env_vars": {"OPENAI_API_KEY": "secret:none.yet"}}), secrets=(), calls=(0, 0))
    assert "flint-cli" not in p and s["status"] == "degraded" and s["providers_total"] == 0
