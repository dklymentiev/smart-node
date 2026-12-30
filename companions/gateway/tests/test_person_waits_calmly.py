"""A person waits, the node gets over it by itself.

At the process cap a 7th person was refused at once and read "This turn ended with an
error before an answer was ready". Now a person's turn stands in line for a free
process, first come first served; a turn that did nothing is tried once more; one that
had called a tool never is.
"""
import asyncio
import os
import sys

import pytest

os.environ.setdefault("SMARTNODE_DB_DSN", "dbname=test-only")
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import sessions_v2_routes as routes  # noqa: E402
from backends import BackendResponse  # noqa: E402
from backends import cli_claude as c  # noqa: E402

PERSON = {"model": "claude-cli/x", "metadata": {"session_type": "person"}}
BACKGROUND = {"model": "claude-cli/x", "metadata": {"session_type": "background"}}


class Node(c.ClaudeCliBackend if hasattr(c, "ClaudeCliBackend") else object):
    """Two processes at most; create() is the only thing replaced."""

    def __init__(self, cap=2):
        self.cap, self.live, self.order = cap, 0, []

    async def create(self, session_id, model, system_prompt=None, metadata=None, resume=False):
        if self.live >= self.cap:
            raise c.SpawnCapReached("agent spawn cap reached (%d/%d live)" % (self.live, self.cap))
        self.live += 1
        self.order.append(session_id)


@pytest.fixture(autouse=True)
def fast(monkeypatch):
    monkeypatch.setattr(c, "SPAWN_POLL_S", 0.005)
    c._SPAWN_QUEUE.clear()
    c._INTERRUPTS.clear()
    yield
    assert c._SPAWN_QUEUE == [], "nobody is left standing in line"


def test_the_seventh_person_waits_and_is_answered_in_turn():
    async def go():
        node = Node(cap=2)
        turns = [asyncio.create_task(node._start("p%d" % i, PERSON, False)) for i in range(5)]
        await asyncio.sleep(0.03)
        assert node.order == ["p0", "p1"] and not any(t.done() for t in turns[2:])
        for _ in range(3):
            node.live -= 1
            await asyncio.sleep(0.03)
        said = await asyncio.gather(*turns)
        assert node.order == ["p0", "p1", "p2", "p3", "p4"], "first come, first served"
        assert said[0] is None and "free process" in said[4] and "2/2" in said[2]
    asyncio.run(go())


def test_background_work_is_refused_at_once_as_before():
    async def go():
        with pytest.raises(c.SpawnCapReached):
            await Node(cap=0)._start("b", BACKGROUND, False)
    asyncio.run(go())


def test_the_wait_has_an_end(monkeypatch):
    monkeypatch.setattr(c, "SPAWN_WAIT_S", 0.03)

    async def go():
        with pytest.raises(c.SpawnCapReached):
            await Node(cap=0)._start("p", PERSON, False)
    asyncio.run(go())


def test_stop_ends_the_wait():
    async def go():
        turn = asyncio.create_task(Node(cap=0)._start("p", PERSON, False))
        await asyncio.sleep(0.02)
        c._INTERRUPTS["p"] = {"by": "user:guest"}
        with pytest.raises(c._StoppedWaiting):
            await turn
    asyncio.run(go())


def test_the_chat_sees_the_wait_and_its_stop_reaches_the_turn(monkeypatch):
    """No process yet, so the chat did not know its turn: it said "Thinking", and Stop
    answered "no turn in flight" (seen on a stand, 2026-12-24)."""
    monkeypatch.setattr(c, "SPAWN_SAY_S", 0.01)
    monkeypatch.setattr(c, "_journal_desk_work", lambda *a: None)
    chat = {**PERSON, "metadata": {"session_type": "person", "conversation": "mia:desk:d-1"}}

    async def go():
        monkeypatch.setitem(c._TURN_STARTED, "p", c.time.monotonic())
        node = Node(cap=0)
        turn = asyncio.create_task(node._start("p", chat, False))
        await asyncio.sleep(0.04)
        seen = c.get_desk_activity("d-1")
        assert seen["in_progress"] and seen["phase"] == "waiting" and seen["agent"] == "mia"
        assert c.desk_session_in_flight("d-1") == "p"
        node.cap = 1
        await turn
        assert c.get_desk_activity("d-1").get("phase") is None
    try:
        asyncio.run(go())
    finally:
        c._SESSION_CONVERSATION.pop("p", None)


