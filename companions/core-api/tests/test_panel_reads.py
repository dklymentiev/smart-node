"""Coverage for the live panel read endpoints (the ones that replaced the static
/data/*.json snapshots) and the tenant-scoping authorization layer.

Two kinds of test here:
  * get_principal -- called directly to exercise the real DB resolution + 403 path
    (TestClient always looks 'untrusted' so it can't present arbitrary identities).
  * endpoint shape + tenant scoping -- via TestClient, using dependency_overrides
    to stand in different principals.
"""

import pytest
from fastapi import HTTPException
from starlette.requests import Request

from auth import Principal, get_principal


# --------------------------------------------------------------------------- helpers

def _request(remote_user=None, ip="127.0.0.1"):
    headers = []
    if remote_user is not None:
        headers.append((b"remote-user", remote_user.encode()))
    scope = {
        "type": "http", "method": "GET", "path": "/", "query_string": b"",
        "headers": headers, "client": (ip, 12345), "scheme": "http",
        "server": ("test", 80),
    }
    return Request(scope)


def _member(tenant_id):
    return Principal(username="m", user_id=-1, tenant_id=tenant_id, role="member")


# --------------------------------------------------------- get_principal (real auth)

def test_principal_unknown_identity_is_rejected():
    # Trusted source (loopback) but an identity with no sn_config.users row -> 403.
    with pytest.raises(HTTPException) as ei:
        get_principal(_request(remote_user="nobody@nowhere"), "nobody@nowhere")
    assert ei.value.status_code == 403


def test_principal_resolves_the_owners_account(as_owner):
    p = get_principal(_request(remote_user=as_owner["email"]), as_owner["email"])
    assert p.user_id == as_owner["id"]
    assert p.tenant_id == 1
    assert p.role == "super-admin"
    assert p.cross_tenant is True


def test_principal_member_is_not_cross_tenant():
    assert _member(1).cross_tenant is False


# --------------------------------------------------------- endpoint shapes

def test_ai_status_shape(client, as_owner, monkeypatch):
    from routes import ai
    monkeypatch.setattr(ai, "_gateway_health", lambda: None)
    r = client.get("/api/ai/status")
    assert r.status_code == 200
    b = r.json()
    for k in ("summary", "providers", "budgets", "sessions", "generated_at"):
        assert k in b
    assert isinstance(b["providers"], list)
    assert isinstance(b["sessions"], list)
    for session in b["sessions"]:
        assert "requests" in session
        assert isinstance(session["requests"], list)
    # Gateway-runtime fields are reported honestly, not fabricated.
    assert b["summary"]["status"] == "unreachable"
    assert b["summary"]["cache_hit_pct"] is None


def test_messages_shape(client, as_owner):
    r = client.get("/api/messages")
    assert r.status_code == 200
    assert isinstance(r.json()["messages"], list)


def test_messages_limit_validation(client, as_owner):
    assert client.get("/api/messages?limit=0").status_code == 400
    assert client.get("/api/messages?limit=99999").status_code == 400


def test_overview_shape(client, as_owner):
    r = client.get("/api/system/overview")
    assert r.status_code == 200
    b = r.json()
    for k in ("uptime_seconds", "load", "mem", "disk", "containers", "events_24h"):
        assert k in b
    assert isinstance(b["events_24h"], int)


def test_services_shape(client, as_owner):
    # Served from the host collector's services.json. On a host with
    # no collector the answer is an honest 503, not an empty 200.
    r = client.get("/api/system/services")
    assert r.status_code in (200, 503)
    if r.status_code == 200:
        b = r.json()
        assert "summary" in b and "companions" in b and "collector" in b
        assert b["summary"]["companions_total"] == len(b["companions"])


def test_crons_panel_shape(client, as_owner):
    r = client.get("/api/crons/panel")
    assert r.status_code == 200
    b = r.json()
    assert "timers" in b and "crontabs" in b and "summary" in b
    assert b["summary"]["crontab_entries"] == len(b["crontabs"])


# --------------------------------------------------------- tenant scoping

@pytest.fixture
def ai_session():
    """One session of tenant 1."""
    from db import cursor

    with cursor(commit=True) as cur:
        cur.execute("INSERT INTO sn_core.ai_sessions (tenant_id, type, model, provider) "
                    "VALUES (1, 'chat', 'test-model', 'test-provider') RETURNING id::text AS id")
        sid = cur.fetchone()["id"]
    yield sid
    with cursor(commit=True) as cur:
        cur.execute("DELETE FROM sn_core.ai_sessions WHERE id::text = %s", (sid,))


def test_ai_status_tenant_scope(client, as_owner, as_principal, tenant_admin, ai_session):
    # The owner sees tenant 1's session; an admin of an empty tenant sees none.
    sessions = client.get("/api/ai/status").json()["sessions"]
    assert ai_session in {s["session_id"] for s in sessions}

    as_principal(tenant_admin(999999))
    scoped = client.get("/api/ai/status").json()
    assert scoped["sessions"] == []
    assert scoped["summary"]["active_sessions"] == 0


def test_events_tenant_scope(client, as_owner, as_principal, tenant_admin):
    assert len(client.get("/api/events").json()["events"]) >= 1

    as_principal(tenant_admin(999999))
    assert client.get("/api/events").json()["events"] == []


def test_messages_tenant_scope(client, as_principal):
    # An empty tenant must never see another tenant's messages.
    as_principal(_member(999999))
    assert client.get("/api/messages").json()["messages"] == []


# --------------------------------------------------------- crontab render (node action)

def test_crons_render_requires_cross_tenant(client, as_principal, tenant_admin):
    # Projecting the node crontab is node-wide -> an admin of one tenant holds
    # the permission and is still rejected, by the handler's own rule.
    as_principal(tenant_admin(1))
    r = client.post("/api/crons/render")
    assert r.status_code == 403
    assert "cross-tenant" in r.json()["detail"]


def test_crons_render_is_refused_without_a_role(client, as_principal):
    # A plain member has no role row; the permission layer refuses it by name.
    as_principal(_member(1))
    r = client.post("/api/crons/render")
    assert r.status_code == 403
    assert "'user'" in r.json()["detail"] and "'crons.render'" in r.json()["detail"]


def test_crons_render_superadmin_ok(client, as_owner, monkeypatch):
    # The privileged runner installs the file. Here it only takes it.
    from routes import crons
    asked = []

    def _runner(actor, op, args):
        asked.append((actor, op))
        return {"ok": True, "result": {"path": "/etc/cron.d/test", "unchanged": True}}
    monkeypatch.setattr(crons, "runner_op", _runner)

    r = client.post("/api/crons/render")
    assert r.status_code == 200
    body = r.json()
    assert body["ok"] is True
    assert body["runner"]["path"] == "/etc/cron.d/test" and isinstance(body["jobs"], int)
    assert asked == [(as_owner["email"], "materialize_crons")]
