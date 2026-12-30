"""The gemini provider turns an OpenAI-shape multimodal user turn into
Gemini `contents` parts: text stays text, image_url data URLs become
inlineData parts with the raw mime and base64, and nothing is dropped.

This is the gateway-side half of Studio attachment delivery for gemini
agents: the dispatcher sends `content` as a list with text + image_url
blocks; without the translation Gemini received a single "" text and the
model answered as if no image existed.
"""
import base64
import os

os.environ.setdefault("SMARTNODE_DB_DSN", "dbname=test-only")

from models import Message  # noqa: E402
from providers.gemini import GeminiProvider, _parse_data_url, _user_parts  # noqa: E402


def _png_data_url(payload: bytes) -> str:
    return "data:image/png;base64," + base64.b64encode(payload).decode("ascii")


def test_data_url_parses_mime_and_bytes():
    raw = b"\x89PNG\r\n\x1a\nsome-bytes"
    mime, data = _parse_data_url(_png_data_url(raw))
    assert mime == "image/png"
    assert data == raw


def test_data_url_parser_refuses_non_data_urls_and_non_base64():
    assert _parse_data_url("https://example/image.png") is None
    assert _parse_data_url("data:image/png;utf8,hello") is None  # not base64
    assert _parse_data_url("") is None


def test_user_parts_text_only_content_becomes_one_text_part():
    assert _user_parts("hello") == [{"text": "hello"}]
    assert _user_parts([{"type": "text", "text": "line one"},
                        {"type": "text", "text": "line two"}]) == [
        {"text": "line one"}, {"text": "line two"},
    ]


def test_user_parts_image_url_becomes_inline_data_with_mime_and_base64():
    raw = b"fake-png-bytes"
    parts = _user_parts([
        {"type": "text", "text": "look"},
        {"type": "image_url", "image_url": {"url": _png_data_url(raw)}},
    ])
    assert parts[0] == {"text": "look"}
    assert parts[1]["inlineData"]["mimeType"] == "image/png"
    assert base64.b64decode(parts[1]["inlineData"]["data"]) == raw


def test_user_parts_unparseable_image_is_kept_as_a_text_note_not_dropped():
    parts = _user_parts([
        {"type": "text", "text": "and this"},
        {"type": "image_url", "image_url": {"url": "https://example/x.png"}},
    ])
    assert parts[0] == {"text": "and this"}
    assert parts[1]["text"].startswith("[Attachment could not be inlined")


def test_convert_messages_uses_inline_data_for_multimodal_user_turn():
    provider = GeminiProvider(api_key="k")
    raw = b"\x89PNG\r\n\x1a\nhello"
    msg = Message(role="user", content=[
        {"type": "text", "text": "describe the picture"},
        {"type": "image_url", "image_url": {"url": _png_data_url(raw)}},
    ])
    contents = provider._convert_messages([msg])
    assert len(contents) == 1
    assert contents[0]["role"] == "user"
    parts = contents[0]["parts"]
    assert parts[0] == {"text": "describe the picture"}
    assert parts[1]["inlineData"]["mimeType"] == "image/png"
    assert base64.b64decode(parts[1]["inlineData"]["data"]) == raw


def test_convert_messages_plain_string_user_still_works():
    provider = GeminiProvider(api_key="k")
    msg = Message(role="user", content="just text")
    contents = provider._convert_messages([msg])
    assert contents == [{"role": "user", "parts": [{"text": "just text"}]}]
