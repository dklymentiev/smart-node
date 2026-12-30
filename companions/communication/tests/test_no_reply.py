"""An agent can choose to say nothing, and then nothing is sent.

A node in the field (2026-10-05): every agent copied on a mail thread answered
it, each answer went to the whole thread, and each answer woke the others. The
node's rules told an agent to stay silent when a mail was not for it, but
dispatch had no silent outcome: any closing text was mailed, and an empty
answer failed the turn.

A final answer of exactly NO_REPLY now completes the turn and delivers
nothing. Anything more than that word is an answer and is delivered as before.

Pure unit tests on the harness of test_live_chat: the database, brin and the
channel transport are fakes, so what is asserted is what dispatch DECIDED.
"""
import pytest

import dispatch
from test_live_chat import Node, no_turn_left_running, row  # noqa: F401 -- autouse fixture


def _email(mid, text):
    return (mid, "email", "a@x.test", "agent-b@node.test", text, {}, "t1", "e%d" % mid, None)


def _mail_node(monkeypatch, rows, think):
    node = Node(monkeypatch, rows, think=think)
    monkeypatch.setitem(dispatch._DELIVERERS, "email", node._deliver)
    monkeypatch.setattr(dispatch, "FAST_CHANNELS", ["telegram", "email"])
    monkeypatch.setattr(dispatch.mailrules, "is_auto_generated", lambda *a: False)
    return node


@pytest.mark.parametrize("answer", ["NO_REPLY", "  no_reply\n", "[NO_REPLY]", "NO_REPLY.", "(No_Reply)", "NO_REPLYNO_REPLY"])
def test_no_reply_sends_nothing_and_completes_the_turn(monkeypatch, answer):
    node = _mail_node(monkeypatch, [_email(1, "fyi, not for you")], think=lambda a, c: answer)
    node.scan_once()
    assert node.delivered == []
    assert node.state[1] == "processed"
    assert ("agent.turn_completed", 1) in node.events
    assert not any(k in ("agent.turn_failed", "failed") for k, _ in node.events)


def test_an_answer_that_mentions_no_reply_is_still_delivered(monkeypatch):
    text = "NO_REPLY was my first thought, but here are the figures: 42."
    node = _mail_node(monkeypatch, [_email(1, "figures?")], think=lambda a, c: text)
    node.scan_once()
    assert node.delivered == [("agent-b", text)]


def test_messages_read_together_can_be_answered_with_silence(monkeypatch):
    node = Node(monkeypatch, [row(1, "ok"), row(2, "thanks")], think=lambda a, c: "NO_REPLY")
    node.scan_once()
    assert len(node.asked) == 1
    assert node.delivered == []
    assert node.state == {1: "processed", 2: "processed"}


# The same cases as core-api's tests/test_silence.py: two services, one rule.
EDGES = [
    ("NO_REPLYI’m checking with Alex.", "I’m checking with Alex."),
    ("I’m checking with Alex about the discount.\u27f6 NO_REPLY", "I’m checking with Alex about the discount."),
    ("Your latte is ready.NO_REPLY", "Your latte is ready."),
    ("Your latte is ready. [NO_REPLY].", "Your latte is ready."),
    ("Ready\n\nNO_REPLYNO_REPLY\n", "Ready"),
    ("NO_REPLY\n\nYour latte is ready.", "Your latte is ready."),
    # a sentence about the word is an answer and stays whole
    ("NO_REPLY was my first thought, but here are the figures: 42.", None),
    ("\u201cNO_REPLY\u201dThanks, Henry!", "Thanks, Henry!"), ('"NO_REPLY" is the word for silence.', None),
    ("To stay silent, answer NO_REPLY", None), ("Use the word NO_REPLY.", None), ("Set NO_REPLY_TO in the file.", None), ("  Your latte is ready.\n", None),
    ("NO_REPLY", None), ("", None),
]


@pytest.mark.parametrize("said,read", EDGES)
def test_the_word_at_the_edge_of_an_answer_is_cut(said, read):
    assert dispatch._without_silence(said) == (said if read is None else read)


def test_a_mail_goes_out_without_it(monkeypatch):
    node = _mail_node(monkeypatch, [_email(1, "figures?")], think=lambda a, c: "Here: 42. NO_REPLY")
    node.scan_once()
    assert node.delivered == [("agent-b", "Here: 42.")]


def test_a_run_of_blank_lines_does_not_hold_the_service():
    """1500 blank lines in an answer held the process for ten seconds and more."""
    import time
    text, began = "Ready" + "\n" * 1500 + "Bye", time.monotonic()
    assert dispatch._without_silence(text) == text
    assert dispatch._without_silence(text + "\n" * 1500 + "NO_REPLY") == text
    assert time.monotonic() - began < 1
