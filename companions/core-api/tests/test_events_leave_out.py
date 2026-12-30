"""The Events page leaves the granted permission checks out: on a busy node they were nine rows of ten."""
from contextlib import contextmanager
from types import SimpleNamespace

import routes.events as events


def _sql(monkeypatch, **ask):
    ran = []

    @contextmanager
    def cursor(*a, **kw):
        yield SimpleNamespace(execute=lambda q, p: ran.append((" ".join(q.split()), p)), fetchall=lambda: [])
    monkeypatch.setattr(events, "cursor", cursor)
    events.list_events(principal=SimpleNamespace(cross_tenant=False, tenant_id=3), **ask)
    return ran[0]


def test_one_type_can_be_left_out(monkeypatch):
    q, p = _sql(monkeypatch, exclude_type="auth.permission_granted")
    assert "WHERE tenant_id = %s AND event_type <> %s ORDER BY" in q and p == [3, "auth.permission_granted", 100, 0]


def test_nothing_is_left_out_unless_asked(monkeypatch):
    q, p = _sql(monkeypatch)
    assert "event_type <>" not in q and p == [3, 100, 0]
