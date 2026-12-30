"""Telegram channel adapter -- Smart Node communication component.

Long-polls Telegram; every inbound text message, photo or document becomes
one immutable `messages` row (direction inbound). A photo or document is
stored as an attachment (common.attachments) and announced in the body by
the same marker line the email adapter writes; the caption is the text.
The B02 AFTER INSERT trigger seeds `message_state` (status 'new'); a
trigger -- brin or the secretary -- takes it from there.

Transport only -- no reasoning, no LLM. Outbound delivery is `deliver()`,
called by the dispatch layer (the secretary / brin), which also records
the outbound row.

Run as a daemon:  python -m adapters.telegram.adapter
"""
import os
import time

from common import attachments as att_store
from common import contacts, db
from common.config import LOG, STATE_DIR, require
from adapters.telegram import transport

CHANNEL_TYPE = "telegram"
_OFFSET_FILE = os.path.join(STATE_DIR, "telegram_offset")


def _channel_id():
    """The bot's own identity -- the `channel_id` for every row this
    adapter writes (a logged shake-out bug was writing the literal
    'telegram' here instead)."""
    return require("TG_CHANNEL_ID")


def _load_offset():
    """Last saved getUpdates offset, or None on a first-ever run."""
    try:
        return int(open(_OFFSET_FILE).read().strip())
    except (FileNotFoundError, ValueError):
        return None


def _save_offset(offset):
    os.makedirs(STATE_DIR, exist_ok=True)
    with open(_OFFSET_FILE, "w") as fh:
        fh.write(str(offset))


def _drain():
    """First run: skip any backlog so the node only ingests fresh traffic."""
    updates = transport.get_updates(-1, timeout=0)
    offset = updates[-1]["update_id"] + 1 if updates else 0
    _save_offset(offset)
    LOG(CHANNEL_TYPE, "drained %d backlog update(s), offset=%d"
        % (len(updates), offset))
    return offset


def _file_of(msg):
    """(file_id, filename, content_type, declared_size) of the one file a
    Telegram message carries, or None.

    A photo arrives as several sizes of the same picture; the last one is
    the largest. A document keeps the name and type the sender's client
    declared. Other kinds (sticker, voice, video, ...) are not taken yet.
    """
    if msg.get("photo"):
        best = msg["photo"][-1]
        return (best["file_id"], "photo-%s.jpg" % msg["message_id"],
                "image/jpeg", best.get("file_size") or 0)
    doc = msg.get("document")
    if doc:
        return (doc["file_id"],
                doc.get("file_name") or "file-%s" % msg["message_id"],
                doc.get("mime_type") or "application/octet-stream",
                doc.get("file_size") or 0)
    return None


def _fetch(file_info):
    """Download one file and prepare it for storage.

    Returns (prepared_attachment, None) or (None, drop_line). A file that
    cannot be taken is not silent: the drop line goes into the message
    body, so the agent can tell the sender what did not arrive.
    """
    file_id, filename, ctype, declared = file_info
    limit = att_store.MAX_SIZE_BYTES
    if declared > limit:
        return None, "[%s dropped: exceeds size limit (%s, max %s)]" % (
            filename, att_store.format_size(declared), att_store.format_size(limit))
    try:
        data = transport.download(file_id)
    except Exception as exc:
        # Log the class and status only: the request URL carries the bot token.
        status = getattr(getattr(exc, "response", None), "status_code", "")
        LOG(CHANNEL_TYPE, "file download failed for %s: %s %s"
            % (filename, type(exc).__name__, status))
        return None, "[%s dropped: download from Telegram failed]" % filename
    if len(data) > limit:
        return None, "[%s dropped: exceeds size limit (%s, max %s)]" % (
            filename, att_store.format_size(len(data)), att_store.format_size(limit))
    return att_store.prepare_attachment(filename, ctype, data), None


