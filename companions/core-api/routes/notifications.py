"""Notification chain -- POST /api/notify, POST /api/owner-alert.

Resolves a person (= sn_config.users.email) to that user's enabled
notification channels and writes ONE outbound sn_core.messages row per channel.
The communication outbound-pass drains those rows and transmits them; this
endpoint never sends.

The caller words the notice (agnostic): subject, text, an optional
short text for messengers, and an optional link given as kind and id. This
endpoint knows nothing of tasks, statuses or mentions. It resolves the person,
takes the channels the person has on (a caller may narrow them, never widen
them), builds the link from SN_CONSOLE_URL and queues. A worded notice wakes
nobody: an agent is woken by POST /api/agents/{slug}/wake.

The old shape (task_id, event, title, summary) is still accepted while callers
move over: core-api words it as before and, for an AGENT assignee, writes the
task wake message (lib/task_wake.py). Remove it once no caller sends it.

Mirrors the outbound-row pattern in routes/messages.py: SET LOCAL search_path
so the seed-state trigger fires, and mint external_id via email.utils.make_msgid.

POST /api/owner-alert is the same letter the budget and turn guards send
(lib/owner_alert.py): from the node's own sender to the owner's email channel
as Settings has it. A node tool that has to tell the owner something (the daily
event digest) says what, never to whom or from whom, so nothing about a
particular owner is written into the product.
"""

import email.utils
import html as _htmlmod
import json
import logging
import os
import urllib.request

from fastapi import APIRouter, Depends, HTTPException
from typing import Literal

from pydantic import BaseModel, Field, model_validator
from psycopg2.extras import Json

from auth import Principal
from permissions import requires
from db import cursor
from events_emit import emit
from lib import owner_alert, task_wake

log = logging.getLogger("core-api.notifications")

router = APIRouter(prefix="/api", tags=["notifications"])

# Node identities for the assistant that originates task notifications. Derived
# from the node's OWN domain (Environment=SMART_NODE_DOMAIN, set by core-api.sh)
# so an OSS install does not send FROM / link to the demo fleet.
_NODE_DOMAIN = os.environ.get("SMART_NODE_DOMAIN") or "smart-node.local"

# NO INVENTED FALLBACK FOR EITHER OF THESE. Both used to be derived from the
# node's bare domain, which produces something syntactically fine and
# functionally impossible on any node whose mail and console do not live on that
# exact name:
#
#   sender  assistant@<domain>  is not a real mailbox and is not a contact the
#           egress gate knows, so every notification was written and then set to
#           'blocked' at the gate. The API had already answered {"sent":["email"]}.
#   link    https://<domain>/tasks/<id>  does not resolve when the console is on
#           its own host, so every approval mail carried a dead link.
#
# Both were reported from a live node on 2026-08-21 and both had been silently
# broken there since install. A default that cannot work is worse than no
# default: it removes the moment where somebody would have had to decide.
#
# None is the honest value. What depends on them refuses and says which variable
# to set, rather than composing an address or a URL nobody can reach.
_EMAIL_SENDER = os.environ.get("SN_NOTIFY_SENDER") or None
_TELEGRAM_SENDER = "smart_node_bot"

# Public console base for task deep-links in notifications.
_TASK_URL_BASE = os.environ.get("SN_CONSOLE_URL") or None

# Said once, at import, so an operator learns it from the log on a quiet node
# instead of from a user who never got told about an approval.
if not _EMAIL_SENDER:
    log.warning("SN_NOTIFY_SENDER is unset: email notifications will be REFUSED "
                "rather than sent from an address that cannot deliver. Set it to "
                "a real mailbox on this node.")
if not _TASK_URL_BASE:
    log.warning("SN_CONSOLE_URL is unset: notifications will be REFUSED rather "
                "than carrying a link that does not resolve. Set it to the "
                "console's own base URL, e.g. https://studio.<domain>/tasks.")
_DOCI_URL = os.environ.get("DOCI_URL", "")
# Owner notifications render into the SHARED brand shell (one template for every
# outbound email); the old dedicated notification.md is retired. The business name
# matches the value the outbound pass uses (config SN_BUSINESS_NAME).
_SHELL_TEMPLATE_PATH = "templates/email/message.md"
_BUSINESS_NAME = os.environ.get("SN_BUSINESS_NAME") or "Smart Node"

