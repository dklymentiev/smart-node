#!/usr/bin/env python3
"""Agent-side HITL MCP over the private Unix socket.

No agent slug is sent. The bridge identifies this process from SO_PEERCRED and
keeps the caller's signing key outside every agent workspace.
"""
import json
import os
import re
import socket
import http.client
import time
import urllib.parse
from pathlib import Path
from typing import Optional

try:
    from mcp.server import MCPServer as _Server
except ImportError:
    from mcp.server.fastmcp import FastMCP as _Server

SOCKET = os.environ.get("HITL_AGENT_SOCKET", "/run/smart-node/hitl/agent.sock")
CORE_SOCKET = os.environ.get("SN_CORE_API_SOCKET", "/run/smart-node/api/core-api.sock")
mcp = _Server("smart-node-hitl")


class _CoreConnection(http.client.HTTPConnection):
    def connect(self) -> None:
        self.sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        self.sock.settimeout(self.timeout)
        self.sock.connect(CORE_SOCKET)


def _planner(method: str, task_id: int, suffix: str = "", body: dict | None = None) -> tuple[int, dict]:
    conn = _CoreConnection("localhost", timeout=30)
    try:
        data = json.dumps(body).encode() if body is not None else None
        conn.request(method, f"/api/planner/api/v1/tasks/{task_id}{suffix}", body=data,
                     headers={"Content-Type": "application/json"})
        response = conn.getresponse()
        payload = response.read()
        return response.status, json.loads(payload) if payload else {}
    finally:
        conn.close()


def _studio_link(response: dict) -> dict:
    """The person reads and signs a request on its Studio page:
    `link` becomes that page and the decide page stays as `decide_link`. Asked
    of core-api, which knows the Studio's address; when it cannot say, the
    decide link stays the link, as before."""
    rid = response.get("request_id")
    studio = response.get("mode") == "studio"
    if not rid or not (response.get("link") or studio):
        return response
    # a Studio request is on the person's page once the delivery worker has
    # reported it, a moment after the handoff this tool has just seen
    for _ in range(10 if studio else 1):
        status, body = _core("GET", f"/api/hitl/approval-link/{rid}")
        if status == 200 and str(body.get("link", "")).startswith("http"):
            if studio:
                return {**response, "link": body["link"]}
            return {**response, "decide_link": response["link"], "link": body["link"]}
        if status == 503:
            break   # the node has no Studio address: waiting changes nothing
        if studio:
            time.sleep(1)
    if studio:
        return {"status": "hold", "request_id": rid,
                "reason": "the request is not on the person's Approvals page yet; check_human again shortly"}
    return response


def _core(method: str, path: str) -> tuple[int, dict]:
    conn = _CoreConnection("localhost", timeout=10)
    try:
        conn.request(method, path)
        r = conn.getresponse()
        return r.status, json.loads(r.read() or b"{}")
    except (OSError, ValueError, http.client.HTTPException):
        return 0, {}
    finally:
        conn.close()


PICTURE_TYPES = {".png": "image/png", ".jpg": "image/jpeg", ".jpeg": "image/jpeg",
                 ".gif": "image/gif", ".webp": "image/webp"}
PICTURE_MAX = 10 * 1024 * 1024


def _store_picture(where: str, p: object) -> dict | str:
    """One picture of a question, stored through core-api where the person may
    read it (the task's files, or the chat's): {ref, id, type, name}, or what is wrong.
    Read here, as the agent: only a file the agent itself can read goes out."""
    if not isinstance(p, dict) or not isinstance(p.get("ref"), str) or not isinstance(p.get("path"), str):
        return "each picture is {ref, path}"
    path = Path(p["path"]).expanduser()
    ctype = PICTURE_TYPES.get(path.suffix.lower())
    if not ctype:
        return f"picture {p['ref']}: a png, jpeg, gif or webp file"
    try:
        data = path.read_bytes()
    except OSError as e:
        return f"picture {p['ref']}: cannot read {path}: {e.strerror}"
    if not data or len(data) > PICTURE_MAX:
        return f"picture {p['ref']}: empty or larger than 10 MB"
    conn = _CoreConnection("localhost", timeout=60)
    try:
        conn.request("POST", where, body=data,
                     headers={"Content-Type": ctype, "X-Filename": urllib.parse.quote(path.name)})
        r = conn.getresponse()
        body = json.loads(r.read() or b"{}")
    except (OSError, ValueError, http.client.HTTPException) as e:
        return f"picture {p['ref']}: could not store it: {e}"
    finally:
        conn.close()
    if r.status not in (200, 201) or not body.get("id"):
        return f"picture {p['ref']}: the node did not store it ({r.status}: {body.get('detail', body)})"
    return {"ref": p["ref"], "id": body["id"], "type": ctype, "name": path.name, "path": str(path.resolve())}


