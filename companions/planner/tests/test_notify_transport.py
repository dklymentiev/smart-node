"""How the planner tells someone about a task: two calls, each with one job.

- POST /api/agents/{slug}/wake wakes an agent for the task (404: not an agent).
- POST /api/notify delivers the planner's own words to a person
  (core-api only delivers). A person is not told about their own action.

core-api is a stub here that records what it was asked.
"""
import asyncio
import json
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer

import pytest

from planner import notify

AGENTS = {"dev"}


@pytest.fixture
def core_api(monkeypatch):
    calls = []

    class H(BaseHTTPRequestHandler):
        def do_POST(self):
            body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            calls.append((self.path, body))
            if self.path.startswith("/api/agents/"):
                slug = self.path.split("/")[3]
                code, out = (200, {"woke": slug}) if slug in AGENTS else (404, {"detail": "no"})
            else:
                code, out = 200, {"sent": ["email"], "woke": None}
            data = json.dumps(out).encode()
            self.send_response(code)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

        def log_message(self, *a):
            pass

    server = HTTPServer(("127.0.0.1", 0), H)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    monkeypatch.setattr(notify, "NOTIFY_URL", f"http://127.0.0.1:{server.server_port}/api/notify")
    monkeypatch.setattr(notify, "NOTIFY_REMOTE_USER", "admin")
    monkeypatch.setattr(notify, "NOTIFY_SERVICE_SECRET", "stub")
    yield calls
    server.shutdown()


def _run(coro):
    return asyncio.run(coro)


STATUS_610 = {"assignee": "admin", "task_id": 610, "event": "status_changed",
              "title": "Monthly stock import", "summary": "moved to done",
              "to_status": "done", "close_outcome": "completed", "actor": "runner"}


def test_task_610_reaches_the_person_in_the_planners_words(core_api):
    assert _run(notify._post_notify(dict(STATUS_610))) == 200
    notices = [b for p, b in core_api if p == "/api/notify"]
    assert len(notices) == 1
    n = notices[0]
    assert n["subject"] == "Task #610 done: Monthly stock import"
    assert "review" not in n["text"] and n["link"] == {"kind": "task", "id": 610}
    assert n["source"] == "planner"
    assert "event" not in n and "task_id" not in n, "the worded shape, not the old one"


def test_an_agent_is_woken_by_its_own_call(core_api):
    payload = dict(STATUS_610, assignee="dev")
    _run(notify._post_notify(payload))
    wakes = [(p, b) for p, b in core_api if p.startswith("/api/agents/")]
    assert [p for p, _ in core_api if p == "/api/notify"] == [], "an agent is woken, not mailed"
    assert wakes == [("/api/agents/dev/wake",
                      {"source": "planner", "reason": "status_changed", "task_id": 610,
                       "title": "Monthly stock import", "detail": "moved to done"})]


def test_a_person_is_not_told_about_their_own_action(core_api):
    _run(notify._post_notify(dict(STATUS_610, actor="admin")))
    assert [p for p, _ in core_api if p == "/api/notify"] == []


def test_wake_only_tells_no_person(core_api):
    _run(notify._post_notify(dict(STATUS_610, assignee="dev", wake_only=True)))
    assert [p for p, _ in core_api] == ["/api/agents/dev/wake"]


def test_an_email_address_is_never_sent_to_the_wake_call(core_api):
    _run(notify._post_notify(dict(STATUS_610, assignee="pat@example.test")))
    assert [p for p, _ in core_api] == ["/api/notify"]


def test_the_watchdog_learns_who_was_woken(core_api):
    assert _run(notify._notify_woke(dict(STATUS_610, assignee="dev", wake_only=True))) == "dev"
    assert _run(notify._notify_woke(dict(STATUS_610, assignee="admin", wake_only=True))) is None


def test_a_report_on_many_tasks_names_no_task(core_api):
    """It went out as task 0: the agent was told to open task #0 and never saw the list."""
    _run(notify._post_notify({"assignee": "dev", "task_id": 0, "event": "stale_pending_review",
                              "title": "2 stale tasks", "summary": "#5: A\n#6: B"}))
    [(_, body)] = core_api
    assert body["task_id"] is None and body["detail"] == "#5: A\n#6: B"


def test_a_refused_wake_is_not_a_delivery(core_api, monkeypatch):
    """The agent did not wake: the person route, which knows no agents, must not turn that into a 200."""
    seen = []

    class Refuses:
        def __init__(self, *a, **k): pass
        async def __aenter__(self): return self
        async def __aexit__(self, *a): return False

        async def post(self, url, **k):
            seen.append(url)
            return notify.httpx.Response(503 if url.endswith("/wake") else 200, json={"sent": []})
    monkeypatch.setattr(notify.httpx, "AsyncClient", Refuses)
    assert _run(notify._tell(dict(STATUS_610, assignee="dev"))) == (503, None)
    assert [u.rsplit("/", 1)[1] for u in seen] == ["wake"]
