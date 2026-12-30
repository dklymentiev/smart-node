"""Turn Studio attachment handles into agent-usable content for this turn.

Two retrieval contracts live side by side, because the runtimes do.

Claude-CLI is text-only on the wire: it sees the handle lines and runs
``/srv/tools/attachments/attachment-read.py <id>`` through its own bash tool
(the script connects over core-api's Unix socket as the agent's own uid, so
SO_PEERCRED + the approved/access gate decide). For that path the handle is
rewritten into an explicit retrieval instruction, and the agent reads the file
with its built-in Read tool.

HTTP providers (Gemini, and in future any other multimodal HTTP model) cannot
run a bash tool mid-prompt and have no filesystem access. For them brin fetches
the bytes itself through core-api (acting for the agent with the service proof
+ X-SN-On-Behalf-Of header), base64-encodes them, and returns an OpenAI-shape
multimodal content list. The gateway provider then translates that list into
the provider's own wire format (Gemini inlineData parts, etc.).

The raw message is stored separately by the gateway, so the browser keeps the
stable handle lines it needs to render chips after reload.
"""

from __future__ import annotations

import base64
import json
import logging
import os
import re
from dataclasses import dataclass
from typing import Optional, Union

import httpx

from core.service_proof import service_headers, ServiceProofMissing
from core.tls import TLS

log = logging.getLogger("brin.attachment_delivery")

ATTACHMENT_READ = "/srv/tools/attachments/attachment-read.py"
_MARKER = re.compile(
    r"^\[attachment: (.+), ([\w.+/-]+), (\d+) bytes, id ([0-9a-fA-F-]{36})\]$"
)

# Match the attachment-read.py cap: core-api's /content endpoint has no cap of
# its own, so this is the one we have to enforce. A bigger file would blow past
# the model's input budget anyway, so refusing is the safer failure than
# silently truncating the base64.
_MAX_BYTES = 25 * 1024 * 1024

# Mime types we can actually send to a multimodal HTTP provider inline. Gemini
# accepts images and PDFs as inlineData; audio and video need Files API uploads,
# which we do not have wired yet. Other types fall back to the handle marker.
_INLINE_IMAGE_PREFIXES = ("image/",)
_INLINE_DOCUMENT_TYPES = {"application/pdf"}

CORE_API_SOCKET = os.environ.get(
    "SN_CORE_API_SOCKET", "/run/smart-node/api/core-api.sock"
)
CORE_API_URL = (
    os.environ.get("SN_CORE_API_URL") or os.environ.get("CORE_API_URL") or ""
).rstrip("/")


@dataclass(frozen=True)
class Attachment:
    filename: str
    content_type: str
    size_bytes: int
    attachment_id: str


def split_trailing_attachments(message: str) -> tuple[str, list[Attachment]]:
    """Return body and the consecutive composer markers at its end."""
    lines = message.splitlines()
    found: list[Attachment] = []
    while lines:
        match = _MARKER.fullmatch(lines[-1])
        if not match:
            break
        found.append(Attachment(
            filename=match.group(1),
            content_type=match.group(2).lower(),
            size_bytes=int(match.group(3)),
            attachment_id=match.group(4).lower(),
        ))
        lines.pop()
    found.reverse()
    if not found:
        return message, []
    return "\n".join(lines).rstrip(), found


def _safe_label(value: str) -> str:
    value = re.sub(r"[\x00-\x1f\x7f]", " ", value or "")
    return value.replace("`", "'").strip()[:200] or "attachment"


def _retrieval_instruction(att: Attachment) -> str:
    """The CLI-style text instruction for a single attachment handle."""
    name = _safe_label(att.filename)
    if att.content_type.startswith(("audio/", "video/")):
        return (
            f"[Attachment unavailable: {name} ({att.content_type}, {att.size_bytes} bytes). "
            "This node cannot inspect audio or video attachments yet. Tell the person "
            "plainly that you cannot read it; do not invent or infer its contents.]"
        )
    return (
        f"[Attachment to inspect before answering: {name} ({att.content_type}, "
        f"{att.size_bytes} bytes, id {att.attachment_id}). Run "
        f"`{ATTACHMENT_READ} {att.attachment_id}` exactly once, then use the built-in "
        "Read tool on the absolute path it prints. The retrieval command enforces this "
        "agent's access and approved status. If it fails, say the file could not be read; "
        "do not guess.]"
    )


def _unavailable_marker(att: Attachment, reason: str) -> str:
    """A visible text line explaining why one attachment did not come inline."""
    name = _safe_label(att.filename)
    return (
        f"[Attachment unavailable: {name} ({att.content_type}, {att.size_bytes} bytes). "
        f"{reason} Tell the person plainly; do not invent or infer its contents.]"
    )


def _http_client_for_core_api() -> tuple[httpx.AsyncClient, str]:
    """A client pointed at core-api, preferring the Unix socket.

    Same preference order as mcp_messaging._call: the socket is the only place
    where an agent identity is accepted when brin is not yet proving itself as a
    service. The service proof works over the socket too, so we always prefer
    it for latency and correctness.
    """
    if os.path.exists(CORE_API_SOCKET):
        transport = httpx.AsyncHTTPTransport(uds=CORE_API_SOCKET)
        return httpx.AsyncClient(transport=transport, timeout=30.0), "http://localhost"
    if CORE_API_URL:
        return httpx.AsyncClient(verify=TLS, timeout=30.0), CORE_API_URL
    raise RuntimeError(
        "attachment_delivery: core-api is not reachable (socket missing and "
        "SN_CORE_API_URL unset)"
    )