# CTA row injected into the shell's {{button_block}} slot for owner notifications.
_BUTTON_ROW = (
    '<tr><td align="center" style="padding-bottom: 24px;">'
    '<table border="0" cellpadding="0" cellspacing="0" style="border-collapse: collapse;">'
    '<tr><td align="center" bgcolor="#ffffff" style="border: 1px solid #000000; border-radius: 4px;">'
    '<a href="{task_url}" target="_blank" style="display: inline-block; padding: 11px 23px; '
    "font-family: -apple-system, BlinkMacSystemFont, 'Segoe UI', Roboto, Helvetica, Arial, sans-serif; "
    'font-size: 15px; font-weight: bold; color: #000000; text-decoration: none; border-radius: 4px; line-height: 1;">'
    'Open and review</a></td></tr></table></td></tr>'
)


def _front_desk() -> tuple[str, str]:
    """Who signs an owner notification: the agent that answers the shared line,
    i.e. the oldest enabled one, with its specialist role. No name is written
    into this file -- a node names its own agents. ("", "") when the node has
    none, and the signature slots are then left empty rather than signed by a
    stranger."""
    try:
        with cursor() as cur:
            cur.execute("SELECT a.slug, a.title, s.name AS role FROM sn_config.agents a "
                        "LEFT JOIN sn_config.specialists s ON s.id = a.specialist_id "
                        "WHERE a.enabled AND a.archived_at IS NULL ORDER BY a.id LIMIT 1")
            r = cur.fetchone()
        if not r:
            return ("", "")
        return (r["title"] or r["slug"] or "", r["role"] or "")
    except Exception as e:
        log.warning("front-desk lookup failed: %s", e)
        return ("", "")


def _render_notification_html(title: str, task_id: int, template: str = "notification", recipient_name=None,
                              lead=None):
    """Render an owner task-notification into the SHARED brand shell
    (the shared email template): greeting + body, a Review CTA in the
    {{button_block}} slot, and the front-desk signature (owner notifications come
    from the coordinating assistant, not the specialist). Returns None on any
    failure so the email still goes out as plain text (graceful enrichment, not a
    fallback). The caller fills {{message_ref}}."""
    try:
        url = _DOCI_URL + "/api/documents.php?path=" + _SHELL_TEMPLATE_PATH + "&content=1"
        req = urllib.request.Request(url, headers={"Remote-User": "admin"})
        tpl = json.loads(urllib.request.urlopen(req, timeout=6).read())["document"]["content"]
    except Exception as e:
        log.warning("notification template fetch failed: %s", e)
        return None
    name = _htmlmod.escape(recipient_name or "there")
    body = (f"Hi {name},<br><br>{_htmlmod.escape(lead or 'A task is waiting for your review:')}<br><br>"
            f"{_htmlmod.escape(title)}")
    button = _BUTTON_ROW.format(task_url=f"{_TASK_URL_BASE}/{task_id}")
    _sig_name, _sig_role = _front_desk()
    return (tpl
            .replace("{{body}}", body)
            .replace("{{button_block}}", button)
            .replace("{{signature_name}}", _htmlmod.escape(_sig_name))
            .replace("{{signature_role}}", _htmlmod.escape(_sig_role))
            .replace("{{business_name}}", _htmlmod.escape(_BUSINESS_NAME)))


def _render_html(recipient_name, text: str, url: str | None, label: str):
    """A worded notice in the shared brand shell: greeting, the caller's text,
    a button to the link when there is one, the front-desk signature. None on
    any failure, so the email still goes out as plain text."""
    try:
        req = urllib.request.Request(
            _DOCI_URL + "/api/documents.php?path=" + _SHELL_TEMPLATE_PATH + "&content=1",
            headers={"Remote-User": "admin"})
        tpl = json.loads(urllib.request.urlopen(req, timeout=6).read())["document"]["content"]
    except Exception as e:
        log.warning("notification template fetch failed: %s", e)
        return None
    body = (f"Hi {_htmlmod.escape(recipient_name or 'there')},<br><br>"
            + _htmlmod.escape(text).replace("\n", "<br>"))
    button = (_BUTTON_ROW.format(task_url=_htmlmod.escape(url, quote=True))
              .replace("Open and review", _htmlmod.escape(label)) if url else "")
    _sig_name, _sig_role = _front_desk()
    return (tpl
            .replace("{{body}}", body)
            .replace("{{button_block}}", button)
            .replace("{{signature_name}}", _htmlmod.escape(_sig_name))
            .replace("{{signature_role}}", _htmlmod.escape(_sig_role))
            .replace("{{business_name}}", _htmlmod.escape(_BUSINESS_NAME)))