def _ingest(update):
    """Turn one Telegram update into an inbound messages row."""
    edited = "message" not in update
    msg = update.get("message") or update.get("edited_message")
    if not msg:
        return
    chat_id = msg["chat"]["id"]
    tg_message_id = msg["message_id"]
    external_id = "%s:%s" % (chat_id, tg_message_id)
    # A photo or a document carries its words in `caption`, not `text`.
    text = msg.get("text") or msg.get("caption") or ""
    file_info = _file_of(msg)
    if edited and file_info:
        # An edit of a message already recorded: the row exists (same
        # external_id), so do not download the file a second time.
        file_info = None
    if not text and not file_info:
        if not edited:
            _refuse(chat_id, msg)
        return

    metadata = {"chat_id": chat_id, "tg_message_id": tg_message_id}
    common = dict(
        channel_type=CHANNEL_TYPE,
        channel_id=_channel_id(),
        external_id=external_id,
        thread_id=str(chat_id),
        sender=str(msg["from"]["id"]),
        recipient=_channel_id(),
    )

    if not file_info:
        row_id = db.record_inbound(content=text, metadata=metadata, **common)
        if row_id:
            LOG(CHANNEL_TYPE, "inbound -> messages id=%s ext=%s: %r"
                % (row_id, external_id, text[:60]))
        return

    att, drop_line = _fetch(file_info)
    lines = []
    stored = []
    if att:
        # Bytes first, then the row: a crash in between leaves an orphan
        # file for the expiration sweep, never a row without its bytes.
        try:
            att_store.flush_attachment_bytes(att)
            stored.append({k: v for k, v in att.items() if k != "_data"})
            # The marker line is the contract the dispatcher turns into the
            # command that opens the file for the agent's turn.
            lines.append(att_store.attachment_summary_line(att))
            metadata["attachments"] = [att_store.attachment_handle(att)]
        except Exception as exc:
            LOG(CHANNEL_TYPE, "attachment flush failed for %s: %r"
                % (att["filename"], exc))
            drop_line = "[%s dropped: could not be stored]" % att["filename"]
    if drop_line:
        lines.append(drop_line)
    body = (text.rstrip() + "\n\n" + "\n".join(lines)) if text else "\n".join(lines)

    row_id, was_new = db.record_inbound_with_attachments(
        content=body, metadata=metadata, attachments=stored, **common)
    if was_new:
        LOG(CHANNEL_TYPE, "inbound -> messages id=%s ext=%s: %r + %d file(s)"
            % (row_id, external_id, text[:60], len(stored)))


def _refuse(chat_id, msg):
    """Answer a message this adapter cannot take (sticker, voice, video,
    location, ...) instead of dropping it in silence: until this existed a
    sender's photos vanished and nobody on either side knew."""
    kinds = [k for k in ("sticker", "voice", "video", "video_note", "audio",
                         "animation", "location", "contact", "poll")
             if k in msg]
    LOG(CHANNEL_TYPE, "unsupported message kind %s in chat %s"
        % (",".join(kinds) or "unknown", chat_id))
    if not kinds:
        # Service messages (a member joined, a pin, ...) need no answer.
        return
    bot = _channel_id()
    ok, why = contacts.admit(CHANNEL_TYPE, bot, str(msg["from"]["id"]),
                             contacts.agent_for_sender(CHANNEL_TYPE, bot), "minimal")
    if not ok:
        LOG(CHANNEL_TYPE, "not answered: %s" % why)
        return
    try:
        deliver(chat_id, "I cannot read this kind of message yet (%s). "
                         "Please send text, a photo or a file." % kinds[0])
    except Exception as exc:
        LOG(CHANNEL_TYPE, "could not send the unsupported notice: %s"
            % type(exc).__name__)


def deliver(chat_id, text, thread_id=None, agent=None):
    """Send an outbound message and record it in the registry. Returns the
    Telegram message_id.

    Note the fast-dispatch layer does NOT use this: it queues the reply as an
    outbound row for send-outbound to transmit. This is the direct-send path,
    which transmits first and therefore settles the row itself."""
    tg_message_id = transport.send(chat_id, text)
    external_id = "%s:%s" % (chat_id, tg_message_id)
    row_id = db.record_outbound(
        channel_type=CHANNEL_TYPE,
        channel_id=_channel_id(),
        external_id=external_id,
        thread_id=thread_id or str(chat_id),
        sender=_channel_id(),
        recipient=str(chat_id),
        content=text,
        metadata={"chat_id": chat_id, "tg_message_id": tg_message_id},
        agent=agent,
    )
    if row_id:
        db.mark_transmitted(CHANNEL_TYPE, row_id, str(chat_id),
                            actor=db.adapter_actor(CHANNEL_TYPE))
    return tg_message_id


def main():
    """Long-poll loop -- ingest forever."""
    LOG(CHANNEL_TYPE, "adapter up, channel=%s" % _channel_id())
    offset = _load_offset()
    if offset is None:
        offset = _drain()
    while True:
        try:
            for update in transport.get_updates(offset):
                _ingest(update)
                offset = update["update_id"] + 1
                _save_offset(offset)
        except Exception as exc:  # transport hiccup -- log, back off, retry
            LOG(CHANNEL_TYPE, "ERROR %r" % exc)
            time.sleep(5)


if __name__ == "__main__":
    main()