async def _fetch_bytes(att: Attachment, agent_slug: str
                       ) -> tuple[Optional[bytes], Optional[str], Optional[str]]:
    """Return (bytes, content_type, None) or (None, None, reason).

    Acts for `agent_slug` through brin's service proof: the attachment access
    gate on core-api runs as if the agent were the caller, which is what we
    want -- an agent must not see an attachment it was not granted.
    """
    try:
        headers = service_headers()
    except ServiceProofMissing as exc:
        return None, None, f"service credential missing: {exc}"
    headers["X-SN-On-Behalf-Of"] = agent_slug
    headers["Remote-User"] = agent_slug

    try:
        client, base = _http_client_for_core_api()
    except RuntimeError as exc:
        return None, None, str(exc)

    try:
        async with client:
            meta = await client.get(
                f"{base}/api/attachments/{att.attachment_id}",
                headers=headers,
            )
            if meta.status_code != 200:
                return None, None, (
                    f"metadata was refused (HTTP {meta.status_code}: "
                    f"{meta.text[:200]})"
                )
            try:
                meta_json = meta.json()
            except (ValueError, json.JSONDecodeError):
                return None, None, "core-api returned invalid metadata"
            content_type = (meta_json.get("content_type")
                            or att.content_type
                            or "application/octet-stream").lower()
            if content_type.startswith(("audio/", "video/")):
                return None, None, (
                    "this node cannot inspect audio or video attachments yet"
                )

            resp = await client.get(
                f"{base}/api/attachments/{att.attachment_id}/content",
                headers=headers,
            )
            if resp.status_code != 200:
                return None, None, (
                    f"content was refused (HTTP {resp.status_code}: "
                    f"{resp.text[:200]})"
                )
            data = resp.content
            if len(data) > _MAX_BYTES:
                return None, None, (
                    f"content exceeds the {_MAX_BYTES // (1024 * 1024)} MiB "
                    "inline attachment limit"
                )
            return data, content_type, None
    except httpx.HTTPError as exc:
        return None, None, f"core-api call failed: {exc}"


def _inlineable_for_gemini(content_type: str) -> bool:
    ct = (content_type or "").split(";", 1)[0].strip().lower()
    return ct.startswith(_INLINE_IMAGE_PREFIXES) or ct in _INLINE_DOCUMENT_TYPES


async def content_for_agent(message: str, provider: Optional[str] = None,
                            agent_slug: Optional[str] = None
                            ) -> Union[str, list]:
    """Prepare the user message for one agent turn.

    For claude-cli and anything else text-only (provider is None or unknown),
    return a string with each handle rewritten into a retrieval instruction.

    For a provider that accepts inline multimodal content (currently just
    gemini), fetch the bytes through core-api acting for the agent, and return
    an OpenAI-shape list of content parts:

        [{"type": "text", "text": "<body>"},
         {"type": "image_url", "image_url": {"url": "data:<mime>;base64,..."}},
         ...]

    The gateway's provider layer translates the list into the provider's own
    wire format (Gemini inlineData parts). A handle we cannot inline (audio,
    video, oversized, fetch failed) becomes an extra text part so the model
    can tell the person plainly rather than silently dropping the file.
    """
    body, attachments = split_trailing_attachments(message)
    if not attachments:
        return message

    if provider != "gemini" or not agent_slug:
        instructions = [_retrieval_instruction(a) for a in attachments]
        return body + ("\n\n" if body else "") + "\n".join(instructions)

    parts: list[dict] = []
    if body:
        parts.append({"type": "text", "text": body})

    for att in attachments:
        if att.content_type.startswith(("audio/", "video/")):
            parts.append({
                "type": "text",
                "text": _unavailable_marker(
                    att, "this node cannot inspect audio or video attachments yet."
                ),
            })
            continue
        if not _inlineable_for_gemini(att.content_type):
            # A text file is readable; fall back to the CLI-style instruction,
            # which the model cannot execute but at least explains to the
            # person why it is not reading the file.
            parts.append({"type": "text", "text": _retrieval_instruction(att)})
            continue
        data, content_type, reason = await _fetch_bytes(att, agent_slug)
        if data is None:
            log.warning(
                "attachment_delivery: could not inline %s for %s: %s",
                att.attachment_id, agent_slug, reason,
            )
            parts.append({
                "type": "text",
                "text": _unavailable_marker(att, reason or "could not be retrieved."),
            })
            continue
        mime = (content_type or att.content_type or "application/octet-stream")
        b64 = base64.b64encode(data).decode("ascii")
        parts.append({
            "type": "image_url",
            "image_url": {"url": f"data:{mime};base64,{b64}"},
        })

    if not parts:
        # Everything failed and there was no body. Keep a visible line, not an
        # empty list that would read as an empty message to the model.
        return "[No readable content attached.]"
    # If every attachment collapsed to a text part, collapse the whole thing
    # back to a string so the provider path stays simple.
    if all(p["type"] == "text" for p in parts):
        return "\n\n".join(p["text"] for p in parts)
    return parts