def _notification_text(task_id: int, title: str, summary: str, event: str = "") -> str:
    # Compose the link line only when we have a real URL. Python renders None as
    # the string "None", so an unguarded f-string ships "None/4190" -- exactly
    # what the owner received eight times on 2026-09-05. The guard here
    # covers every channel that uses this function (telegram, slack, email plain
    # part), so a guard added once applies everywhere.
    if _TASK_URL_BASE:
        action_line = f"Open it here: {_TASK_URL_BASE}/{task_id}"
    else:
        action_line = f"Task ID: {task_id}"
    if event == "mentioned":
        # A mention is not a request to approve anything, and saying so would
        # send the person looking for a decision nobody asked of them.
        return f"""You were mentioned in a comment on task #{task_id}: {title}.

{summary}

{action_line}"""
    if event == "recurring_due":
        # A recurring task's next cycle: work to do again, not a decision.
        return f"""Recurring task #{task_id} is due again: {title}.

{summary}

{action_line}"""
    return f"""{title}.

It's waiting for you to review and approve.

{action_line}"""


class NoticeLink(BaseModel):
    """What the notice is about. core-api turns it into a URL, so a caller
    never needs to know where the console lives."""
    kind: Literal["task"]
    id: int
    label: str | None = Field(default=None, max_length=40)


class NotifyRequest(BaseModel):
    assignee: str
    # The worded notice: the caller says what the person reads.
    subject: str | None = Field(default=None, max_length=200)
    text: str | None = Field(default=None, max_length=20_000)
    short_text: str | None = Field(default=None, max_length=1_000)
    link: NoticeLink | None = None
    source: str | None = Field(default=None, max_length=64)
    # Narrows the person's enabled channels; never adds one they turned off.
    channels: list[str] | None = None
    # The old shape, worded here. Accepted while callers move over.
    task_id: int | None = None
    event: str | None = None
    title: str = ""
    summary: str = ""
    template: str = "notification"
    recipient_name: str | None = None
    # Raise the agent's wake and stop: no person is messaged (old shape only).
    wake_only: bool = False

    @model_validator(mode="after")
    def _one_shape(self):
        if self.text is not None:
            if not (self.subject or "").strip() or not self.text.strip():
                raise ValueError("a worded notice needs both subject and text")
        elif self.task_id is None or not self.event:
            raise ValueError("send subject and text (or the old task_id and event)")
        return self

    @property
    def worded(self) -> bool:
        return self.text is not None


