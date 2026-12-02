#!/usr/bin/env python3
"""Durable HITL -> Planner delivery, run as a node service after verification.

Every operation is retried. While a signed question waits, the human owns its
Planner task. After the verified answer is recorded, the task goes back to the
asking agent. The request id makes answer delivery idempotent.
"""
import http.client
import json
import logging
import os
import re
import socket
import time
from pathlib import Path
from urllib.parse import quote

QUEUE = Path(os.environ.get("HITL_QUEUE", "/var/lib/smart-node/hitl-queue"))
SOCKET = os.environ.get("SN_CORE_API_SOCKET", "/run/smart-node/api/core-api.sock")
MARKERS = QUEUE / "delivered"
TASK_REF = re.compile(r"^task:([1-9][0-9]*)$")
DESK_REF = re.compile(r"^desk:([0-9a-f-]{36})$")
# A settled request waits for this pass before its agent is woken
# (the asker learns the decision at once); a delivered request is skipped by
# its marker.
PASS_SECONDS = float(os.environ.get("HITL_DELIVERY_SECONDS", "5"))
log = logging.getLogger("hitl-delivery")


class UnixConnection(http.client.HTTPConnection):
    def connect(self) -> None:
        self.sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        self.sock.settimeout(self.timeout)
        self.sock.connect(SOCKET)


def api(method: str, path: str, body: dict | None = None):
    if path.startswith("/api/planner/"):
        body = {"method": method, "path": path.removeprefix("/api/planner/"),
                "body": body}
        method, path = "POST", "/api/hitl/planner"
    elif not ((path in ("/api/hitl/wake", "/api/hitl/approval") and method == "POST")
              or (method == "GET" and path.startswith(("/api/hitl/recipient/", "/api/hitl/approval/")))):
        raise ValueError("operation outside HITL delivery port")
    conn = UnixConnection("localhost", timeout=15)
    try:
        data = json.dumps(body).encode() if body is not None else None
        conn.request(method, path, body=data,
                     headers={"Content-Type": "application/json"})
        response = conn.getresponse()
        payload = response.read()
        parsed = json.loads(payload) if payload else {}
        if response.status >= 400:
            raise RuntimeError(f"{method} {path}: HTTP {response.status} {str(parsed)[:300]}")
        return parsed
    finally:
        conn.close()


def stopped_for_another_reason(task: dict) -> bool:
    """A task queued for a reason of its own (a person, a dependency, a date,
    an error, the owner): asking a human on it would cross that stop. Queued
    for approval or review, or not queued at all, is not such a stop. A
    planner older than migration 0010 says it as the one word `blocked`."""
    state = task.get("state") or task.get("status")
    if state == "blocked":
        return True
    return state == "queued" and task.get("wait_reason") not in (None, "approval", "review")


def report(item: dict) -> bool:
    """Tell core-api what this request is and whether it is settled, so the
    Studio can show it on the person's Approvals page and in a chat card.
    Every pass: core-api says it on the event stream only when
    something changed. A failed report is logged and never holds the delivery
    of an answer back; True when core-api took it."""
    try:
        api("POST", "/api/hitl/approval", {
            "request_id": item["request_id"], "reference": item.get("reference", ""),
            "agent": item["agent"], "recipient": item["recipient"],
            "recipient_actor_id": item["recipient_actor_id"],
            "title": item.get("title") or "", "text": item.get("text") or "",
            "choices": item.get("choices"), "manifest": item.get("manifest"),
            "mode": item.get("mode", "device"),
            "assurance": item.get("assurance"),
            "link": item.get("link"), "expires_at": item.get("expires_at"),
            "result": item.get("result"), "withdrawn": bool(item.get("withdrawn")),
        })
        return True
    except Exception as exc:  # noqa: BLE001 -- the Studio view waits, the answer does not
        log.warning("approval report for %s not taken: %s", item.get("request_id"), exc)
        return False