def _picture_urls(attachments: list) -> list:
    """Where each picture of a question is seen (the node's own address, which a chat
    object of type image shows) and the agent's own file of it: [{ref, url, path}]."""
    return [{"ref": a["ref"], "url": f"/api/attachments/{a['id']}/content",
             **({"path": a["path"]} if a.get("path") else {})} for a in attachments or []]


def _for_bridge(attachments: list) -> list:
    """What the form keeps of a picture: no path of the agent's disk."""
    return [{k: v for k, v in a.items() if k != "path"} for a in attachments]


def _stopped_for_another_reason(task: dict) -> bool:
    """A task queued for a reason of its own (a person, a dependency, a date,
    an error, the owner): a question on it would cross that stop. Queued for
    approval or review, or not queued at all, is not such a stop. A planner
    older than migration 0010 says it as the one word `blocked`."""
    state = task.get("state") or task.get("status")
    if state == "blocked":
        return True
    return state == "queued" and task.get("wait_reason") not in (None, "approval", "review")


def _call(payload: dict) -> str:
    try:
        with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as conn:
            conn.settimeout(100)
            conn.connect(SOCKET)
            conn.sendall((json.dumps(payload, ensure_ascii=False) + "\n").encode())
            with conn.makefile("rb") as stream:
                line = stream.readline(2_000_001)
        if not line or len(line) > 2_000_000:
            raise OSError("response missing or too large")
        return line.decode()
    except (OSError, UnicodeError) as e:
        return json.dumps({"status": "hold", "reason": f"HITL bridge unavailable: {e}"})


@mcp.tool()
def hitl_recipients() -> str:
    """List people whose public decision keys are pinned on this node."""
    return _call({"op": "list_recipients"})


