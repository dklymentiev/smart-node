"""Task 6766: a mailbox core-api made for an agent is read and sent from like an
installed one. Both the poller and the sender take passwords from the
installer's file and from the node's own, and the node's own win."""
import importlib
import os
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))


def _load(module, tmp_path, monkeypatch):
    installed = tmp_path / "agent-accounts.env"
    provisioned = tmp_path / "provisioned-accounts.env"
    installed.write_text("PW_hello_cafe_example=old\nPW_owner_cafe_example=keep\n")
    provisioned.write_text("PW_hello_cafe_example=new\nPW_mia_cafe_example=mia-pass\n")
    monkeypatch.setenv("AGENT_ACCOUNTS_FILE", str(installed))
    monkeypatch.setenv("AGENT_PROVISIONED_FILE", str(provisioned))
    m = importlib.import_module(module)
    m = importlib.reload(m)
    return m._passwords()


def _check(p):
    assert p["PW_mia_cafe_example"] == "mia-pass"
    assert p["PW_owner_cafe_example"] == "keep"
    assert p["PW_hello_cafe_example"] == "new"


def test_poller_reads_the_node_made_mailboxes(tmp_path, monkeypatch):
    _check(_load("poll_mailboxes", tmp_path, monkeypatch))


def test_sender_reads_the_node_made_mailboxes(tmp_path, monkeypatch):
    _check(_load("send_outbound", tmp_path, monkeypatch))


def test_no_node_made_file_is_fine(tmp_path, monkeypatch):
    monkeypatch.setenv("AGENT_PROVISIONED_FILE", str(tmp_path / "missing.env"))
    installed = tmp_path / "agent-accounts.env"
    installed.write_text("PW_a_b=x\n")
    monkeypatch.setenv("AGENT_ACCOUNTS_FILE", str(installed))
    import poll_mailboxes
    assert importlib.reload(poll_mailboxes)._passwords() == {"PW_a_b": "x"}
