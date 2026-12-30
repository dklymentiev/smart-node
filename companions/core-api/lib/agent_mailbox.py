"""An agent is born with its own mailbox.

Smart Node does not host mail: the communication companion reads and sends
through an external mail server. Until now a mailbox had to be made by hand on
that server and passed in at install, so an agent created later (by the owner in
the Studio, or by John with his tool) had no mail at all.

When the node is given a provisioning door, core-api makes the mailbox itself,
the moment the agent is created: <slug>@<domain> on the mail server, a random
password, and the email channel bound to the agent. Three values in the node's
secret store switch it on; without them nothing changes:

    mail.provision_url    the mail server's admin API, e.g. https://mail.example.com/admin/api
    mail.agent_domain     the domain the agents' addresses live in
    mail.provision_token  a token for THAT domain only (a domain token):
                          a node never holds the key to anyone else's mail

The password goes to MAIL_STATE_FILE (0640, group smart-node), which the
communication poller and sender read next to the installer's own accounts file.
Agents run as their own OS users outside that group and never see it.

A mail server that does not answer never stops an agent from being born: the
result says why there is no mailbox, and POST /api/agents/<slug>/mailbox makes
it later. Archiving an agent takes its mailbox away from the node (a new random
password nobody keeps, the binding switched off) without deleting a letter.

The node sets a password only on a mailbox it made itself (sn_core.agent_mailboxes).
Any other address of the domain is somebody's, whatever an agent is called or bound to.
"""
from __future__ import annotations

import logging
import os
import secrets
import tempfile
from typing import Any

import httpx

from db import cursor
from lib import secret_store

log = logging.getLogger("core-api.agent-mailbox")

REF_URL = "mail.provision_url"
REF_DOMAIN = "mail.agent_domain"
REF_TOKEN = "mail.provision_token"

MAIL_STATE_FILE = os.environ.get(
    "SN_MAIL_PROVISIONED_FILE", "/var/lib/smart-node/mail/provisioned-accounts.env")
TIMEOUT_S = 15


def cred_key(address: str) -> str:
    """The PW_ key the communication companion looks a mailbox up by
    (communication's mailcreds.cred_key: @ and . become _)."""
    return "PW_" + address.replace("@", "_").replace(".", "_")


def _settings(cur) -> dict[str, str] | None:
    """The three values, or None when mail provisioning is not set up here."""
    url = secret_store.get_value(cur, REF_URL)
    domain = secret_store.get_value(cur, REF_DOMAIN)
    if not url or not domain:
        return None
    return {"url": url.rstrip("/"), "domain": domain.strip().lower(),
            "token": secret_store.get_value(cur, REF_TOKEN) or ""}


def _write_password(address: str, password: str | None) -> None:
    """Set (or, with None, drop) one PW_ line, atomically, keeping the rest."""
    key = cred_key(address)
    lines: list[str] = []
    try:
        with open(MAIL_STATE_FILE) as fh:
            lines = [l.rstrip("\n") for l in fh if not l.startswith(key + "=")]
    except FileNotFoundError:
        pass
    if password is not None:
        lines.append(f"{key}={password}")
    d = os.path.dirname(MAIL_STATE_FILE)
    fd, tmp = tempfile.mkstemp(dir=d, prefix=".provisioned.")
    try:
        with os.fdopen(fd, "w") as fh:
            fh.write("\n".join(lines) + ("\n" if lines else ""))
        os.chmod(tmp, 0o640)
        os.replace(tmp, MAIL_STATE_FILE)
    except BaseException:
        if os.path.exists(tmp):
            os.unlink(tmp)
        raise


def _bind(cur, slug: str, address: str, enabled: bool) -> str | None:
    """Point the agent's email channel at the mailbox. None, or why not."""
    cur.execute("SELECT id FROM sn_config.channels WHERE slug='email'")
    c = cur.fetchone()
    if c is None:
        return "this node has no email channel (the communication companion is not installed)"
    cur.execute("SELECT id FROM sn_config.agents WHERE slug=%s", (slug,))
    a = cur.fetchone()
    if a is None:
        return f"agent {slug!r} not found"
    # The binding takes a history watermark of now(): a new mailbox is empty, and
    # a re-made one must not have its old letters answered as new.
    cur.execute("DELETE FROM sn_config.agent_channels WHERE agent_id=%s AND channel_id=%s",
                (a["id"], c["id"]))
    cur.execute("INSERT INTO sn_config.agent_channels "
                "(agent_id, channel_id, instance_ref, enabled, history_before) "
                "VALUES (%s, %s, %s, %s, now())", (a["id"], c["id"], address, enabled))
    return None


