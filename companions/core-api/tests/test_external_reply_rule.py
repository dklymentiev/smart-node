"""An agent with its own address is told to keep internals out of replies to
people outside the team (demo node 2026-12-21: "the sheet is behind a 401")."""
from lib import agent_fs


def test_agent_with_an_address_is_told_to_keep_internals_out():
    body = agent_fs.compose_claude_md(
        "You sell coffee.", channels=[{"channel": "email", "instance_ref": "mia@x.test", "enabled": True}])
    assert "error messages and codes" in body


def test_agent_without_an_address_gets_no_such_section():
    body = agent_fs.compose_claude_md("You sell coffee.", channels=[])
    assert "error messages and codes" not in body