@mcp.tool()
def ask_human(recipient: str, title: str, text: str, task_id: int = 0,
              choices: Optional[list[dict]] = None, ttl_minutes: int = 1440,
              assurance: Optional[str] = None, max_session_hours: int = 12,
              blocks: Optional[list[dict]] = None, fields: Optional[list[dict]] = None,
              pictures: Optional[list[dict]] = None) -> str:
    """Ask a person for a decision. The node shows it to them: on their
    Approvals page, as a card in your chat with them, and with a short notice
    on their phone. Do not send them the link or the question yourself, and do
    not repeat it in the chat.

    From a chat (the person asked you there), leave task_id out: the question
    appears in that chat and on their Approvals page, and their answer comes
    back into the chat as a message you then act on. No task is needed.
    On a task (task_id, assigned to you), the answer is recorded on the task and
    the task comes back to you with it: the choice, the fields filled in, any
    comment. This receipt does
    not bypass any separate session approval or outbound action gate.

    The request is a form, drawn the same way everywhere:
    title: the question, short ("Reply to @maria's post about bot managers?").
    text: a short summary in plain words: what happened, what you propose, why.
    blocks: what the person needs to see, after the text, in order:
      {"type": "quote", "text": "<the post or message being answered>",
       "cite": "@maria on X", "url": "https://x.com/..."}
      {"type": "text", "text": "<more plain text>"}
    fields: what the person fills in or picks, for example the reply to post:
      {"name": "reply", "label": "Reply", "type": "select", "display": "list",
       "required": true, "options": [{"value": "a", "label": "<variant 1>"},
       {"value": "b", "label": "<variant 2>"}]}
      An option may carry a "note", said small under it in a list: what the
      option means, why you offer it (in the person's language).
      Types: text, textarea, number, date, select (display "list" shows every
      option at once, one to tap), multiselect, checkbox.
    choices: the action buttons, [{"value": "publish", "label": "Publish"},
      {"value": "cancel", "label": "Skip"}]. To let the person decline, use
      the value "cancel": it is always allowed and needs no field filled in.
      Never write "A = ..., B = ..." in text: options are a field or choices.
    pictures: images to show, files in your workspace, at most 24, each up to
      10 MB, png / jpeg / gif / webp: [{"ref": "a", "path": "out/style-a.png"}].
      Show one with a block {"type": "image", "ref": "a"}, or let the person
      pick one: a select field with display "list" whose options name them,
      {"value": "a", "label": "Clay", "image": "a"} (an option whose value is a
      picture's ref shows that picture too); the Studio shows them as pictures
      to tap. A picture no block or option names is shown after the text.
      The result (and check_human) gives each picture's url: to show one in the
      chat as well, put in your message a block ```sn-object with
      {"type": "image", "url": "<that url>"}, and its path, your own file of it:
      when the person picks one, use that file. Never generate a picture again to
      show it or to use it, and never put pictures into documents to show them. For "make N variants and let me choose": generate them,
      then one question with all of them as options and a choice "Use this".
      The files are stored on the task, where you can read them back.
    assurance: leave it out for an ordinary decision (one tap). Give "fresh"
    only for an important one: money, deleting something, access rights, or
    publishing in the person's name; the person then confirms that answer
    again with a passkey or their password.
    """
    try:
        if not task_id:
            return _ask_from_chat(recipient, title, text, choices, ttl_minutes, assurance,
                                  max_session_hours, blocks, fields, pictures)
        if task_id < 0:
            raise ValueError("task_id must be positive")
        status, task = _planner("GET", task_id)
        actor = os.environ.get("SN_AGENT_SLUG") or Path.cwd().name
        if status != 200 or task.get("assignee") != actor:
            return json.dumps({"status": "error", "reason": "task is not assigned to this agent"})
        if _stopped_for_another_reason(task):
            return json.dumps({"status": "error", "reason": "task is stopped for another reason "
                                                           f"({task.get('wait_reason')})"})
        attachments = []
        for p in pictures or []:
            stored = _store_picture(f"/api/planner/api/v1/tasks/{task_id}/attachments", p)
            if isinstance(stored, str):
                return json.dumps({"status": "error", "reason": stored})
            attachments.append(stored)
        response = json.loads(_call({"op": "ask_human", "recipient": recipient,
                                     "title": title, "text": text,
                                     "reference": f"task:{task_id}",
                                     "choices": choices, "ttl_minutes": ttl_minutes,
                                     "blocks": blocks, "fields": fields,
                                     "attachments": _for_bridge(attachments) or None,
                                     "assurance": assurance,
                                     "max_session_hours": max_session_hours}))
        if response.get("status") != "created":
            return json.dumps(response)
        if attachments:
            response = {**response, "pictures": _picture_urls(attachments)}
        rid = response["request_id"]
        recipient_actor_id = response["recipient_actor_id"]
        # The dedicated delivery worker applies the handoff from its durable
        # queue. Do not release the private link until Planner says the human
        # owns the task. A lost worker response is safe to retry by request id.
        for _ in range(15):
            status, task = _planner("GET", task_id)
            if status == 200 and task.get("assignee") == recipient_actor_id:
                break
            if status != 200 or task.get("assignee") != actor:
                return json.dumps({"status": "hold", "request_id": rid,
                                   "reason": "task changed before HITL handoff; do not send the link"})
            time.sleep(1)
        else:
            return json.dumps({"status": "hold", "request_id": rid,
                               "reason": "HITL request is queued but human handoff is pending; do not send the link"})
        return json.dumps(_studio_link(response))
    except (OSError, ValueError, KeyError) as e:
        return json.dumps({"status": "hold", "reason": f"HITL ask failed: {e}"})