def _made_here(cur, address: str) -> bool:
    cur.execute("SELECT 1 AS ours FROM sn_core.agent_mailboxes WHERE address = %s", (address,))
    return cur.fetchone() is not None


def _remember(address: str) -> None:
    """On record at once and for good: what fails after this must not make the mailbox a stranger's."""
    with cursor(commit=True) as cur:
        cur.execute("INSERT INTO sn_core.agent_mailboxes (address) VALUES (%s) ON CONFLICT (address) DO NOTHING",
                    (address,))


def provision(cur, slug: str, *, post=None) -> dict[str, Any]:
    """Make (or re-take) the agent's mailbox and bind it. Never raises for a mail
    server problem: the answer says what happened, for the caller to pass on."""
    s = _settings(cur)
    if s is None:
        return {"status": "off"}
    address = f"{slug}@{s['domain']}"
    if not s["token"]:
        return {"status": "failed", "address": address,
                "reason": f"the secret {REF_TOKEN} is not set on this node"}
    password = secrets.token_urlsafe(24)
    headers = {"Authorization": f"Bearer {s['token']}"}
    post = post or httpx.request
    try:
        r = post("POST", f"{s['url']}/mailboxes", headers=headers, timeout=TIMEOUT_S,
                 json={"email": address, "password": password})
        status = "created"
        if r.status_code in (200, 201):
            _remember(address)
        if r.status_code == 409:
            # The mailbox is there already. One this node has made (an agent re-made with the
            # same name) is taken back with a new password. Any other is somebody's: a new
            # password would lock them out and give their letters to the agent.
            if not _made_here(cur, address):
                return {"status": "failed", "address": address,
                        "reason": "the mailbox exists and is not this node's: give the agent another "
                                  "name, or connect the mailbox by hand"}
            r = post("PATCH", f"{s['url']}/mailboxes/{address}", headers=headers,
                     timeout=TIMEOUT_S, json={"password": password})
            status = "taken over"
        if r.status_code not in (200, 201):
            return {"status": "failed", "address": address,
                    "reason": f"the mail server answered {r.status_code}: {r.text[:200]}"}
    except httpx.HTTPError as e:
        return {"status": "failed", "address": address,
                "reason": f"the mail server did not answer: {type(e).__name__}. If it made the mailbox "
                          "all the same, remove it there before the next try"}
    try:
        _write_password(address, password)
    except OSError as e:
        return {"status": "failed", "address": address,
                "reason": f"could not store the mailbox password: {e.strerror}"}
    why = _bind(cur, slug, address, True)
    if why:
        return {"status": "failed", "address": address, "reason": why}
    log.info("mailbox %s %s for agent %s", address, status, slug)
    return {"status": status, "address": address}


def release(cur, slug: str, *, post=None) -> dict[str, Any]:
    """An archived agent's mailbox: the node lets go of it, the letters stay."""
    s = _settings(cur)
    if s is None:
        return {"status": "off"}
    address = f"{slug}@{s['domain']}"
    cur.execute("UPDATE sn_config.agent_channels SET enabled=false WHERE instance_ref=%s "
                "AND agent_id IN (SELECT id FROM sn_config.agents WHERE slug=%s)", (address, slug))
    if not _made_here(cur, address):
        return {"status": "not made here", "address": address}
    try:
        _write_password(address, None)
    except OSError:
        log.warning("could not drop the password line of %s", address)
    post = post or httpx.request
    try:
        r = post("PATCH", f"{s['url']}/mailboxes/{address}", timeout=TIMEOUT_S,
                 headers={"Authorization": f"Bearer {s['token']}"},
                 json={"password": secrets.token_urlsafe(24)})
        if r.status_code not in (200, 404):
            return {"status": "failed", "address": address,
                    "reason": f"the mail server answered {r.status_code}"}
    except httpx.HTTPError as e:
        return {"status": "failed", "address": address,
                "reason": f"the mail server did not answer: {type(e).__name__}"}
    return {"status": "released", "address": address}
