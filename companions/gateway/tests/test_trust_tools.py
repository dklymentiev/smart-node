"""A turn asked for by somebody the node hardly trusts runs without shell, files and
administration, whatever the agent was granted. The runtime fixes its tools
when it starts, so a change of trust in one conversation starts it again."""
import asyncio
import json
import os

os.environ.setdefault("SMARTNODE_DB_DSN", "dbname=test-only")

import pytest  # noqa: E402

import backends.cli_claude as c  # noqa: E402
import sessions_v2_routes as routes  # noqa: E402

SERVERS = ["agents", "doci", "laptop-operator", "messaging", "reminders", "screenbox", "secrets"]


@pytest.fixture
def cwd(tmp_path, monkeypatch):
    (tmp_path / ".mcp.json").write_text(json.dumps({"mcpServers": {s: {} for s in SERVERS}}))
    monkeypatch.setattr(c, "_runtime_tools_off", lambda _cwd: [])
    return str(tmp_path)


@pytest.mark.parametrize("flint", [False, True])
def test_the_turn_gets_what_the_database_lets_it_use(cwd, flint):
    def tools(may):
        return set(c._agent_tools(cwd, flint=flint, may=may).split(","))
    assert {"Bash", "Read", "mcp__agents", "mcp__secrets", "mcp__screenbox"} <= tools(None)
    low = tools({"doci", "messaging", "fetch"})
    assert low - {c.FLINT_TOOL_SEARCH} == {"WebSearch", "WebFetch", "mcp__doci", "mcp__messaging"}
    assert "Bash" in tools({"bash"}) and "Read" not in tools({"bash"})
    # a server with no row in the catalogue is nobody's but an administrator's
    assert not {t for t in tools(set()) if t.startswith("mcp__")}


def test_the_database_is_asked_by_trust_and_its_silence_ends_the_turn(monkeypatch):
    asked = []
    monkeypatch.setattr(c.db, "query", lambda q, p=(), **kw: asked.append(p) or [("doci",)])
    assert c._turn_tools("full") is None and asked == []
    assert c._turn_tools("minimal") == {"doci"} and asked == [("minimal",)]

    def down(*a, **kw):
        raise RuntimeError("no database")
    monkeypatch.setattr(c.db, "query", down)
    with pytest.raises(RuntimeError):
        c._turn_tools("standard")


def test_the_runtime_is_started_with_that_list(cwd, monkeypatch):
    started = {}

    async def fake(*cmd, **kw):
        started["cmd"] = list(cmd)
        raise RuntimeError("stop here")
    monkeypatch.setattr(c.asyncio, "create_subprocess_exec", fake)
    monkeypatch.setattr(c, "_turn_tools", lambda trust: {"doci", "messaging", "doci_get"})
    monkeypatch.setattr(c.db, "query", lambda *a, **kw: [("doci",), ("doci_get",), ("doci_delete",), ("mesh_add",)])
    with pytest.raises(Exception):
        asyncio.run(c._spawn("m", None, cwd, {}, withhold="mcp__messaging__inbox_read", trust="minimal"))
    cmd = started["cmd"]
    assert cmd[cmd.index("--tools") + 1] == "mcp__doci,mcp__messaging"
    off = set(cmd[cmd.index("--disallowedTools") + 1].split(","))
    assert {"mcp__messaging__inbox_read", "mcp__agents", "mcp__secrets", "mcp__screenbox"} <= off
    # of a server it may use, a tool it may not (a guest deleted no document)
    assert "mcp__doci__doci_delete" in off and "mcp__doci__doci_get" not in off


def test_an_unknown_word_is_the_lowest_trust():
    assert [c._trust_of(m) for m in (None, {}, {"trust": "full"}, {"trust": "trusted"}, {"trust": "Full "}, {"trust": 1})] == \
        ["full", "full", "full", "trusted", "minimal", "minimal"]


def test_the_messaging_tool_learns_the_trust_with_and_without_a_chat():
    assert c._message_origin_env({"trust": "minimal"}) == {"SN_MESSAGE_ORIGIN_TRUST": "minimal"}
    env = c._message_origin_env({"trust": "standard", "conversation": "mia:desk:42"})
    assert (env["SN_MESSAGE_ORIGIN_TRUST"], env["SN_MESSAGE_ORIGIN_CONVERSATION"]) == ("standard", "desk:42")
    assert env["SN_MESSAGE_TURN_CONVERSATION"] == "desk:42"
    assert c._message_origin_env({"conversation": "mia:777001"})["SN_MESSAGE_TURN_CONVERSATION"] == "777001"
    # a wake names no conversation; a session that says nothing is the node's own
    wake = c._message_origin_env({"trust": "minimal", "conversation": "mia:runner-mia-9-1", "wake_desk": "42"})
    assert "SN_MESSAGE_TURN_CONVERSATION" not in wake
    # it names itself: the agent may be in several wakes at once
    assert wake["SN_MESSAGE_TURN_WAKE"] == "runner-mia-9-1" and "SN_MESSAGE_TURN_WAKE" not in env
    assert c._message_origin_env({})["SN_MESSAGE_ORIGIN_TRUST"] == "full"


