"""A letter whose bytes name no known charset must still be read.

A header sent with raw 8-bit bytes (no RFC 2047 encoding) comes back from
the stdlib parser labelled "unknown-8bit". bytes.decode() raises
LookupError on a codec name it does not know, and errors="replace" does
not cover that: it only handles bad bytes in a known codec. The exception
escaped _parse, poll_unseen gave up on the mailbox, and every later letter
behind that one UNSEEN message waited with it, for ten days, while the
log said only "unknown encoding: unknown-8bit" once per pass.

Pure unit tests: no IMAP, no database.
"""
import sys
from pathlib import Path

COMPONENT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(COMPONENT))

from adapters.email.transport import EmailTransport, _decode_header  # noqa: E402

RAW_8BIT_SUBJECT = (
    b"From: Sender <sender@example.com>\r\n"
    b"To: agent@example.com\r\n"
    b"Subject: Task request: Restrict recipients \xe2\x80\x94 now\r\n"
    b"Message-ID: <raw8bit@example.com>\r\n"
    b"Content-Type: text/html; charset=UTF-8\r\n"
    b"\r\n"
    b"<p>Body</p>\r\n"
)

UNKNOWN_BODY_CHARSET = (
    b"From: sender@example.com\r\n"
    b"To: agent@example.com\r\n"
    b"Subject: plain\r\n"
    b"Content-Type: text/plain; charset=x-no-such-codec\r\n"
    b"\r\n"
    b"hello\r\n"
)


def test_raw_8bit_subject_parses():
    parsed = EmailTransport._parse("1", RAW_8BIT_SUBJECT)
    assert parsed["subject"].startswith("Task request: Restrict recipients")
    assert parsed["subject"].endswith("now")
    assert parsed["from_addr"] == "sender@example.com"
    assert parsed["body"] == "Body"


def test_raw_8bit_utf8_subject_keeps_its_text():
    parsed = EmailTransport._parse("1", RAW_8BIT_SUBJECT)
    assert "—" in parsed["subject"]


def test_unknown_body_charset_parses():
    parsed = EmailTransport._parse("2", UNKNOWN_BODY_CHARSET)
    assert parsed["body"] == "hello"


def test_unknown_charset_in_encoded_word():
    assert _decode_header("=?x-no-such-codec?q?hi?=") == "hi"
