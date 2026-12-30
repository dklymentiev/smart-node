"""A mail server that does not answer held the poll for two minutes a mailbox, and the install that restarted the poll for 18 minutes (2026-12-25)."""
import os
import sys

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import poll_mailboxes
from adapters.email import transport


def _pass(monkeypatch, failure):
    asked = []

    def poll_one(addr, pw):
        asked.append(addr)
        raise failure
    monkeypatch.setattr(poll_mailboxes, "_mailboxes", lambda: ["a@x.y", "b@x.y", "c@x.y"])
    monkeypatch.setattr(poll_mailboxes, "_passwords", lambda: {"PW_a_x_y": "1", "PW_b_x_y": "1", "PW_c_x_y": "1"})
    monkeypatch.setattr(poll_mailboxes, "_poll_one", poll_one)
    poll_mailboxes.main()
    return asked


def test_a_server_that_does_not_answer_is_asked_once(monkeypatch):
    assert _pass(monkeypatch, transport.MailServerUnreachable("timed out")) == ["a@x.y"]


def test_one_bad_mailbox_does_not_stop_the_rest(monkeypatch):
    assert _pass(monkeypatch, RuntimeError("wrong password")) == ["a@x.y", "b@x.y", "c@x.y"]


def test_the_connection_has_a_time_limit_and_says_unreachable(monkeypatch):
    given = {}

    def imap(*a, **kw):
        given.update(kw)
        raise TimeoutError("timed out")
    monkeypatch.setattr(transport.imaplib, "IMAP4_SSL", imap)
    t = transport.EmailTransport.__new__(transport.EmailTransport)
    t.imap_host, t.imap_port, t.ssl_ctx = "mail.x.y", 993, None
    with pytest.raises(transport.MailServerUnreachable):
        t._imap_connect()
    assert given["timeout"] == 20
