"""Whose request a turn serves, as one word (sn_core.message_trust, wake_trust).

full, trusted: an administrator, or the node itself: the turn sees all the agent has.
standard, known, minimal: anybody else: the turn sees only its own conversation.
Which tools each may use is in the database: sn_core.turn_tools."""

LEVELS = ("minimal", "known", "standard", "trusted", "full")


def level(value, default="full"):
    """A level the node knows; an unknown word is the lowest, never the highest."""
    if value is None:
        return default
    return value if value in LEVELS else "minimal"


def sees_all(trust) -> bool:
    return trust in ("trusted", "full")


def conversation_of(conversation_id):
    """The conversation a turn may name as its own, or None. A wake's id names the wake;
    core-api takes a wake's conversation from the messages the wake was given."""
    cid = str(conversation_id or "").strip()
    return None if not cid or cid.startswith("runner-") else cid