@router.post("/notify", response_model=dict)
def notify(
    body: NotifyRequest,
    principal: Principal | None = Depends(requires("notifications.notify")),
):
    """Notify a user about a task assignment over each of their enabled channels.

    No-op (sent: []) when the assignee resolves to no user, or to a user with no
    enabled notify-channels (the agent-assignee case).
    """
    assignee = (body.assignee or "").strip()
    sent: list[str] = []
    # A channel that could not even be attempted is not the same fact as a
    # channel the user does not have, and {"sent": []} said both. Refusals
    # are carried back with a reason so the caller can tell "nobody to tell"
    # from "this node is not configured to tell them".
    refused: list[dict] = []

    with cursor(commit=True) as cur:
        # The seed-state trigger on sn_core.messages INSERTs into message_state
        # unqualified -> this connection needs sn_core on its search_path.
        cur.execute("SET LOCAL search_path TO sn_core, sn_config, public")

        # An assignee that is an AGENT gets its wake flag raised, and that is
        # decided here, on its own, before anything about people: it does not
        # depend on whether the agent also has notification channels, and it does
        # not consume the person path (an agent with channels gets both).
        #
        # Previously there was no such step. A task assigned to an agent walked
        # the person path, found no enabled channels, returned {"sent": []} and
        # woke nobody -- so the ONLY thing that ever noticed a task was the
        # per-agent cron, which is why the cron could not be retired. The gap was
        # invisible because nothing failed: the hook fired, the call succeeded,
        # and the answer said "sent nothing", which was true and useless.
        # A worded notice wakes nobody: POST /api/agents/{slug}/wake does.
        agent_row = None
        if not body.worded:
            cur.execute("SELECT slug, tenant_id FROM sn_config.agents "
                        "WHERE slug=%s AND enabled AND archived_at IS NULL", (assignee,))
            agent_row = cur.fetchone()
        if agent_row is not None:
            # The agent is woken by a message that names the task, not by a bare
            # flag: see _task_wake_message below for why.
            wake_mid, wake_new = task_wake.task_wake_message(
                cur, assignee, agent_row["tenant_id"], task_id=body.task_id, reason=body.event,
                title=body.title, detail=body.summary)
            emit(cur, actor="component:planner", event_type="agent.wake_requested",
                 entity_type="agent", entity_id=assignee,
                 payload={"source": "planner", "reason": body.event, "task_id": body.task_id,
                          "message_id": wake_mid, "already_waiting": not wake_new})
            log.info("notify: task %s %s -> message %s for agent %s%s",
                     body.task_id, body.event, wake_mid, assignee,
                     "" if wake_new else " (already waiting, not repeated)")
            woke = assignee
        else:
            woke = None

        if body.wake_only:
            return {"sent": [], "refused": refused, "user_id": None, "woke": woke}

        # Resolve assignee string to a user row by email (planner assignee == users.email).
        cur.execute(
            "SELECT id, tenant_id, name FROM sn_config.users "
            "WHERE email = %s AND active = true",
            (assignee,),
        )
        user = cur.fetchone()
        if user is None:
            return {"sent": [], "refused": refused, "user_id": None, "woke": woke}

        # Tenant scope: a non-cross-tenant caller may only notify within its
        # tenant. No account at all means the call was admitted as the node's
        # own component, which belongs to no tenant and serves every one.
        if (principal is not None and not principal.cross_tenant
                and user["tenant_id"] != principal.tenant_id):
            return {"sent": [], "refused": refused, "user_id": None, "woke": woke}

        cur.execute(
            "SELECT channel_slug, address FROM sn_config.user_channels "
            "WHERE user_id = %s AND enabled = true "
            "ORDER BY channel_slug",
            (user["id"],),
        )
        channels = cur.fetchall()
        if body.channels is not None:
            channels = [c for c in channels if c["channel_slug"] in body.channels]
        if not channels:
            return {"sent": [], "refused": refused, "user_id": user["id"], "woke": woke}

        _nm = (user["name"] or "").split()
        rname = body.recipient_name or (_nm[0] if _nm else "there")
        if body.worded:
            url = (f"{_TASK_URL_BASE}/{body.link.id}"
                   if body.link is not None and _TASK_URL_BASE else None)
            tail = f"\n\nOpen it here: {url}" if url else ""
            subject = body.subject.strip()
            text = body.text.strip() + tail
            short = (body.short_text or body.text).strip() + tail
            needs_link = body.link is not None
        else:
            subject = body.subject or (
                ("You were mentioned: " if body.event == "mentioned"
                 else "Recurring task due: " if body.event == "recurring_due"
                 else "New task assigned: ") + body.title)
            text = short = _notification_text(body.task_id, body.title, body.summary, body.event)
            needs_link = True
        # If the task link could not be composed (SN_CONSOLE_URL unset), make
        # that visible to the caller in the refused list rather than only in the
        # log. Channels that can still send a useful notification (telegram,
        # slack) do so without the link. The email path has its own guard that
        # refuses the whole channel when SN_CONSOLE_URL is absent; this entry
        # covers the remaining channels.
        if needs_link and not _TASK_URL_BASE:
            refused.append({
                "channel": "link",
                "reason": ("SN_CONSOLE_URL is unset: notifications sent without a task link; "
                           "set it to the console base URL, e.g. https://studio.<domain>/tasks"),
            })

        for ch in channels:
            slug = ch["channel_slug"]
            address = ch["address"]

            if slug == "email":
                # Refuse rather than queue. An undeliverable sender is set to
                # 'blocked' at the egress gate minutes later, where nobody is
                # looking; a dead link is discovered by the person who trusted
                # it. Both are better said here, to the caller, now.
                _missing = [n for n, v in (("SN_NOTIFY_SENDER", _EMAIL_SENDER),
                                           ("SN_CONSOLE_URL", _TASK_URL_BASE if needs_link else "-"))
                            if not v]
                if _missing:
                    reason = ("not configured: " + " and ".join(_missing)
                              + " must be set for this node to notify by email")
                    log.warning("notify: refusing email to user %s -- %s",
                                user["id"], reason)
                    refused.append({"channel": slug, "reason": reason})
                    continue
                ext = email.utils.make_msgid(domain=_NODE_DOMAIN)
                # reserve the row id up front so the email can print its own ref
                cur.execute(
                    "SELECT nextval(pg_get_serial_sequence('sn_core.messages', 'id')) AS nid")
                mid = cur.fetchone()["nid"]
                meta = {"subject": subject, "source": body.source or "notify"}
                if body.worded:
                    _html = _render_html(rname, body.text.strip(), url,
                                         (body.link.label if body.link else None) or "Open task")
                else:
                    _html = _render_notification_html(
                        body.title, body.task_id, body.template, rname,
                        lead=("You were mentioned in a comment on this task:"
                              if body.event == "mentioned" else None))
                if _html:
                    meta["html"] = _html.replace("{{message_ref}}", str(mid))
                cur.execute(
                    "INSERT INTO sn_core.messages "
                    "  (id, channel_type, channel_id, external_id, direction, sender, "
                    "   recipient, content, content_type, metadata, tenant_id) "
                    "OVERRIDING SYSTEM VALUE "
                    "VALUES (%s, 'email', %s, %s, 'outbound', %s, %s, %s, 'text/plain', %s, %s)",
                    (mid, _EMAIL_SENDER, ext, _EMAIL_SENDER, address,
                     # The reference is NOT stored in the body. It is presentation,
                     # and it is added per PART at send time -- the brand template
                     # puts it in the HTML footer, the outbound pass appends it to
                     # the plain part. Storing it here put it in the body that the
                     # fallback renderer then wraps, so a node whose Doci did not
                     # answer got two references in one email.
                     text, Json(meta), user["tenant_id"]),
                )
                sent.append(slug)

            elif slug == "telegram":
                queue_telegram(cur, address, short, user["tenant_id"])
                sent.append(slug)

            elif slug == "slack":
                # Slack incoming webhook targets one fixed channel baked
                # into the URL; no per-recipient routing. address is info.
                ext = email.utils.make_msgid(domain=_NODE_DOMAIN)
                meta = {"source": "notify"}
                cur.execute(
                    "INSERT INTO sn_core.messages "
                    "  (channel_type, channel_id, external_id, direction, "
                    "   sender, recipient, content, content_type, metadata, tenant_id) "
                    "VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s)",
                    ("slack", address, ext, "outbound", "system",
                     address, short, "text/plain", Json(meta), user["tenant_id"]),
                )
                sent.append(slug)

            else:
                log.warning("notify: unsupported channel '%s' for user %s, skipped",
                            slug, user["id"])

    return {"sent": sent, "refused": refused, "user_id": user["id"], "woke": woke}


