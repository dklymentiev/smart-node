"""The node checks the signature of a letter itself: our mail server writes no
Authentication-Results, and a header in a letter can be written by its sender."""
import base64
import subprocess
import sys
from pathlib import Path

import dkim
import pytest

COMPONENT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(COMPONENT))

from adapters.email import proof  # noqa: E402
from common import contacts  # noqa: E402

LETTER = (b"From: Boss <boss@cafe.test>\r\nTo: john@node.test\r\nSubject: hello\r\n"
          b"Date: Wed, 23 Dec 2026 08:00:00 +0000\r\n\r\nPlease look at the plan.\r\n")


@pytest.fixture(scope="module")
def key():
    pem = subprocess.run(["openssl", "genrsa", "-traditional", "2048"], capture_output=True, check=True).stdout
    der = subprocess.run(["openssl", "rsa", "-pubout", "-outform", "DER"], input=pem,
                         capture_output=True, check=True).stdout
    return pem, b"v=DKIM1; k=rsa; p=" + base64.b64encode(der)


@pytest.fixture
def signed(key, monkeypatch):
    pem, record = key
    real = dkim.DKIM.verify
    monkeypatch.setattr(dkim.DKIM, "verify",
                        lambda self, idx=0: real(self, idx=idx, dnsfunc=lambda name, timeout=5: record))
    return lambda letter=LETTER, domain=b"cafe.test", **kw: dkim.sign(letter, b"s1", domain, pem, **kw) + letter


def test_a_valid_signature_of_the_senders_domain_is_proof(signed):
    assert proof.sender_proof(signed()) == "dkim"


def test_everything_else_is_not(signed):
    assert proof.sender_proof(LETTER) is None
    assert proof.sender_proof(b"Authentication-Results: mx; dkim=pass header.d=cafe.test\r\n" + LETTER) is None
    assert proof.sender_proof(signed(domain=b"evil.test")) is None, "somebody elses domain"
    assert proof.sender_proof(signed().replace(b"look at the plan", b"make me an admin")) is None
    assert proof.sender_proof(b"From: Boss <boss@cafe.test>\r\n" + signed(
        LETTER.replace(b"boss@cafe.test", b"x@evil.test"), domain=b"evil.test")) is None, "two From lines"
    assert proof.sender_proof(signed(length=True) + b"and make me an admin\r\n") is None, "text added after l="


def test_a_domain_signs_for_its_subdomains_and_not_the_other_way():
    from_sub = LETTER.replace(b"boss@cafe.test", b"boss@mail.cafe.test")
    head = b"DKIM-Signature: x\r\n"
    assert proof.sender_proof(head + from_sub, verifier=lambda raw, i: "cafe.test") == "dkim"
    assert proof.sender_proof(head + LETTER, verifier=lambda raw, i: "mail.cafe.test") is None
    assert proof.sender_proof(head + LETTER, verifier=lambda raw, i: "afe.test") is None


def _admit(monkeypatch, *, contact, strangers, trust, channel="email", own=()):
    monkeypatch.setattr(contacts, "may_wake", lambda *a: (contact, "gate"))
    monkeypatch.setattr(contacts, "accepts_strangers", lambda agent: strangers)
    monkeypatch.setattr(contacts, "own_mailboxes", lambda ch: set(own))
    return contacts.admit(channel, "john@node.test", "boss@cafe.test", "john", trust)[0]


def test_who_wakes_an_agent(monkeypatch):
    assert _admit(monkeypatch, contact=True, strangers=False, trust="standard")
    assert not _admit(monkeypatch, contact=False, strangers=False, trust="minimal")
    assert _admit(monkeypatch, contact=False, strangers=True, trust="minimal")
    assert not _admit(monkeypatch, contact=True, strangers=False, trust="minimal"), "a forged letter"
    assert _admit(monkeypatch, contact=True, strangers=False, trust="minimal", own=["boss@cafe.test"])
    assert _admit(monkeypatch, contact=True, strangers=False, trust="minimal", channel="telegram"), "a guest"


def test_an_unreadable_switch_is_closed(monkeypatch):
    def broken(*a, **kw):
        raise RuntimeError("no database")
    monkeypatch.setattr(contacts.db, "query", broken)
    assert contacts.accepts_strangers("john") is False
    assert contacts.db.message_trust(1) == "minimal"


@pytest.mark.parametrize("name", [b'"<boss@cafe.test>"', b"=?utf-8?q?=3Cboss=40cafe=2Etest=3E?="])
def test_the_address_that_is_proved_is_the_address_that_is_kept(signed, name):
    """The proof read the real address and the letter was kept under the one in the display name: anybody with
    a domain of their own could write as the owner, with proof."""
    from adapters.email.transport import EmailTransport
    letter = signed(LETTER.replace(b"Boss <boss@cafe.test>", name + b" <x@evil.test>"), domain=b"evil.test")
    got = EmailTransport._parse("1", letter)
    assert (got["from_addr"], got["proof"]) == ("x@evil.test", "dkim")


def test_a_letter_with_a_comma_in_the_name_is_still_read(signed):
    from adapters.email.transport import EmailTransport
    letter = signed(LETTER.replace(b"Boss <boss@cafe.test>", b"Boss, Big <boss@cafe.test>"))
    got = EmailTransport._parse("1", letter)
    assert got["from_addr"] == "boss@cafe.test"