class Backend:
    def __init__(self):
        self.closed = []

    async def close(self, sid):
        self.closed.append(sid)


def _apply(monkeypatch, meta, trust, opaque=True, fail=False):
    written, backend = [], Backend()

    def set_trust(sid, t):
        if fail:
            raise RuntimeError("no database")
        written.append(t)
    monkeypatch.setattr(routes.session_service, "set_trust", set_trust, raising=False)
    sess = {"metadata": meta, "is_opaque": opaque}
    asyncio.run(routes._apply_trust("s1", sess, backend, trust))
    return written, backend.closed, sess["metadata"].get("trust")


def test_a_change_of_trust_restarts_the_runtime(monkeypatch):
    assert _apply(monkeypatch, {"trust": "full"}, "minimal") == (["minimal"], ["s1"], "minimal")
    assert _apply(monkeypatch, {"trust": "minimal"}, "full") == (["full"], ["s1"], "full")
    assert _apply(monkeypatch, {}, "minimal") == (["minimal"], ["s1"], "minimal")


def test_the_same_trust_restarts_nothing(monkeypatch):
    assert _apply(monkeypatch, {"trust": "minimal"}, "minimal") == ([], [], "minimal")
    assert _apply(monkeypatch, {}, "full") == ([], [], None)
    assert _apply(monkeypatch, {"trust": "minimal"}, None) == ([], [], "minimal")


def test_a_trust_that_cannot_be_written_ends_the_turn(monkeypatch):
    with pytest.raises(RuntimeError):
        _apply(monkeypatch, {"trust": "full"}, "minimal", fail=True)


def test_the_wrapper_lets_through_every_name_the_gateway_says_the_turn_with():
    """The wrapper refuses a name it does not list and the agent does not start: on the
    stand (2026-12-23) no agent answered anybody."""
    import ast
    from pathlib import Path
    src = (Path(__file__).resolve().parents[2] / "gateway-ops/claude-agent-wrapper").read_text()
    names = next(ast.literal_eval(n.value.args[0]) for n in ast.parse(src).body if isinstance(n, ast.Assign)
                 and n.targets[0].id == "_FLINT_ENV_NAMES")
    said = set()
    for meta in ({}, {"trust": "minimal", "conversation": "mia:desk:42"}, {"conversation": "mia:777001"},
                 {"conversation": "mia:runner-mia-9-1", "wake_desk": "42"}):
        said |= set(c._message_origin_env(meta))
    said |= set(c._own_memory_env("flint-cli", "s1", {"trust": "minimal"}, None))
    assert len(said) == 7 and said <= set(names)


def test_no_turn_runs_on_the_agent_s_common_memory():
    """Seen on the stand (2026-12-23): Flint put "known facts" from other people's
    conversations, addresses included, into a guest's prompt."""
    def folder(**meta):
        return c._own_memory_env("flint-cli", "s1", meta, None).get("FLINT_DATA_DIR")
    one = folder(trust="minimal", conversation="mia:desk:1")
    assert one and one == folder(trust="standard", conversation="mia:desk:1")
    assert one != folder(trust="minimal", conversation="mia:desk:2")
    # the owner too: the memory is the node's, not the runtime's
    assert one == folder(trust="full", conversation="mia:desk:1") == folder(conversation="mia:desk:1")
    # two wakes of one agent share nothing
    wake = {"trust": "minimal", "conversation": "mia:runner-mia-9-1"}
    assert c._own_memory_env("flint-cli", "s1", wake, None) != c._own_memory_env("flint-cli", "s2", wake, None)
    # a conversation name is somebody's text, never a path
    assert folder(trust="minimal", conversation="mia:../../x").rsplit("/", 1)[0] == one.rsplit("/", 1)[0]
    assert c._own_memory_env("claude-cli", "s1", {"trust": "minimal"}, None) == {"CLAUDE_CODE_DISABLE_AUTO_MEMORY": "1"}
    assert c._own_memory_env("claude-cli", "s1", {}, None) == {"CLAUDE_CODE_DISABLE_AUTO_MEMORY": "1"}
