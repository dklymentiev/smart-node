"""NO_REPLY: the word an agent ends its turn with to say nothing. One definition for the whole service.

It is a signal to the node and never words for anybody: it is not drawn, not counted as news,
and the reply and send tools do not take it as a letter.
"""
import re

#: Models repeat it ("NO_REPLYNO_REPLY", seen 2026-12-24) and wrap it ("[no_reply].").
SILENCE = r"(\W*NO_REPLY)+\W*"


def is_silence(text) -> bool:
    """NO_REPLY, or no words at all: a completed turn that answered through its
    tools says nothing in the chat (D2, docs/chat-contract.md)."""
    t = text or ""
    return not t.strip() or re.fullmatch(SILENCE, t, re.IGNORECASE) is not None


# The word stuck to a real answer: "NO_REPLYI'm checking", "I'm checking. NO_REPLY" (seen 2026-12-24).
# Only against a letter, on a line of its own, or after a finished sentence: a sentence about the word stays whole.
_BEFORE = re.compile(r"^\s*(?:[\"\u201c]NO_REPLY[\"\u201d](?=[^\W_])|[\[(]?(?:NO_REPLY)+(?:(?=[^\W_])|[\])]?\.?[^\S\n]*\n\s*))")
# One line break is enough here, what stands before it is cut below: a run of blank lines
# must not be tried in every way.
_AFTER = re.compile(r"""(?:(?<=[^\W_])|(?<=[^\w\s:,"'`(\[])\s*|\n[^\S\n]*)[\[(]?(?:NO_REPLY)+[\])]?\.?\s*$""")


def without_silence(text) -> str:
    """The answer without the word for silence at its edges; the word alone stays what it is."""
    t = text or ""
    if is_silence(t):
        return t
    cut = _BEFORE.sub("", t)
    end = _AFTER.sub("", cut)
    return cut if end == cut else end.rstrip(" \n\u27f6\u2192\u2014\u2013-")
