"""The outgoing gate (CONTACT_GATE=on) and those the node itself let in.

A stranger woke an agent that accepts strangers, and the answer was held back; "could not answer"
was held back for everybody.
"""
import sys
import uuid

import pytest

from disposable_pg import ROOT
from test_trust_and_strangers import _q, sql  # noqa: F401

sys.path.insert(0, str(ROOT / "companions/communication"))
from common import contacts  # noqa: E402

OPEN, CLOSED = "permother", "permadmin"      # accepts strangers, and does not


@pytest.fixture(autouse=True)
def gate(sql, monkeypatch):  # noqa: F811
    from db import cursor

    def query(q, params=(), fetch=False):
        with cursor(commit=True) as cur:
            cur.execute(q, params)
            return [tuple(r.values()) for r in cur.fetchall()] if fetch else None
    monkeypatch.setattr(contacts.db, "query", query)


def letter(sql, agent, sender, tag=None):  # noqa: F811
    mid = sql("INSERT INTO sn_core.messages (channel_type, external_id, direction, sender, recipient, content, "
              f" metadata, tenant_id) SELECT 'email', {_q(uuid.uuid4())}, 'inbound', {_q(sender)}, "
              f" {_q(agent + '@cafe.test')}, 'hello', '{{}}', min(id) FROM sn_config.tenants RETURNING id")
    if tag:
        sql(f"UPDATE sn_core.message_state SET tags = ARRAY[{_q(tag)}] WHERE message_id = {mid}")
    return int(mid)


def may_write(agent, to):
    return contacts.decide("email", agent + "@cafe.test", to, agent=agent)[0]


def test_a_stranger_who_was_let_in_is_answered(sql):  # noqa: F811
    letter(sql, OPEN, "ann@x.test")
    letter(sql, CLOSED, "ann@x.test")
    assert may_write(OPEN, "Ann <ANN@x.test>")
    assert not may_write(OPEN, "bob@x.test"), "nobody is written to first"
    assert not may_write(CLOSED, "ann@x.test")


@pytest.mark.parametrize("tag", [contacts.HELD_TOLD_TAG, "failed-told"])
@pytest.mark.parametrize("enabled", ["true", "false"])
def test_a_notice_reaches_the_writer_of_the_message_only(sql, tag, enabled):  # noqa: F811
    mine, closed = letter(sql, OPEN, "eve@x.test", tag), letter(sql, CLOSED, "eve@x.test", tag)
    untold = letter(sql, OPEN, "eve@x.test")
    sql(f"UPDATE sn_config.agents SET enabled = {enabled}")
    try:
        def notice(about, to="eve@x.test", agent=OPEN):
            return contacts.decide_held_notice("email", to, {
                "source": contacts.HELD_NOTICE_SOURCE, "about_message_id": about, "agent": agent})[0]
        assert notice(mine)
        assert not notice(mine, to="bob@x.test") and not notice(untold)
        assert not notice(closed, agent=CLOSED)
    finally:
        sql("UPDATE sn_config.agents SET enabled = true")
