"""Task 6766: an agent is born with its own mailbox.

The mail server is replaced by a recorder; the secret store and the DB cursor by
small fakes. What is checked is behaviour: what the node asks the mail server,
what it stores, what it binds, and that a mail server problem never stops an
agent from being born.
"""
import os
import stat

import httpx
import pytest

from lib import agent_mailbox


class _Cur:
    """Enough of a cursor for agent_mailbox: channel and agent lookups, and a
    record of the binding writes."""

    def __init__(self, email_channel=True, ours=False):
        self.email_channel, self.ours = email_channel, ours
        self.writes = []
        self._row = None

    def execute(self, sql, args=()):
        if "FROM sn_config.channels" in sql:
            self._row = {"id": 7} if self.email_channel else None
        elif sql.startswith("SELECT") and "FROM sn_config.agents" in sql:
            self._row = {"id": 3}
        elif "FROM sn_core.agent_mailboxes" in sql:
            self._row = {"ours": 1} if self.ours else None
        else:
            self.writes.append((sql.split()[0], args))
            self._row = None

    def fetchone(self):
        return self._row


class _Server:
    """The mail server: records every call, answers what it is told to."""

    def __init__(self, *answers):
        self.calls = []
        self.answers = list(answers) or [201]

    def __call__(self, method, url, **kw):
        self.calls.append((method, url, kw.get("json"), kw.get("headers")))
        a = self.answers.pop(0) if self.answers else 200
        if isinstance(a, Exception):
            raise a
        return httpx.Response(a, text="no" if a >= 400 else "ok")


@pytest.fixture
def node(tmp_path, monkeypatch):
    store = {agent_mailbox.REF_URL: "https://mail.example/admin/api",
             agent_mailbox.REF_DOMAIN: "cafe.example",
             agent_mailbox.REF_TOKEN: "domain-token"}
    monkeypatch.setattr(agent_mailbox.secret_store, "get_value", lambda cur, ref: store.get(ref))
    monkeypatch.setattr(agent_mailbox, "_remember", lambda address: None)
    monkeypatch.setattr(agent_mailbox, "MAIL_STATE_FILE", str(tmp_path / "provisioned-accounts.env"))
    return store


def _passwords(path):
    if not os.path.exists(path):
        return {}
    return dict(l.strip().split("=", 1) for l in open(path) if "=" in l)


def test_a_new_agent_gets_a_mailbox_bound_and_its_password_stored(node):
    cur, server = _Cur(), _Server(201)
    out = agent_mailbox.provision(cur, "mia", post=server)
    assert out == {"status": "created", "address": "mia@cafe.example"}
    method, url, body, headers = server.calls[0]
    assert (method, url) == ("POST", "https://mail.example/admin/api/mailboxes")
    assert body["email"] == "mia@cafe.example" and len(body["password"]) >= 24
    assert headers == {"Authorization": "Bearer domain-token"}
    stored = _passwords(agent_mailbox.MAIL_STATE_FILE)
    assert stored == {"PW_mia_cafe_example": body["password"]}
    assert stat.S_IMODE(os.stat(agent_mailbox.MAIL_STATE_FILE).st_mode) == 0o640
    assert any(w[0] == "INSERT" and "mia@cafe.example" in w[1] and True in w[1] for w in cur.writes)


def test_the_mailbox_of_a_person_is_left_alone(node):
    """An agent named like a colleague took their mailbox: a new password and all their mail."""
    server, cur = _Server(409, 200), _Cur()
    out = agent_mailbox.provision(cur, "zed", post=server)
    assert out["status"] == "failed" and "not this node's" in out["reason"]
    assert [c[0] for c in server.calls] == ["POST"]
    assert cur.writes == [] and _passwords(agent_mailbox.MAIL_STATE_FILE) == {}


def test_the_node_s_own_mailbox_is_taken_back_with_a_new_password(node):
    server = _Server(409, 200)
    out = agent_mailbox.provision(_Cur(ours=True), "zed", post=server)
    assert out["status"] == "taken over"
    assert [c[0] for c in server.calls] == ["POST", "PATCH"]
    assert _passwords(agent_mailbox.MAIL_STATE_FILE)["PW_zed_cafe_example"] == server.calls[1][2]["password"]


def test_a_mail_server_that_does_not_answer_gives_a_reason_not_an_error(node):
    cur = _Cur()
    out = agent_mailbox.provision(cur, "zoe", post=_Server(httpx.ConnectError("down")))
    assert out["status"] == "failed" and "did not answer" in out["reason"]
    assert cur.writes == [] and _passwords(agent_mailbox.MAIL_STATE_FILE) == {}


def test_a_refusal_is_reported(node):
    out = agent_mailbox.provision(_Cur(), "zoe", post=_Server(403))
    assert out["status"] == "failed" and "403" in out["reason"]


def test_no_provisioning_set_up_changes_nothing(node):
    node.pop(agent_mailbox.REF_URL)
    server, cur = _Server(), _Cur()
    assert agent_mailbox.provision(cur, "mia", post=server) == {"status": "off"}
    assert server.calls == [] and cur.writes == []


def test_a_missing_token_is_named(node):
    node.pop(agent_mailbox.REF_TOKEN)
    out = agent_mailbox.provision(_Cur(), "mia", post=_Server())
    assert out["status"] == "failed" and agent_mailbox.REF_TOKEN in out["reason"]


def test_no_email_channel_is_named(node):
    out = agent_mailbox.provision(_Cur(email_channel=False), "mia", post=_Server(201))
    assert out["status"] == "failed" and "email channel" in out["reason"]


def test_other_mailboxes_survive_a_new_one(node):
    agent_mailbox.provision(_Cur(), "mia", post=_Server(201))
    agent_mailbox.provision(_Cur(), "zed", post=_Server(201))
    assert set(_passwords(agent_mailbox.MAIL_STATE_FILE)) == {"PW_mia_cafe_example", "PW_zed_cafe_example"}


def test_archiving_lets_the_mailbox_go_and_keeps_the_letters(node):
    agent_mailbox.provision(_Cur(), "mia", post=_Server(201))
    agent_mailbox.provision(_Cur(), "zed", post=_Server(201))
    cur, server = _Cur(ours=True), _Server(200)
    out = agent_mailbox.release(cur, "mia", post=server)
    assert out == {"status": "released", "address": "mia@cafe.example"}
    # a new password nobody keeps; never a DELETE
    assert [(c[0], c[1]) for c in server.calls] == [("PATCH", "https://mail.example/admin/api/mailboxes/mia@cafe.example")]
    assert set(_passwords(agent_mailbox.MAIL_STATE_FILE)) == {"PW_zed_cafe_example"}
    assert any(w[0] == "UPDATE" and "mia@cafe.example" in w[1] for w in cur.writes)


def test_key_matches_the_communication_companion(monkeypatch):
    import pathlib
    monkeypatch.syspath_prepend(str(pathlib.Path(__file__).resolve().parents[2] / "communication"))
    from common import mailcreds
    assert agent_mailbox.cred_key("a.b@c.d") == mailcreds.cred_key("a.b@c.d") == "PW_a_b_c_d"
