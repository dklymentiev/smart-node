"""The word for silence never reaches a person, also when the model stuck it to a real answer."""
import pytest

from lib.silence import without_silence
from test_who_is_waiting import MIA, NORA, _turn, as_, chat, clean, nora, reminders, sql, status  # noqa: F401

EDGES = [
    ("NO_REPLYI’m checking with Alex.", "I’m checking with Alex."),
    ("I’m checking with Alex about the discount.\u27f6 NO_REPLY", "I’m checking with Alex about the discount."),
    ("Your latte is ready.NO_REPLY", "Your latte is ready."),
    ("Your latte is ready. [NO_REPLY].", "Your latte is ready."),
    ("Ready\n\nNO_REPLYNO_REPLY\n", "Ready"),
    ("NO_REPLY\n\nYour latte is ready.", "Your latte is ready."),
    ("\u201cNO_REPLY\u201dThanks, Henry!", "Thanks, Henry!"), ('"NO_REPLY"Thanks!', "Thanks!"),
    ('"NO_REPLY" is the word for silence.', None),
    # a sentence about the word is an answer and stays whole
    ("NO_REPLY was my first thought, but here are the figures: 42.", None),
    ("To stay silent, answer NO_REPLY", None), ("Use the word NO_REPLY.", None), ("Set NO_REPLY_TO in the file.", None), ("  Your latte is ready.\n", None),
    ("NO_REPLY", None), ("", None),
]


@pytest.mark.parametrize("said,read", EDGES)
def test_the_word_at_the_edge_of_an_answer_is_cut(said, read):
    assert without_silence(said) == (said if read is None else read)


def test_a_person_reads_the_answer_without_it_in_the_chat_and_in_a_wake(chat):
    chat.writes("Is it ready?")
    chat.ends("Your latte is ready. NO_REPLY")
    assert chat.shown() == ["Your latte is ready."]


def test_a_colleague_and_a_person_get_letters_without_it(chat, sql, nora):
    chat.writes("Can I have 15% off?")
    chat.ask(NORA, "May I give 15%?NO_REPLY")
    nw, ref = chat.wake(NORA)
    assert "NO_REPLY" not in nw["messages"][0]["content"]
    assert chat.says(nw, ref, "NO_REPLYTen is enough.", who=nora, slug=NORA) is True
    nw, ref = chat.wake()
    assert "Ten is enough." in str(nw["messages"]) and "NO_REPLY" not in str(nw["messages"])


def test_a_run_of_blank_lines_does_not_hold_the_service():
    """1500 blank lines in an answer held the process for ten seconds and more."""
    import time
    text, began = "Ready" + "\n" * 1500 + "Bye", time.monotonic()
    assert without_silence(text) == text
    assert without_silence(text + "\n" * 1500 + "NO_REPLY") == text
    assert time.monotonic() - began < 1