def queue_telegram(cur, address: str, text: str, tenant_id: int,
                   sender: str = _TELEGRAM_SENDER, agent: str | None = None) -> None:
    """One outbound Telegram row to a person's chat; the communication
    outbound-pass sends it. From the node's bot, or from an agent's own bot
    (sender, with agent named: the contact gate then checks that agent's grant
    to the person, as for any message the agent writes). The cursor's
    transaction holds it."""
    cur.execute("SET LOCAL search_path TO sn_core, sn_config, public")
    ext = email.utils.make_msgid(domain=_NODE_DOMAIN)
    meta = {"source": "notify", **({"agent": agent} if agent else {})}
    cur.execute(
        "INSERT INTO sn_core.messages "
        "  (channel_type, channel_id, external_id, thread_id, direction, "
        "   sender, recipient, content, content_type, metadata, tenant_id) "
        "VALUES ('telegram', %s, %s, %s, 'outbound', %s, %s, %s, 'text/plain', %s, %s)",
        (sender, ext, address, sender, address, text, Json(meta), tenant_id),
    )


class OwnerAlertRequest(BaseModel):
    subject: str = Field(min_length=1, max_length=200)
    text: str = Field(min_length=1, max_length=200_000)
    source: str = Field(default="node", min_length=1, max_length=64)


@router.post("/owner-alert", response_model=dict)
def owner_alert_send(
    body: OwnerAlertRequest,
    principal: Principal | None = Depends(requires("notifications.notify")),
):
    """Queue one email to the node owner. 409 when the node cannot reach him
    (no sender installed, or no enabled email channel in Settings): the caller
    keeps its own fallback and nothing is reported as sent."""
    with cursor(commit=True) as cur:
        try:
            queued = owner_alert.queue_owner_email(
                cur, subject=body.subject, text=body.text, source=body.source)
        except owner_alert.OwnerUnreachable as exc:
            raise HTTPException(409, str(exc))
    return {"status": "queued", "message_id": queued["message_id"]}
