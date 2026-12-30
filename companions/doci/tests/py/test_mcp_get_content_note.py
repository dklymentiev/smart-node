"""doci_get without content=true says the text was left out.

An agent took the header for the whole document and rewrote the menu from its
own guesses (demo node, 2026-12-21).
"""
import asyncio
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

import mcp_server  # noqa: E402

DOC = {"guid": "g1", "path": "business/menu.md", "title": "Menu"}


def _fake(doc):
    async def fake(path, params):
        return {"success": True, "document": dict(doc)}
    return fake


def test_header_only_says_the_text_is_missing(monkeypatch):
    monkeypatch.setattr(mcp_server, "_get", _fake(DOC))
    out = asyncio.run(mcp_server.doci_get(guid="g1"))
    assert "content=true" in out and "Text not included" in out


def test_with_content_there_is_no_warning(monkeypatch):
    monkeypatch.setattr(mcp_server, "_get", _fake({**DOC, "content": "Latte 5.25"}))
    out = asyncio.run(mcp_server.doci_get(guid="g1", content=True))
    assert "Latte 5.25" in out and "Text not included" not in out
