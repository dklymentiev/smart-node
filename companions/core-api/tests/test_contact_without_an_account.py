"""Somebody the node knows but who has no account gets a guest's tools.

A contact writing through a channel that proves the sender (Telegram, signed mail) was
trusted like an employee, and an employee's turn may use the shell. From the shell the
agent can read other people's chats. The contact is still known: their mail is not a
stranger's, and the turn sees their conversation.
"""

from __future__ import annotations

import uuid

import pytest

from test_trust_and_strangers import (_q, arrives, as_, link, pending, person, quiet,  # noqa: F401
                                      sql, status, trust)

SHELL = {"bash", "fs", "read_file", "write_file", "edit_file"}


def tools(sql, level):
    return set(sql(f"SELECT string_agg(name, ',') FROM sn_core.turn_tools({_q(level)})").split(","))


@pytest.fixture(scope="module", autouse=True)
def catalogue(sql):
    """The rows the test is about, whatever the seed brought."""
    for name in sorted(SHELL | {"messaging"}):
        sql(f"INSERT INTO sn_core.tools (name, kind, title) SELECT {_q(name)}, 'builtin', {_q(name)} "
            f"WHERE NOT EXISTS (SELECT 1 FROM sn_core.tools WHERE name = {_q(name)})")


def contact(sql, address, channel):
    found = sql("INSERT INTO sn_config.contacts (tenant_id, kind, display_name, enabled) "
                f"SELECT min(id), 'person', {_q('c' + uuid.uuid4().hex[:8])}, true FROM sn_config.tenants RETURNING id")
    link(sql, found, address, channel)
    return int(found)


@pytest.mark.parametrize("channel, proof", [("telegram", None), ("email", "dkim")])
def test_a_contact_without_an_account_gets_no_shell_and_no_files(sql, channel, proof):
    address = uuid.uuid4().hex[:8] + ("@partner.test" if channel == "email" else "")
    contact(sql, address, channel)
    level = trust(sql, arrives(sql, address, "permother@cafe.test", channel=channel, proof=proof))
    assert level == "known"
    assert not tools(sql, level) & SHELL
    assert tools(sql, level) == tools(sql, "minimal") and "messaging" in tools(sql, level)


def test_an_employee_and_the_owner_keep_what_they_had(sql):
    for role, expected in (("user", "standard"), ("admin", "trusted")):
        who, address = person(sql, role), uuid.uuid4().hex[:8]
        link(sql, who["contact"], address, "telegram")
        level = trust(sql, arrives(sql, address, "bot", channel="telegram"))
        assert level == expected and SHELL <= tools(sql, level)


def test_a_known_contact_is_not_a_stranger(sql, as_):
    """permadmin takes no strangers: a stranger's letter is blocked, a contact's wakes it."""
    address = uuid.uuid4().hex[:8] + "@partner.test"
    found = contact(sql, address, "email")
    sql("INSERT INTO sn_config.agent_contacts (agent_id, contact_id, allowed_channels) "
        f"SELECT a.id, {found}, ARRAY(SELECT id FROM sn_config.channels) FROM sn_config.agents a WHERE a.slug = 'permadmin'")
    mid = arrives(sql, address, "permadmin@cafe.test", proof="dkim")
    waits = pending(as_, "permadmin")
    assert status(sql, mid) != "blocked"
    assert mid in waits["pending_ids"] and waits["next_wake"]["trust"] == "known"


def test_the_level_has_its_place_and_travels_with_the_request(sql):
    lower = lambda a, b: sql(f"SELECT sn_core.lower_trust({_q(a)}, {_q(b)})")  # noqa: E731
    order = ["minimal", "known", "standard", "trusted", "full"]
    for i, a in enumerate(order):
        for j, b in enumerate(order):
            assert lower(a, b) == order[min(i, j)], (a, b)
    # a letter to a colleague written in the contact's turn
    mid = sql("SET search_path TO sn_core, sn_config, public; "
              "INSERT INTO sn_core.messages (channel_type, channel_id, external_id, direction, sender, recipient, "
              " content, metadata, tenant_id) SELECT 'internal', 'permadmin', "
              f"{_q(uuid.uuid4())}, 'inbound', 'permother', 'permadmin', 'asks', '{{\"trust\": \"known\"}}', min(id) "
              "FROM sn_config.tenants RETURNING id")
    assert trust(sql, mid, "wake_trust") == "known"


def test_the_contacts_turn_is_held_to_its_own_conversation(sql):
    got = sql("SELECT sn_core.open_turn('permother', NULL, 'telegram:42', 'known')")
    assert got == "{telegram:42}"


def test_every_service_knows_the_level():
    """An unknown word is the lowest level: a service left behind would call a contact a stranger."""
    import re

    from disposable_pg import ROOT
    for path, line in (("brin/core/trust.py", r"^LEVELS = .*"), ("communication/common/db.py", r"^TRUST = .*")):
        found = re.search(line, (ROOT / "companions" / path).read_text(), re.M).group(0)
        assert re.findall(r'"(\w+)"', found) == ["minimal", "known", "standard", "trusted", "full"], path