def report_settled(item: dict, reported: Path) -> None:
    """A settled request is reported until core-api took it, also after its
    answer was delivered (the done marker stops everything else): otherwise
    a report lost to a core-api restart left the Studio offering to sign an
    answered request until it expired."""
    if not reported.exists() and report(item):
        MARKERS.mkdir(parents=True, exist_ok=True)
        reported.touch(mode=0o600, exist_ok=True)


def task_path(task_id: int, suffix: str = "") -> str:
    return f"/api/planner/api/v1/tasks/{task_id}{suffix}"


def process_chat_question(item: dict) -> None:
    """A question an agent asked from a chat (Studio only). There is no task to
    hand over: it is reported to core-api, which puts it in that chat and on the
    person's Approvals page; the Studio sends the answer into the chat as the
    person's message, which runs the agent there. Here it only stays reported
    until it is settled, then it is done."""
    rid = item["request_id"]
    marker = MARKERS / f"{rid}.json"
    if marker.exists():
        return
    if not report(item):
        return
    outcome = api("GET", f"/api/hitl/approval/{rid}")
    if outcome.get("status") in ("answered", "expired"):
        MARKERS.mkdir(parents=True, exist_ok=True)
        marker.write_text(json.dumps({"request_id": rid, "reference": item["reference"],
                                      "status": outcome["status"]}))


