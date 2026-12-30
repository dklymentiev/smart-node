"""An agent on an HTTP model: its last text is the answer, and brin sends none by itself.

brin gave one text to every colleague whose message was new, also to those the wake was not for.
"""
import asyncio
import os
import types

import pytest

os.environ.setdefault("SN_CORE_API_URL", "http://127.0.0.1:1")
os.environ.setdefault("SN_SERVICE_AUTH_SECRET", "test")

from core import executor as ex  # noqa: E402

CALL = {"tool_calls": [{"id": "1", "type": "function", "function": {"name": "look", "arguments": "{}"}}]}


def turn(monkeypatch, rounds, channel="system"):
    sent = []

    class Tools:
        @classmethod
        async def load(cls, *_a, **_kw):
            return cls()

        def openai_specs(self):
            return [{"type": "function", "function": {"name": "look", "parameters": {}}}]

        def deferred_names(self):
            return []

        async def dispatch(self, name, params):
            sent.append(name)
            if name == "messages_inbox":
                return ('[HTTP 200]{"conversation": [{"id": 7, "sender": "nora", "channel_type": "internal", '
                        '"direction": "inbound", "status": "new"}]}')
            return "nothing found"

    async def text(*_a, **_kw):
        return ""

    async def model(*_a, **_kw):
        return "openrouter/x", "http"

    async def history(*_a, **_kw):
        return []

    async def same(value, **_kw):
        return value

    async def answer(*_a, **_kw):
        return rounds.pop(0) if len(rounds) > 1 else rounds[0]

    monkeypatch.setattr(ex, "CatalogTools", Tools)
    monkeypatch.setattr(ex, "build_ledger_sections", text)
    monkeypatch.setattr(ex, "content_for_agent", same)
    me = ex.Executor.__new__(ex.Executor)
    me.memory_service = None
    me.tools_config = types.SimpleNamespace(get_memory=lambda: types.SimpleNamespace(enabled=False))
    for name, f in {"_agent_runtime": model, "_assembled_prompt": text, "_load_persisted_history": history,
                    "_gateway_chat_stateless": answer, "_persist_tool_truth": text, "_persist_answer": text}.items():
        setattr(me, name, f)
    artifacts = ex.TurnArtifacts()
    said = asyncio.run(me._maybe_run_tool_loop("mia", "a question", conversation_id="runner-mia-7-1",
                                               channel=channel, artifacts=artifacts))
    return said, artifacts.final_answer, sent


@pytest.mark.parametrize("words", ["Ten percent.", "I will ask Nora."])
def test_the_last_text_is_the_answer_and_nobody_else_is_written_to(monkeypatch, words):
    assert turn(monkeypatch, [CALL, {"content": words}]) == (words, words, ["look"])


def test_a_turn_that_ran_out_of_rounds_says_so_to_the_colleague(monkeypatch):
    said, final, sent = turn(monkeypatch, [CALL])
    assert final == said and "used up this turn" in said and set(sent) == {"look"}


def test_a_person_s_channel_is_not_given_the_node_s_own_words(monkeypatch):
    assert turn(monkeypatch, [CALL], channel="telegram")[1] is None
