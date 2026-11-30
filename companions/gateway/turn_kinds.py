"""What kind of work a send on a session is (planner task 587).

A chat is shown as working while any send runs on its session. Most sends
are the person's turn; some are the node's own maintenance on that session
(the context handoff writes a summary before the session is reset). The page
should say which, so the person reads "Compacting context", not "Thinking",
and so the journal can tell them apart. The caller that starts a maintenance
send names it here for the duration of that send; anything unnamed is a turn.
No imports: the CLI backend and the handoff both read it.
"""
from contextlib import contextmanager

_KINDS: dict = {}


@contextmanager
def kind(session_id: str, name: str):
    _KINDS[session_id] = name
    try:
        yield
    finally:
        if _KINDS.get(session_id) == name:
            _KINDS.pop(session_id, None)


def kind_of(session_id: str):
    return _KINDS.get(session_id)
