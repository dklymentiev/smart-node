"""PUT /api/mcp/servers/{slug} answered 200 and dropped default_on, so a browser meant for one agent was in the tools of all (2026-12-25)."""
from contextlib import contextmanager
from datetime import datetime
from types import SimpleNamespace

import routes.mcp as mcp
from schemas.mcp import MCPServerCreate, MCPServerUpdate


def test_an_update_knows_every_field_a_new_server_has():
    assert set(MCPServerCreate.model_fields) - {"slug"} == set(MCPServerUpdate.model_fields)


def test_default_on_and_autoinstall_are_written_and_answered(monkeypatch):
    ran, row = [], {"id": 1, "slug": "screenbox", "name": "s", "transport": "http", "config": {}, "autoinstall": False, "default_on": False, "enabled": True,
                    "status": "unknown", "created_at": datetime(2026, 12, 25)}

    @contextmanager
    def cursor(*a, **kw):
        yield SimpleNamespace(execute=lambda q, p=None: ran.append((q, p)), fetchone=lambda: row)
    monkeypatch.setattr(mcp, "cursor", cursor)
    monkeypatch.setattr(mcp, "emit", lambda *a, **kw: None)
    monkeypatch.setattr(mcp, "get_actor", lambda *a: "user:admin")
    got = mcp.update_server("screenbox", MCPServerUpdate(default_on=False, autoinstall=False), SimpleNamespace(headers={}))
    q, p = ran[0]
    assert "autoinstall=%s, default_on=%s WHERE" in q and p == [False, False, "screenbox"]
    assert got.default_on is False and "default_on" in ran[-1][0]