def _ask_from_chat(recipient, title, text, choices, ttl_minutes, assurance, max_session_hours,
                   blocks, fields, pictures) -> str:
    """A question from the chat this turn works in (SN_MESSAGE_ORIGIN_CONVERSATION,
    desk:<id>): no task, its pictures among the chat's files."""
    conv = os.environ.get("SN_MESSAGE_ORIGIN_CONVERSATION", "")
    if not re.fullmatch(r"desk:[0-9a-f-]{36}", conv):
        return json.dumps({"status": "error", "reason": "no task_id, and this turn is not in a chat: "
                                                       "ask on a task assigned to you"})
    desk = conv[len("desk:"):]
    attachments = []
    for p in pictures or []:
        stored = _store_picture(f"/api/hitl/picture/{desk}", p)
        if isinstance(stored, str):
            return json.dumps({"status": "error", "reason": stored})
        attachments.append(stored)
    response = json.loads(_call({"op": "ask_human", "recipient": recipient, "title": title, "text": text,
                                 "reference": conv, "choices": choices, "ttl_minutes": ttl_minutes,
                                 "blocks": blocks, "fields": fields, "attachments": _for_bridge(attachments) or None,
                                 "assurance": assurance, "max_session_hours": max_session_hours}))
    if response.get("status") != "created":
        return json.dumps(response)
    out = _studio_link(response)
    if attachments:
        out = {**out, "pictures": _picture_urls(attachments)}
    return json.dumps(out)


@mcp.tool()
def show_picture(path: str, title: str = "") -> str:
    """Show a picture you have (a file in your workspace, e.g. one you
    generated) in the chat this turn answers.

    The browser cannot open a path on this machine's disk: an sn-object image
    whose url is a file path is drawn as a broken picture. This stores the
    file among the chat's files and gives the address the chat can show.

    path: png, jpeg, gif or webp, up to 10 MB.
    title: a short caption, optional.

    The answer is JSON {"status": "ok", "url": ..., "object": ...}: put
    `object` in your message as it is, where the picture should appear.
    """
    conv = os.environ.get("SN_MESSAGE_ORIGIN_CONVERSATION", "")
    if not re.fullmatch(r"desk:[0-9a-f-]{36}", conv):
        return json.dumps({"status": "error", "reason": "this turn is not in a Studio chat: "
                                                       "there is no chat to show the picture in"})
    stored = _store_picture(f"/api/hitl/picture/{conv[len('desk:'):]}", {"ref": Path(path).name or "picture", "path": path})
    if isinstance(stored, str):
        return json.dumps({"status": "error", "reason": stored})
    url = _picture_urls([stored])[0]["url"]
    obj = {"type": "image", "url": url, **({"title": title[:200]} if title else {})}
    return json.dumps({"status": "ok", "url": url,
                       "object": "```sn-object\n" + json.dumps(obj, ensure_ascii=False) + "\n```"},
                      ensure_ascii=False)


@mcp.tool()
def check_human(request_id: str) -> str:
    """Read a request you created, including its link after human handoff."""
    try:
        result = json.loads(_call({"op": "check_human", "request_id": request_id}))
        if result.get("mode") == "studio":
            # answered in the Studio: the state and how it was confirmed are in core-api
            status, outcome = _core("GET", f"/api/hitl/answer/{request_id}")
            if status != 200:
                return json.dumps({"status": "hold", "request_id": request_id,
                                   "reason": "the request's state is unavailable"})
            pics = {"pictures": _picture_urls(result["attachments"])} if result.get("attachments") else {}
            if outcome.get("status") == "pending":
                return json.dumps({**_studio_link({**result, **outcome}), **pics})
            return json.dumps({**outcome, **pics})
        if result.get("status") == "pending" and result.get("link"):
            match = re.fullmatch(r"task:([1-9][0-9]*)", result.get("reference", ""))
            if not match:
                return json.dumps({"status": "hold", "reason": "invalid task reference"})
            status, task = _planner("GET", int(match.group(1)))
            if status != 200 or task.get("assignee") != result.get("recipient_actor_id"):
                return json.dumps({"status": "hold", "request_id": request_id,
                                   "reason": "human handoff is pending; do not send the link"})
            result = _studio_link(result)
        return json.dumps(result)
    except (OSError, ValueError, TypeError) as exc:
        return json.dumps({"status": "hold", "reason": f"HITL check failed: {exc}"})


if __name__ == "__main__":
    mcp.run()
