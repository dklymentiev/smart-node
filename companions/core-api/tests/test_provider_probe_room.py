"""The probe of a new provider leaves a reasoning model room to answer.

With max_tokens 16 a free reasoning model spent every token on reasoning, answered with empty
content, and the router in front of it refused that as no answer: a working provider was refused.
The probe is the same one request for both runtimes, so both formats are pinned."""
import json

import pytest

from routes import gateway_secrets as gs


@pytest.mark.parametrize("fmt", ["openai", "anthropic"])
def test_the_probe_asks_with_room_to_think(monkeypatch, fmt):
    seen = {}

    def fake_ask(req, model=None):
        seen["body"] = json.loads(req.data)
        return {"choices": [{"message": {"content": "OK"}}]} if fmt == "openai" else {"content": [{"text": "OK"}]}

    monkeypatch.setattr(gs, "_ask", fake_ask)
    gs._probe_provider("https://models.example", "some-model", None, fmt)
    assert seen["body"]["max_tokens"] >= 256
    assert seen["body"]["max_tokens"] == gs.PROBE_MAX_TOKENS