def process(path: Path) -> None:
    with path.open() as f:
        item = json.load(f)
    rid = item["request_id"]
    if DESK_REF.fullmatch(item.get("reference", "")):
        return process_chat_question(item)
    match = TASK_REF.fullmatch(item.get("reference", ""))
    if not match:
        raise ValueError(f"{rid}: invalid task reference")
    task_id = int(match.group(1))
    agent = item["agent"]
    recipient = item["recipient"]
    recipient_actor_id = item["recipient_actor_id"]
    marker = MARKERS / f"{rid}.json"
    asked = MARKERS / f"{rid}.asked"
    commented = MARKERS / f"{rid}.commented"
    reported = MARKERS / f"{rid}.reported"
    if marker.exists():
        if item.get("result") is not None:
            report_settled(item, reported)
        return
    if item.get("result") is None and (QUEUE / "delivery" / f"{rid}.json").exists():
        return  # the settled copy owns this request now

    task = api("GET", task_path(task_id))
    # The task was closed while its question waited (done another way, or
    # dropped): the question leaves the person's Approvals as withdrawn, and no
    # agent is woken on a closed task (owner, 2026-12-01). Kept for the next
    # pass while core-api has not taken it.
    if item.get("result") is None and (task.get("state") or task.get("status")) == "closed":
        if report({**item, "result": {"status": "expired"}, "withdrawn": True}):
            MARKERS.mkdir(parents=True, exist_ok=True)
            marker.write_text(json.dumps({"request_id": rid, "task_id": task_id, "status": "withdrawn"}))
        return
    person = api("GET", "/api/planner/api/v1/actors/" + quote(recipient_actor_id, safe=""))
    if not person.get("active"):
        raise ValueError(f"{rid}: recipient actor is inactive")
    identity = api("GET", "/api/hitl/recipient/" + quote(recipient_actor_id, safe=""))
    if identity.get("eligible") is not True:
        raise ValueError(f"{rid}: recipient actor is not a configured human")
    if task["assignee"] not in (recipient_actor_id, agent):
        raise ValueError(f"{rid}: task {task_id} belongs to another actor")
    result = item.get("result")
    if result is not None:
        if result.get("status") not in ("answered", "expired"):
            raise ValueError(f"{rid}: unverified result")
        if result["status"] == "answered":
            if result.get("request_id") != rid or result.get("caller_ref") != item["reference"]:
                raise ValueError(f"{rid}: verified answer does not match task reference")
    # only what passed every check above reaches the Studio (an answer for
    # another task is refused here, never shown as settled)
    if result is not None:
        report_settled(item, reported)
    if not asked.exists():
        request_comment = (
            f"HITL request {rid} for task #{task_id}\n"
            f"Decision needed from {recipient_actor_id}: {item.get('title', 'Decision')}\n\n"
            f"{item.get('text', '')}\n\n"
            "The private signed-decision link is sent separately."
        )
        existing = api("GET", task_path(task_id, "/comments"))
        if not any(c.get("comment_type") == "workflow:request"
                   and c.get("content") == request_comment for c in existing):
            api("POST", task_path(task_id, "/comments"),
                {"content": request_comment, "comment_type": "workflow:request"})
        MARKERS.mkdir(parents=True, exist_ok=True)
        asked.touch(mode=0o600, exist_ok=True)
    if task["assignee"] == agent and not commented.exists():
        if stopped_for_another_reason(task):
            raise ValueError(f"{rid}: task is stopped for another reason ({task.get('wait_reason')})")
        api("POST", task_path(task_id, "/handoff"),
            {"from_actor": agent, "to_actor": recipient_actor_id, "notify": False})
        task = api("GET", task_path(task_id))

    if result is None:
        if task["assignee"] != recipient_actor_id:
            raise ValueError(f"{rid}: human handoff did not land")
        # Shown to the person only now that the task is theirs: ask_human
        # releases the link on the same condition, and a Sign button before it
        # would let an answer through that the agent was told to hold back.
        report(item)
        if item.get("mode") != "studio":
            return
        # Answered in the Studio: core-api holds the outcome; an
        # answered or expired one goes on exactly as a signed answer does.
        outcome = api("GET", f"/api/hitl/approval/{rid}")
        if outcome.get("status") not in ("answered", "expired"):
            return
        result = {**outcome, "caller_ref": item["reference"], "signed_at": outcome.get("decided_at")}
        item = {**item, "result": result}
    if not commented.exists():
        fields = {
            "type": "workflow:answer", "source": "hitl",
            "request_id": rid, "reference": item["reference"],
            "asking_actor_id": agent, "recipient_actor_id": recipient_actor_id,
            "status": result["status"], "recipient": recipient,
            "answer": result.get("answer"), "signed_at": result.get("signed_at"),
            "assurance": result.get("assurance"),
            "proof_token": result.get("proof_token"),
        }
        if result.get("confirmation"):
            fields["confirmation"] = result["confirmation"]
        content = json.dumps(fields, ensure_ascii=False, sort_keys=True)
        # The worker may crash after Planner commits the comment but before
        # writing its local marker. Read the durable task log on every retry.
        # Compare the whole canonical payload: another comment with the same
        # request id is not proof that this verified answer was recorded.
        existing = api("GET", task_path(task_id, "/comments"))
        if not any(c.get("comment_type") == "workflow:answer"
                   and c.get("content") == content for c in existing):
            api("POST", task_path(task_id, "/comments"),
                {"content": content, "comment_type": "workflow:answer"})
        MARKERS.mkdir(parents=True, exist_ok=True)
        commented.touch(mode=0o600, exist_ok=True)

    task = api("GET", task_path(task_id))
    if task["assignee"] == recipient_actor_id:
        api("POST", task_path(task_id, "/handoff"),
            {"from_actor": recipient_actor_id, "to_actor": agent, "notify": False})
    elif task["assignee"] != agent:
        raise ValueError(f"{rid}: task was reassigned while the answer was delivered")
    api("POST", "/api/hitl/wake", {
        "agent": agent, "task_id": task_id, "request_id": rid,
    })
    MARKERS.mkdir(parents=True, exist_ok=True)
    temp = MARKERS / f".{rid}.tmp"
    with temp.open("w") as f:
        json.dump({"request_id": rid, "task_id": task_id,
                   "status": result["status"]}, f)
        f.flush()
        os.fsync(f.fileno())
    os.replace(temp, marker)


def main() -> None:
    logging.basicConfig(level=logging.INFO)
    while True:
        for root in (QUEUE / "requests", QUEUE / "delivery"):
            for path in sorted(root.glob("*.json")):
                try:
                    process(path)
                except Exception as exc:
                    log.warning("delivery pending for %s: %s", path.name, exc)
        time.sleep(PASS_SECONDS)


if __name__ == "__main__":
    main()
