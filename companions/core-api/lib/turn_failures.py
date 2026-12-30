"""What a chat shows when an answer did not come. The one place with these words.

The gateway and brin say which kind of failure it was (a code) and why (the reason);
neither writes a line for a person. A person reads one calm sentence. What only a
manager of the node can solve is said to a manager, with the way to solve it; anyone
else reads that the message is saved. The reason itself is shown to a manager, and
only while the node's debug mode is on (sn_config.node_control.debug). It is always
in the event journal (turn.failed).
"""
from __future__ import annotations

#: What everybody reads, and what is stored on the row.
PLAIN = "Could not answer. Your message is saved."

#: code -> (the sentence, what its button does, who reads it: "all" or "manager")
_KINDS = {
    "failed": (PLAIN, "retry", "all"),
    "too_long": ("This chat has grown too long. Start a new one to go on.", "new-chat", "all"),
    "agent_stopped": ("This agent is stopped.", "agent", "manager"),
    "spending_limit": ("The spending limit is reached.", "limits", "manager"),
    "time_limit": ("The answer took longer than the time limit allows.", "limits", "manager"),
}

#: A reason is a line, not a dump.
REASON_CHARS = 300


def stored(failure: dict | None) -> dict:
    """The failure as the row keeps it: a known code, a bounded reason."""
    f = failure or {}
    out = {"code": f.get("code") if f.get("code") in _KINDS else "failed"}
    if f.get("reason"):
        out["reason"] = str(f["reason"])[:REASON_CHARS]
    if f.get("until"):
        out["until"] = str(f["until"])[:40]
    return out


def shown(failure: dict | None, *, manager: bool = False) -> dict:
    """The failure as this reader sees it: {code, text, action} and, for the
    spending limit, when it resets. Never the reason (desk_rows adds it)."""
    f = stored(failure)
    text, action, reader = _KINDS[f["code"]]
    if reader == "manager" and not manager:
        return {"code": "failed", "text": PLAIN, "action": "retry"}
    out = {"code": f["code"], "text": text, "action": action}
    if f.get("until"):
        out["until"] = f["until"]
    return out
