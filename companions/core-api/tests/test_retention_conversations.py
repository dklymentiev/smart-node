"""The nightly retention clears Flint's folder of a conversation nobody uses any more."""
import importlib.util
import os
import time
from pathlib import Path

SRC = Path(__file__).resolve().parents[2] / "node-ops/retention.py"


def test_old_conversation_folders_go_and_nothing_else(tmp_path, monkeypatch):
    spec = importlib.util.spec_from_file_location("retention", SRC)
    r = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(r)
    monkeypatch.setattr(r, "HOMES_ROOT", str(tmp_path / "homes"))
    flint = tmp_path / "homes" / "agent-mia" / ".flint"
    conv = flint / "conversations"
    long_ago = time.time() - 40 * 86400

    def put(path, old):
        path.mkdir(parents=True)
        (path / "x.db").write_text("x")
        for p in (path / "x.db", path):
            os.utime(p, (long_ago, long_ago) if old else None)
        return path
    old, new = put(conv / ("a" * 32), True), put(conv / ("b" * 32), False)
    # an old folder with one fresh file is in use
    used = put(conv / ("c" * 32), True)
    (used / "x.db").write_text("y")
    memory, stray = put(flint / "memory", True), put(conv / "notes", True)
    outside = put(tmp_path / "outside", True)
    (conv / ("d" * 32)).symlink_to(outside)
    # an agent that points its whole folder elsewhere
    evil = tmp_path / "homes" / "agent-evil" / ".flint"
    evil.mkdir(parents=True)
    target = put(tmp_path / "victim" / ("e" * 32), True)
    (evil / "conversations").symlink_to(target.parent)

    assert r.prune_flint_conversations() == (1, 2)
    assert not old.exists()
    assert all(p.exists() for p in (new, used, memory, stray, outside, target))
