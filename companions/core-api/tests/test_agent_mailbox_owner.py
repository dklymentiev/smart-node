"""Whose mailbox it is, on a real database: the node sets a password only where it made the mailbox."""
import httpx
import pytest

from disposable_pg import disposable_database
from lib import agent_mailbox


@pytest.fixture(scope="module")
def db():
    with disposable_database() as sql:
        yield sql


class Mail:
    """A mail server that remembers its mailboxes."""

    def __init__(self, *there):
        self.boxes = {a: "their own" for a in there}

    def __call__(self, method, url, json=None, **kw):
        address = json.get("email") or url.rsplit("/", 1)[1]
        if method == "POST" and address in self.boxes:
            return httpx.Response(409, text="exists")
        if method == "PATCH" and address not in self.boxes:
            return httpx.Response(404, text="no")
        self.boxes[address] = json["password"]
        return httpx.Response(201 if method == "POST" else 200, text="ok")


@pytest.fixture
def node(db, tmp_path, monkeypatch):
    store = {agent_mailbox.REF_URL: "https://mail.example/api", agent_mailbox.REF_DOMAIN: "cafe.example",
             agent_mailbox.REF_TOKEN: "t"}
    monkeypatch.setattr(agent_mailbox.secret_store, "get_value", lambda cur, ref: store.get(ref))
    monkeypatch.setattr(agent_mailbox, "MAIL_STATE_FILE", str(tmp_path / "accounts.env"))
    db("INSERT INTO sn_config.agents (tenant_id, slug, title, capability) SELECT min(id), 'zed', 'Zed', '' "
       "FROM sn_config.tenants ON CONFLICT DO NOTHING")
    yield db
    db("DELETE FROM sn_config.agent_channels; DELETE FROM sn_core.agent_mailboxes")


def _do(what, mail):
    from db import cursor
    with cursor(commit=True) as cur:
        return what(cur, "zed", post=mail)["status"]


def _bind_by_hand(db):
    db("INSERT INTO sn_config.agent_channels (agent_id, channel_id, instance_ref, enabled) SELECT a.id, c.id, "
       "'zed@cafe.example', true FROM sn_config.agents a, sn_config.channels c WHERE a.slug = 'zed' AND c.slug = 'email'")


@pytest.mark.parametrize("by_hand", [False, True])
def test_a_person_s_mailbox_is_never_touched(node, by_hand):
    """Not by the agent's birth, not by its archiving, and a binding by hand proves nothing."""
    mail = Mail("zed@cafe.example")
    if by_hand:
        _bind_by_hand(node)
    assert _do(agent_mailbox.provision, mail) == "failed"
    assert _do(agent_mailbox.release, mail) == "not made here"
    assert mail.boxes == {"zed@cafe.example": "their own"}
    assert node("SELECT count(*) FROM sn_config.agent_channels WHERE enabled") == "0"


def test_a_mailbox_the_node_made_comes_back_to_the_agent(node):
    mail = Mail()
    assert [_do(w, mail) for w in (agent_mailbox.provision, agent_mailbox.release, agent_mailbox.provision)] == \
        ["created", "released", "taken over"]


def test_a_password_that_was_not_stored_does_not_lose_the_mailbox(node, monkeypatch):
    mail, write = Mail(), agent_mailbox._write_password

    def full(address, password):
        raise OSError(28, "No space left on device")
    monkeypatch.setattr(agent_mailbox, "_write_password", full)
    assert _do(agent_mailbox.provision, mail) == "failed"
    monkeypatch.setattr(agent_mailbox, "_write_password", write)
    assert _do(agent_mailbox.provision, mail) == "taken over"
