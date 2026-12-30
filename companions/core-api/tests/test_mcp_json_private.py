""".mcp.json carries server keys: other agents must not read it."""
import os
import pwd
import stat
import threading
from concurrent.futures import ThreadPoolExecutor

from lib import agent_fs


def test_mcp_json_is_not_world_readable_and_its_agent_gets_a_read_acl(tmp_path, monkeypatch):
    monkeypatch.setattr(agent_fs, "_agent_dir", lambda slug: tmp_path / slug)
    d = tmp_path / "mia"
    (d / "work").mkdir(parents=True)
    calls = []
    monkeypatch.setattr(agent_fs.subprocess, "run", lambda cmd, check: calls.append(cmd))
    target = agent_fs.write_mcp_json("mia", [{"slug": "screenbox", "transport": "http",
                                              "config": {"url": "http://x", "headers": {"X-API-Key": "k"}}}])
    mode = stat.S_IMODE(os.stat(target).st_mode)
    assert mode == 0o640
    me = pwd.getpwuid(os.getuid()).pw_name
    assert any(c[:4] == ["setfacl", "-m", f"u:{me}:r", "--"] and c[4].startswith(str(d / ".mcp.json.")) for c in calls)


def test_two_saves_at_once_do_not_take_each_others_file(tmp_path, monkeypatch):
    """Two agents saved at the same moment: each save rewrites every agent's .mcp.json,
    and one of them ended with HTTP 500."""
    monkeypatch.setattr(agent_fs, "_agent_dir", lambda slug: tmp_path / slug)
    d = tmp_path / "mia"
    (d / "work").mkdir(parents=True)
    both = threading.Barrier(2, timeout=5)

    def setfacl(cmd, check):
        if cmd[-1].endswith(".tmp"):
            both.wait()             # both have written, neither has replaced
            assert os.path.exists(cmd[-1])
            both.wait()
    monkeypatch.setattr(agent_fs.subprocess, "run", setfacl)
    with ThreadPoolExecutor(2) as ex:
        for f in [ex.submit(agent_fs.write_mcp_json, "mia", []) for _ in range(2)]:
            f.result()
    assert [p.name for p in d.iterdir() if p.is_file()] == [".mcp.json"]


def test_agent_folder_is_locked_to_its_agent_and_group(tmp_path, monkeypatch):
    """Four demo agents could not open their own folder (template mode 0750
    copied); with 0755 every agent read the others' prompts (2026-12-22)."""
    monkeypatch.setattr(agent_fs, "_agent_dir", lambda slug: tmp_path / slug)
    d = tmp_path / "buyer"
    (d / "work").mkdir(parents=True)
    os.chmod(d, 0o750)
    calls = []
    monkeypatch.setattr(agent_fs.subprocess, "run", lambda cmd, check: calls.append(cmd))
    agent_fs.write_mcp_json("buyer", [])
    assert stat.S_IMODE(os.stat(d).st_mode) == 0o2750
    me = pwd.getpwuid(os.getuid()).pw_name
    assert ["setfacl", "-m", f"u:{me}:rx", "--", str(d)] in calls