class Backend:
    def __init__(self, *ends):
        self.ends, self.sent = list(ends), 0

    async def send(self, session_id, history, content):
        self.sent += 1
        end = self.ends.pop(0)
        if isinstance(end, Exception):
            raise end
        return end


OK = BackendResponse(content="Ten percent.")
OVERLOADED = BackendResponse(content="", failed="API Error: 529 overloaded")
STALL = RuntimeError("flint turn failed (stall): provider silent")


def _ask(backend, sess=PERSON):
    return asyncio.run(routes._ask_backend("s", sess, backend, [], "hi"))


@pytest.mark.parametrize("first", [OVERLOADED, STALL])
def test_a_turn_that_did_nothing_is_tried_once_more(first):
    b = Backend(first, BackendResponse(content="Ten percent."))
    got = _ask(b)
    assert b.sent == 2 and got.content == "Ten percent." and "second try after" in got.trouble


def test_once_more_is_once():
    b = Backend(STALL, STALL, OK)
    with pytest.raises(RuntimeError):
        _ask(b)
    assert b.sent == 2


def test_a_turn_that_had_called_a_tool_is_never_run_again():
    failed = BackendResponse(content="", failed="API Error: 529", tool_calls=[{"name": "sell"}])
    b = Backend(failed, OK)
    assert _ask(b) is failed and b.sent == 1
    acted = RuntimeError("stall")
    acted.acted = True
    b = Backend(acted, OK)
    with pytest.raises(RuntimeError):
        _ask(b)
    assert b.sent == 1


@pytest.mark.parametrize("why, code", [
    (c.TurnLimitExceeded("s", 60), "time_limit"),
    (routes.model_door.Refused("agent_stopped", "agent milo is stopped"), "agent_stopped"),
    (routes.model_door.Refused("budget", "spent", 402, {"reset_at": "2026-12-25T00:00:00Z"}), "spending_limit"),
    ("Prompt is too long", "too_long"),
    (c.SpawnCapReached("6/6"), "failed"),
])
def test_what_a_retry_cannot_solve_is_named_and_not_retried(why, code):
    f = routes._failure(why)
    assert f["code"] == code and f["reason"]
    assert ("until" in f) == (code == "spending_limit")
    end = why if isinstance(why, Exception) else BackendResponse(content="", failed=why)
    b = Backend(end, OK)
    if isinstance(why, Exception):
        with pytest.raises(type(why)):
            _ask(b)
    else:
        _ask(b)
    assert b.sent == 1


def test_background_turns_are_left_to_their_caller():
    b = Backend(OVERLOADED, OK)
    assert _ask(b, BACKGROUND) is OVERLOADED and b.sent == 1


# -- The line is for a full node only ---------------------------------

def test_with_room_people_start_side_by_side():
    class Slow(Node):
        now = most = 0

        async def create(self, *a, **k):
            await super().create(*a, **k)
            self.now += 1
            self.most = max(self.most, self.now)
            await asyncio.sleep(0.02)
            self.now -= 1

    async def go():
        node = Slow(cap=10)
        said = await asyncio.gather(*(node._start("p%d" % i, PERSON, False) for i in range(6)))
        assert node.most == 6, "one start at a time holds up the whole node"
        assert said == [None] * 6
    asyncio.run(go())


def _full_node(monkeypatch, last_used):
    """A real create() on a node whose places are all taken by idle people."""
    class Proc:
        pid, returncode = 1, None

    async def kill(sid, proc, reason, os_user=None):
        proc.returncode = -15

    async def spawn(*a, **k):
        return Proc()

    async def quiet(*a):
        return None
    for table in (c._PROCESSES, c._SEND_LOCKS, c._LAST_USED, c._SESSION_TYPES):
        table.clear()
    for sid, used in last_used.items():
        c._PROCESSES[sid], c._LAST_USED[sid], c._SESSION_TYPES[sid] = Proc(), used, "person"
    monkeypatch.setenv("SN_CLI_MAX_PROCS", str(len(last_used)))
    for name, fake in (("_kill_tree", kill), ("_spawn", spawn), ("_read_stderr_bg", quiet),
                       ("start_idle_sweeper", lambda: None), ("_get_lock", asyncio.Lock),
                       ("_resolve_cwd", lambda m: "/tmp"), ("_runas_user", lambda m: None),
                       ("_provider_env", lambda p: {}), ("_message_origin_env", lambda m: {}),
                       ("_person_tz_env", lambda v: {}), ("_own_memory_env", lambda *a: {})):
        monkeypatch.setattr(c, name, fake)


