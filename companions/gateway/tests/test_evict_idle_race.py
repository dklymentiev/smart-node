"""Evicting an idle session never forgets a turn that started during the kill.

80 guests on a 50-process pool: the gateway evicted mia's idle session, the guest's next
message arrived while the kill was awaited, the turn respawned the process, and then the
eviction forgot the session, new process included. The turn died with KeyError on its own
session id and the guest got "I could not answer". The kill is replaced here; the turn is
simulated inside it."""
import asyncio
import os

os.environ.setdefault("SMARTNODE_DB_DSN", "dbname=test-only")

import backends.cli_claude as c  # noqa: E402


class Proc:
    def __init__(self, pid, returncode=None):
        self.pid = pid
        self.returncode = returncode


def _reset():
    for d in (c._PROCESSES, c._SEND_LOCKS, c._SESSION_RUNTIME, c._SESSION_TYPES, c._LAST_USED):
        d.clear()


def _run(kill):
    async def go(sid, old):
        orig = c._kill_tree
        c._kill_tree = kill
        try:
            await c._evict_idle(sid, old)
        finally:
            c._kill_tree = orig
    return go


def test_a_turn_that_respawned_during_the_kill_keeps_its_process():
    _reset()
    old, new = Proc(1), Proc(2)
    c._PROCESSES["s"] = old
    c._SESSION_RUNTIME["s"] = "claude-cli"

    async def kill(sid, proc, reason, os_user=None):
        proc.returncode = -15
        c._PROCESSES[sid] = new          # the turn's retry respawned it

    asyncio.run(_run(kill)("s", old))
    assert c._PROCESSES["s"] is new
    assert c._SESSION_RUNTIME["s"] == "claude-cli"


def test_a_turn_that_took_the_lock_during_the_kill_is_left_alone():
    _reset()
    old = Proc(1)
    c._PROCESSES["s"] = old

    async def go():
        lock = asyncio.Lock()
        c._SEND_LOCKS["s"] = lock

        async def kill(sid, proc, reason, os_user=None):
            proc.returncode = -15
            await lock.acquire()          # the next message arrived

        await _run(kill)("s", old)
        assert "s" in c._PROCESSES and "s" in c._SEND_LOCKS
        lock.release()

    asyncio.run(go())


def test_an_idle_session_is_still_forgotten():
    _reset()
    old = Proc(1)
    c._PROCESSES["s"] = old
    c._SEND_LOCKS["s"] = asyncio.Lock()

    async def kill(sid, proc, reason, os_user=None):
        proc.returncode = -15

    asyncio.run(_run(kill)("s", old))
    assert "s" not in c._PROCESSES and "s" not in c._SEND_LOCKS
