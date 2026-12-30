"""A photo or a file sent to the bot reaches the agent; nothing is dropped in silence.

The adapter used to keep only updates with a `text` field. A Telegram photo or
document carries `photo`/`document` and an optional `caption` instead, so every
picture a person sent was skipped: no row, no log line, no answer. These tests
pin the three outcomes: a file is stored and announced by the dispatcher's
marker, a file that cannot be fetched is named in the body, and a kind the
adapter cannot take gets an answer.
"""
import importlib.util
import os
import sys
from pathlib import Path

COMPONENT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(COMPONENT))
os.environ.setdefault("TG_TOKEN", "test-token")
os.environ.setdefault("TG_CHANNEL_ID", "fixture-bot")

from adapters.telegram import adapter  # noqa: E402

DELIVERY = COMPONENT.parent / "brin" / "core" / "attachment_delivery.py"
# attachment_delivery imports brin's own package (core.service_proof): brin's root goes on the
# path AFTER this component's, so it cannot shadow a module of communication.
sys.path.append(str(COMPONENT.parent / "brin"))


def _delivery():
    spec = importlib.util.spec_from_file_location("brin_attachment_delivery_tg", DELIVERY)
    mod = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = mod
    spec.loader.exec_module(mod)
    return mod


class _Recorder:
    def __init__(self):
        self.rows = []
        self.sent = []
        self.flushed = []


def _wire(monkeypatch, download=lambda file_id: b"\xff\xd8jpeg-bytes"):
    rec = _Recorder()

    def with_atts(**kw):
        rec.rows.append(kw)
        return 101, True

    def plain(**kw):
        rec.rows.append(kw)
        return 102

    monkeypatch.setattr(adapter.transport, "download", download)
    monkeypatch.setattr(adapter.db, "record_inbound_with_attachments", with_atts)
    monkeypatch.setattr(adapter.db, "record_inbound", plain)
    monkeypatch.setattr(adapter.att_store, "flush_attachment_bytes",
                        lambda att: rec.flushed.append(att["filename"]))
    monkeypatch.setattr(adapter, "deliver",
                        lambda chat_id, text, **kw: rec.sent.append((chat_id, text)))
    return rec


def _update(**fields):
    msg = {"message_id": 55, "chat": {"id": 7}, "from": {"id": 7}}
    msg.update(fields)
    return {"update_id": 1, "message": msg}


PHOTO = [{"file_id": "small", "file_size": 10}, {"file_id": "big", "file_size": 900}]


def test_a_photo_with_a_caption_becomes_text_plus_marker(monkeypatch):
    asked = []
    rec = _wire(monkeypatch, download=lambda fid: asked.append(fid) or b"\xff\xd8jpeg")
    adapter._ingest(_update(photo=PHOTO, caption="look at this"))

    assert asked == ["big"]                      # the largest size, not the thumbnail
    assert rec.flushed == ["photo-55.jpg"]
    row = rec.rows[0]
    body, found = _delivery().split_trailing_attachments(row["content"])
    assert body == "look at this"
    assert [(a.filename, a.content_type) for a in found] == [("photo-55.jpg", "image/jpeg")]
    assert row["metadata"]["attachments"][0]["id"] == found[0].attachment_id
    assert "_data" not in row["attachments"][0]


def test_a_photo_without_a_caption_is_still_recorded(monkeypatch):
    rec = _wire(monkeypatch)
    adapter._ingest(_update(photo=PHOTO))
    _, found = _delivery().split_trailing_attachments(rec.rows[0]["content"])
    assert len(found) == 1


def test_a_document_keeps_its_name_and_type(monkeypatch):
    rec = _wire(monkeypatch)
    adapter._ingest(_update(document={"file_id": "d", "file_name": "brief.pdf",
                                      "mime_type": "application/pdf", "file_size": 3}))
    _, found = _delivery().split_trailing_attachments(rec.rows[0]["content"])
    assert [(a.filename, a.content_type) for a in found] == [("brief.pdf", "application/pdf")]


def test_a_failed_download_is_named_not_swallowed(monkeypatch):
    def boom(file_id):
        raise RuntimeError("network")
    rec = _wire(monkeypatch, download=boom)
    adapter._ingest(_update(photo=PHOTO, caption="two"))
    row = rec.rows[0]
    assert row["content"].startswith("two\n\n[photo-55.jpg dropped:")
    assert row["attachments"] == []


def test_an_oversized_file_is_not_downloaded(monkeypatch):
    asked = []
    rec = _wire(monkeypatch, download=lambda fid: asked.append(fid) or b"x")
    huge = adapter.att_store.MAX_SIZE_BYTES + 1
    adapter._ingest(_update(document={"file_id": "d", "file_name": "big.zip",
                                      "file_size": huge}))
    assert asked == []
    assert "big.zip dropped: exceeds size limit" in rec.rows[0]["content"]


def test_plain_text_takes_the_old_path(monkeypatch):
    rec = _wire(monkeypatch)
    adapter._ingest(_update(text="hello"))
    assert rec.rows[0]["content"] == "hello"
    assert "attachments" not in rec.rows[0]


def test_an_unsupported_kind_gets_an_answer(monkeypatch):
    rec = _wire(monkeypatch)
    monkeypatch.setattr(adapter.contacts, "agent_for_sender", lambda *_a: "mia")
    monkeypatch.setattr(adapter.contacts, "admit", lambda *_a: (True, "a contact"))
    adapter._ingest(_update(sticker={"file_id": "s"}))
    assert rec.rows == []
    assert len(rec.sent) == 1 and rec.sent[0][0] == 7
    assert "sticker" in rec.sent[0][1]


def test_an_edited_photo_is_not_fetched_again(monkeypatch):
    asked = []
    rec = _wire(monkeypatch, download=lambda fid: asked.append(fid) or b"x")
    upd = _update(photo=PHOTO, caption="fixed caption")
    upd["edited_message"] = upd.pop("message")
    adapter._ingest(upd)
    assert asked == []
    assert rec.sent == []
