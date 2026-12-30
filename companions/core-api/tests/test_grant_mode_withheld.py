"""A grant's mode decides which document tools the model is offered.

The document server is one node-wide process with no per-agent identity, so
"doci: r--" was a label only: a seller on r-- rewrote the menu with invented
prices (demo node, 2026-12-21).
"""
import json

from routes import agents


def test_read_only_hides_every_write_and_delete_tool():
    hidden = agents._withheld_by_grant({"doci": "r--"})
    assert "mcp__doci__doci_update" in hidden and "mcp__doci__doci_create" in hidden
    assert "mcp__doci__doci_delete" in hidden
    assert "mcp__doci__doci_get" not in hidden and "mcp__doci__doci_search" not in hidden


def test_reading_the_drive_does_not_offer_writing_to_it():
    hidden = agents._withheld_by_grant({"gdrive": "r--"})
    assert "mcp__gdrive__gdrive_sheet_write_range" in hidden and "mcp__gdrive__gdrive_upload_file" in hidden
    assert not {"mcp__gdrive__gdrive_read_sheet", "mcp__gdrive__gdrive_list_files"} & set(hidden)
    assert agents._withheld_by_grant({"gdrive": "rw-"}) == []


def test_write_without_delete_keeps_writing_and_hides_delete():
    assert agents._withheld_by_grant({"doci": "rw-"}) == ["mcp__doci__doci_delete"]


def test_full_mode_and_no_grant_hide_nothing():
    assert agents._withheld_by_grant({"doci": "rwd"}) == []
    assert agents._withheld_by_grant({"planner": "rw-"}) == []


def test_regenerate_writes_by_grant_and_keeps_the_owners_list(tmp_path, monkeypatch):
    monkeypatch.setattr(agents, "AGENTS_ROOT", tmp_path)
    d = tmp_path / "zoe"
    d.mkdir()
    (d / "grants.json").write_text(json.dumps({"grants": {"doci": "r--"}}))
    (d / "withheld-tools.json").write_text(json.dumps({"tools": ["mcp__screenbox"]}))
    agents._write_withheld_by_grant("zoe", ["Bash"])
    data = json.loads((d / "withheld-tools.json").read_text())
    assert data["tools"] == ["mcp__screenbox"]
    assert "mcp__doci__doci_update" in data["by_grant"]
    # the mode widened: the write tools come back
    (d / "grants.json").write_text(json.dumps({"grants": {"doci": "rwd"}}))
    agents._write_withheld_by_grant("zoe", ["Bash"])
    assert json.loads((d / "withheld-tools.json").read_text())["by_grant"] == []


def test_the_runtimes_own_tools_need_a_grant():
    """A seller had a shell and the disk whatever its grants said."""
    everything = ["Bash", "Read", "Glob", "Grep", "LS", "Write", "Edit", "WebSearch", "WebFetch"]
    assert agents._runtime_tools_off({"doci": "r--"}) == everything
    assert agents._runtime_tools_off({"bash": "rwd", "fs": "rwd", "fetch": "rw-"}) == []
    assert agents._runtime_tools_off({"bash": "r--", "fetch": "r--", "fs": "r--"}) == ["Write", "Edit"]
    assert agents._runtime_tools_off({"bash": "---"}) == everything


def test_the_owners_list_can_change_without_giving_a_shell_back(tmp_path, monkeypatch):
    monkeypatch.setattr(agents, "AGENTS_ROOT", tmp_path)
    (tmp_path / "zoe").mkdir()
    agents._write_withheld_by_grant("zoe", ["Bash"])
    data = json.loads((tmp_path / "zoe" / "withheld-tools.json").read_text())
    assert data == {"tools": [], "by_grant": [], "runtime_off": ["Bash"]}


def test_an_agent_without_a_shell_is_not_told_to_run_commands():
    people = [{"name": "Sam", "handle": "sam", "channels": ["telegram"]}]
    without = agents.agent_fs.compose_claude_md("You sell coffee.", people=people, shell=False)
    assert "/srv/tools/" not in without and "send_message(to=" in without
    assert "cannot open attached files" in without
    with_shell = agents.agent_fs.compose_claude_md("You run the node.", people=people)
    assert "attachment-read.py" in with_shell and "comm.sh send" in with_shell
