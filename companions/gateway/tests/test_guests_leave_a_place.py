"""Guests never take the last place of the node, and the owner never stands behind them.

A chat turn of anybody was "a person": a room of guests could hold every process, and the
owner waited in one line with them.
"""
import asyncio
import os
import sys

import pytest

os.environ.setdefault("SMARTNODE_DB_DSN", "dbname=test-only")
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from backends import cli_claude as c  # noqa: E402
from test_person_waits_calmly import _full_node  # noqa: E402


def who(trust, kind="person"):
    return {"session_type": kind, "trust": trust}


OWNER, GUEST, CONTACT, EMPLOYEE, MAIL = (who("full"), who("minimal"), who("known"), who("standard"),
                                         who("minimal", "background"))


@pytest.fixture(autouse=True)
def clean(monkeypatch):
    monkeypatch.setattr(c, "SPAWN_POLL_S", 0.005)
    monkeypatch.setattr(c, "SPAWN_GRACE_SEC", 0)
    yield
    assert c._SPAWN_QUEUE == [] and c._OUTSIDE_QUEUE == [], "nobody is left standing in line"
    for kept in (c._PROCESSES, c._SEND_LOCKS, c._SESSION_TYPES):
        kept.clear()


def node(monkeypatch, working, cap, slots=1):
    """A node where these sessions are in the middle of a turn."""
    _full_node(monkeypatch, {sid: float(i) for i, sid in enumerate(working)})
    monkeypatch.setenv("SN_CLI_MAX_PROCS", str(cap))
    monkeypatch.setenv("SN_CLI_PERSON_SLOTS", str(slots))
    c._SESSION_TYPES.update({sid: c._place_of(m) for sid, m in working.items()})


async def talk(*sids):
    for sid in sids:
        c._SEND_LOCKS[sid] = asyncio.Lock()
        await c._SEND_LOCKS[sid].acquire()


async def start(sid, meta):
    """A turn as the route runs it: it holds the lock of its session from the beginning."""
    await talk(sid)
    return await c.ClaudeCliBackend()._start(sid, {"model": "claude-cli/x", "metadata": meta}, False)


def end(sid):
    c._PROCESSES.pop(sid)
    c._SEND_LOCKS.pop(sid, None)


def test_who_counts_as_a_person_with_an_account():
    assert [c._place_of(m) for m in (OWNER, EMPLOYEE, GUEST, CONTACT, MAIL, {"session_type": "person"}, None)] == \
        ["person", "person", "outsider", "outsider", "background", "person", "background"]


def test_the_last_place_waits_for_the_owner_and_no_guest_is_lost(monkeypatch):
    node(monkeypatch, {"g0": GUEST, "g1": CONTACT}, cap=3)

    async def go():
        await talk("g0", "g1")
        late = [asyncio.create_task(start(s, GUEST)) for s in ("g2", "g3")]
        await asyncio.sleep(0.04)
        assert set(c._PROCESSES) == {"g0", "g1"}, "two guests talk, the third place stays free"
        assert await start("owner", OWNER) is None, "the owner starts at once"
        end("g0")
        await asyncio.sleep(0.04)
        assert "g2" in c._PROCESSES and "g3" not in c._PROCESSES
        end("g1")
        said = await asyncio.gather(*late)
        assert all("free process" in s for s in said), "both waited and both got their turn"
    asyncio.run(go())


def test_guests_and_mail_together_leave_the_place(monkeypatch):
    node(monkeypatch, {"g0": GUEST, "m0": MAIL}, cap=3)

    async def go():
        await talk("g0", "m0")
        with pytest.raises(c.SpawnCapReached):
            await start("m1", MAIL)
        await start("employee", EMPLOYEE)
    asyncio.run(go())


def test_the_owner_goes_before_guests_who_came_earlier(monkeypatch):
    node(monkeypatch, {"o1": OWNER, "o2": OWNER}, cap=2)

    async def go():
        await talk("o1", "o2")
        guest = asyncio.create_task(start("guest", GUEST))
        await asyncio.sleep(0.02)
        owner = asyncio.create_task(start("o3", OWNER))
        await asyncio.sleep(0.02)
        assert c._SPAWN_QUEUE == ["o3"] and c._OUTSIDE_QUEUE == ["guest"]
        end("o1")
        await asyncio.sleep(0.04)
        assert owner.done() and not guest.done()
        end("o2")
        await asyncio.gather(owner, guest)
    asyncio.run(go())


def test_a_silent_guest_gives_the_place_to_the_next_and_the_owner_keeps_his(monkeypatch):
    node(monkeypatch, {"owner": OWNER, "silent": GUEST, "talking": GUEST}, cap=3)

    async def go():
        await talk("talking")
        await start("next", GUEST)
        assert set(c._PROCESSES) == {"owner", "talking", "next"}
    asyncio.run(go())


def test_a_node_that_keeps_nothing_for_people_keeps_nothing(monkeypatch):
    node(monkeypatch, {"g0": GUEST, "g1": GUEST}, cap=3, slots=0)

    async def go():
        await talk("g0", "g1")
        await start("g2", GUEST)
    asyncio.run(go())
