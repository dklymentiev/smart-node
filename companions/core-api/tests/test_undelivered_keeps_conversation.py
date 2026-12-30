"""A letter that did not go out comes back into the conversation it was written in.

The note "your message was NOT delivered" named neither the conversation nor the trust of
the turn that wrote the letter. So it woke the agent with full trust and no conversation:
in a rehearsal a seller told one guest what it had learnt about another (2026-12-24).
"""

from __future__ import annotations

import importlib.util
import json
import sys

import pytest

from disposable_pg import ROOT
from test_parallel_wakes import MIA, _letters, _several, _start, _turn, _wakes, as_, clean  # noqa: F401
from test_trust_and_strangers import _q, arrives, desk, pending, person, quiet, sql  # noqa: F401


@pytest.fixture
def not_delivered(sql, monkeypatch):
    """The communication service telling the sender: its own code, on this database."""
    monkeypatch.syspath_prepend(str(ROOT / "companions/communication"))
    for name in [n for n in sys.modules if n == "common" or n.startswith("common.")]:
        monkeypatch.delitem(sys.modules, name)
    spec = importlib.util.spec_from_file_location(
        "comm_db_under_test", ROOT / "companions/communication/common/db.py")
    db = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(db)
    import db as core_db
    real = db.psycopg2.connect

    def connect(_dsn):
        with core_db.cursor() as cur:
            params = cur.connection.get_dsn_parameters()
        return real(options="-c search_path=sn_core,sn_config,public",
                    **{k: params[k] for k in ("host", "port", "dbname", "user") if params.get(k)})

    monkeypatch.setattr(db, "psycopg2", type("pg", (), {"connect": staticmethod(connect)}))

    def tell(message_id, to="ann@x.test"):
        note = db.tell_sender(MIA, message_id, "email", to, "sending failed (no such address)")
        assert note, "the note was not written"
        return int(note)
    return tell


def _note(sql, nid):
    return json.loads(sql("SELECT json_build_object('conversation', conversation, 'trust', sn_core.wake_trust(id), "
                          f"'origin', metadata->'origin'->>'conversation') FROM sn_core.messages WHERE id = {nid}"))


def _mail(as_, headers, body="Your receipt"):
    r = as_("other").post("/api/messages/send", headers=headers, json={"to": "ann@x.test", "body": body})
    assert r.status_code == 200, r.text
    return r.json()["id"]


def test_a_letter_written_in_a_guest_s_chat(sql, as_, not_delivered):
    chat = "desk:" + desk(sql, person(sql, "guest")["id"], MIA)
    mid = _mail(as_, {"X-SN-Turn-Trust": "minimal", "X-SN-Turn-Conversation": chat})
    assert _note(sql, not_delivered(mid)) == {"conversation": chat, "trust": "minimal", "origin": chat}


@pytest.mark.parametrize("trust", ["minimal", "full"])
def test_a_letter_written_in_a_wake(sql, as_, not_delivered, trust):
    _several(sql)
    g = _letters(sql, 1)[0]
    ref = _start(as_, _wakes(as_)[0])
    mid = _mail(as_, {**_turn(ref), "X-SN-Turn-Trust": trust})
    assert _note(sql, not_delivered(mid))["conversation"] == g["desk"]


def test_the_note_wakes_the_agent_for_that_guest_alone(sql, as_, not_delivered):
    _several(sql)
    ann, bob = _letters(sql, 2)
    refs = {w["conversation"]: _start(as_, w) for w in _wakes(as_)}
    nid = not_delivered(_mail(as_, _turn(refs[ann["desk"]])))
    for g in (ann, bob):
        as_("owner").post(f"/api/agents/{MIA}/runtime",
                          json={"action": "release", "ref": refs[g["desk"]], "conversation": g["desk"]})
    wake = next(w for w in _wakes(as_) if nid in w["ids"])
    assert (wake.get("conversation"), wake["trust"], wake["reason"]) == (ann["desk"], "minimal", "chat")
    ref = _start(as_, wake)
    seen = as_("other").get("/api/messages/inbox?limit=100", headers=_turn(ref)).text
    assert ann["word"] in seen and bob["word"] not in seen


def test_an_answer_to_a_stranger_s_letter_keeps_the_stranger_s_trust(sql, as_, not_delivered):
    came = arrives(sql, "ann@x.test", MIA + "@cafe.test")
    r = as_("other").post("/api/messages/reply", json={"to_message_id": came, "body": "hello"})
    assert r.status_code == 200, r.text
    note = _note(sql, not_delivered(r.json()["outbound_id"]))
    assert note["trust"] == "minimal"
    assert note["conversation"] == sql("SELECT conversation FROM sn_core.messages WHERE id = %d" % r.json()["outbound_id"])


def test_a_letter_of_the_node_s_own_work_stays_fully_trusted(sql, as_, not_delivered):
    assert _note(sql, not_delivered(_mail(as_, {})))["trust"] == "full"