def test_the_place_is_taken_from_who_was_silent_longest(monkeypatch):
    _full_node(monkeypatch, {"first-but-talking": 100.0, "silent": 1.0, "recent": 50.0})
    monkeypatch.setattr(c, "SPAWN_GRACE_SEC", 0)
    asyncio.run(c.ClaudeCliBackend().create("new", "claude-cli/x", metadata=PERSON["metadata"]))
    assert "silent" not in c._PROCESSES
    assert {"first-but-talking", "recent", "new"} <= set(c._PROCESSES)
    c._PROCESSES.clear()


def test_who_has_a_process_lets_the_next_one_through_at_once(monkeypatch):
    _full_node(monkeypatch, {"idle": 1.0})
    monkeypatch.setattr(c, "SPAWN_GRACE_SEC", 0.2)

    async def go():
        c._SPAWN_QUEUE[:] = ["new", "next"]
        task = asyncio.create_task(c.ClaudeCliBackend().create("new", "claude-cli/x", metadata=PERSON["metadata"]))
        await asyncio.sleep(0.05)
        assert c._SPAWN_QUEUE == ["next"] and not task.done()
        await task
        c._SPAWN_QUEUE.clear()
    asyncio.run(go())
    c._PROCESSES.clear()


# -- The total cap holds for background work too ----------------------

def _background(monkeypatch, last_used, background=(), talking=(), person_slots=1):
    """A background start on a full node; who is left, or the refusal."""
    _full_node(monkeypatch, last_used)
    monkeypatch.setenv("SN_CLI_PERSON_SLOTS", str(person_slots))
    monkeypatch.setattr(c, "SPAWN_GRACE_SEC", 0)

    async def go():
        for sid in background:
            c._SESSION_TYPES[sid] = "background"
        for sid in talking:
            c._SEND_LOCKS[sid] = asyncio.Lock()
            await c._SEND_LOCKS[sid].acquire()
        await c.ClaudeCliBackend().create("mail", "claude-cli/x", metadata=BACKGROUND["metadata"])
    try:
        asyncio.run(go())
        return {s for s, p in c._PROCESSES.items() if p.returncode is None}
    finally:
        c._PROCESSES.clear()
        c._SEND_LOCKS.clear()


def test_background_work_keeps_to_the_total_cap(monkeypatch):
    left = _background(monkeypatch, {"silent": 1.0, "recent": 50.0, "newest": 60.0})
    assert left == {"recent", "newest", "mail"}, "four processes lived on three places"


def test_background_work_takes_the_place_of_background_work_first(monkeypatch):
    left = _background(monkeypatch, {"silent": 1.0, "old-mail": 50.0, "recent": 60.0}, background=["old-mail"])
    assert left == {"silent", "recent", "mail"}


def test_background_work_never_takes_a_running_turn(monkeypatch):
    with pytest.raises(c.SpawnCapReached):
        _background(monkeypatch, {"a": 1.0, "b": 2.0}, talking=["a", "b"])


def test_over_its_own_ceiling_background_work_costs_no_person_a_place(monkeypatch):
    killed = []
    real = c._evict_idle

    async def watched(sid, proc):
        killed.append(sid)
        await real(sid, proc)
    monkeypatch.setattr(c, "_evict_idle", watched)
    with pytest.raises(c.SpawnCapReached):
        _background(monkeypatch, {"guest": 1.0, "mail-1": 2.0, "mail-2": 3.0}, background=["mail-1", "mail-2"], talking=["mail-1", "mail-2"])
    assert killed == []


def test_the_chat_never_reads_idle_between_the_two_tries(monkeypatch):
    """It did for three seconds: the turn was taken for ended, a wake started beside it, and Stop
    found nothing to stop."""
    monkeypatch.setattr(c, "_journal_desk_work", lambda *a: None)
    monkeypatch.setattr(c, "turn_limit_seconds", lambda _s: 60)
    seen, ends = [], [OVERLOADED, OK]

    class Turns(Node):
        async def _send_locked(self, session_id, history, message):
            await asyncio.sleep(0.01)
            return ends.pop(0)

    async def go():
        turn = asyncio.create_task(routes._ask_backend("s", PERSON, Turns(), [], "hi"))
        await asyncio.sleep(0)
        while not turn.done():
            seen.append("s" in c._TURN_STARTED)
            await asyncio.sleep(0)
        return await turn
    assert asyncio.run(go()).content == "Ten percent." and not ends
    assert all(seen[:-1])
