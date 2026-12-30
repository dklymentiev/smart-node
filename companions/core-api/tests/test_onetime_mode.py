"""The one-time sign-in record is written 0644 and declared in permissions.list.

At 0664 it was group-writable, and the permissions stage of the next install refused the node
for a writable path it did not know (node update, 2026-12-21). Authum reads it as
"other" and removes it through the folder, so no write bit beyond the owner is needed."""
import os
import stat
from pathlib import Path

from routes import setup

LIST = Path(__file__).resolve().parents[3] / "bootstrap" / "permissions.list"


def test_the_record_is_not_writable_beyond_its_owner(tmp_path, monkeypatch):
    monkeypatch.setattr(setup, "ONETIME_FILE", str(tmp_path / "onetime.json"))
    setup.issue_onetime_signin("admin")
    mode = stat.S_IMODE(os.stat(tmp_path / "onetime.json").st_mode)
    assert mode == 0o644
    assert not mode & (stat.S_IWGRP | stat.S_IWOTH)


def test_the_path_is_declared_with_the_same_mode():
    rows = [l.split() for l in LIST.read_text().splitlines() if l.startswith("/var/lib/smart-node/authum/auth/onetime.json")]
    assert len(rows) == 1
    assert rows[0][3] == "0644"
