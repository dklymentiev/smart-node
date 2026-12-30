"""Files of several messages reach the agent; the bot is silent to those it does not hear."""
import ast
import os
import re
import sys
import types
from pathlib import Path

import pytest

COMPONENT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(COMPONENT))
os.environ.setdefault("TG_CHANNEL_ID", "bot")

from adapters.telegram import adapter  # noqa: E402
from common import attachments, contacts  # noqa: E402

# What brin opens: the marker lines at the very end of a turn.
MARKER = re.compile(r"\[attachment: .+, id [0-9a-f-]{36}\]")


def _turn_text(msgs):
    source = (COMPONENT / "dispatch.py").read_text(encoding="utf-8")
    fn = next(n for n in ast.parse(source).body if getattr(n, "name", "") == "_turn_text")
    names = {"attachments": attachments}
    exec(compile(ast.Module([fn], []), "dispatch.py", "exec"), names)
    return names["_turn_text"](msgs)


def message(text, *numbers):
    files = [{"id": "00000000-0000-0000-0000-00000000000%d" % n, "filename": "photo-%d.jpg" % n,
              "content_type": "image/jpeg", "size_bytes": 1000} for n in numbers]
    lines = "\n".join(attachments.attachment_summary_line(f) for f in files)
    return types.SimpleNamespace(content="\n\n".join(x for x in (text, lines) if x),
                                 metadata={"attachments": files} if files else {})


@pytest.mark.parametrize("msgs, files", [
    ([message("look", 1)], 1),
    ([message("look", 1), message("what is it?")], 1),
    ([message("", 1), message("", 2), message("and this", 3)], 3),
    ([message("one"), message("two")], 0),
])
def test_every_file_is_named_once_at_the_end(msgs, files):
    lines, found = _turn_text(msgs).splitlines(), []
    while lines and MARKER.fullmatch(lines[-1]):
        found.append(lines.pop())
    assert len(found) == len(set(found)) == files


@pytest.mark.parametrize("heard", [True, False])
def test_a_sticker_is_answered_only_to_somebody_the_agent_hears(monkeypatch, heard):
    said = []
    monkeypatch.setattr(adapter, "_channel_id", lambda: "bot")
    monkeypatch.setattr(adapter, "deliver", lambda chat, text: said.append(chat))
    monkeypatch.setattr(contacts, "agent_for_sender", lambda *_a: "mia")
    monkeypatch.setattr(contacts, "admit", lambda ch, box, who, agent, trust: (heard and who == "7", "gate"))
    adapter._refuse(5, {"sticker": {}, "from": {"id": 7}})
    assert said == ([5] if heard else [])
