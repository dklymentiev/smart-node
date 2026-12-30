#!/usr/bin/env python3
"""The configurator's tools for agents, as an MCP server (stdio).

The agents API needs a tool in the agent's hand: curl through run_command is what
a model reaches for otherwise, and Flint's command guard refuses that with no
operator attached, so a configurator on Flint planned a team and created nobody
(2026-10-31).

Identity is not a parameter. The caller is the agent whose OS user spawned this
process, proved by the kernel on core-api's unix socket (as in mcp_secrets.py),
and core-api decides what it may do: agents.create and the rest are the admin
role's. Registered by companions/core-api.sh under MCP-server slug `agents`;
routes/agents.py renders it into the configurator's .mcp.json only.
"""

import json
import os
from typing import Optional

import httpx

try:  # SDK 2.x
    from mcp.server import MCPServer as _McpServer
except ImportError:  # SDK 1.x
    from mcp.server.fastmcp import FastMCP as _McpServer

CORE_API_SOCKET = os.environ.get("SN_CORE_API_SOCKET", "/run/smart-node/api/core-api.sock")
# Creating an agent makes its OS user and folder.
TIMEOUT = float(os.environ.get("SN_AGENTS_TIMEOUT", "120"))

mcp = _McpServer("smart-node-agents")


async def _request(method: str, path: str, body: Optional[dict] = None):
    transport = httpx.AsyncHTTPTransport(uds=CORE_API_SOCKET)
    async with httpx.AsyncClient(timeout=TIMEOUT, transport=transport) as client:
        r = await client.request(method, f"http://localhost{path}", json=body,
                                 headers={"Content-Type": "application/json"})
    try:
        return r.status_code, r.json() if r.content else {}
    except ValueError:
        return r.status_code, {"detail": r.text[:300]}


def _render(status: int, data: dict) -> str:
    if status >= 400:
        return json.dumps({"error": f"HTTP {status}", "detail": data.get("detail")}, ensure_ascii=False)
    return json.dumps(data, ensure_ascii=False, default=str)


@mcp.tool()
async def create_agent(slug: str, title: str, instructions: str, role: Optional[str] = None) -> str:
    """Create a new agent on this node. Only after the owner approved it.

    slug: its address, lowercase latin letters, digits and hyphens: "anna".
    title: its name as people see it.
    instructions: what it does and how, written to it: its own job, its rules, who
        it reports to. Only what the owner approved.
    role: its job in a few words: "SMM manager".

    Start it afterwards by sending it its first task as a message.
    """
    # The API's default model is a Claude one; the new agent runs on what this node runs
    # on, and in the same tenant: a node with several refuses one without.
    status, me = await _request("GET", f"/api/agents/{os.environ.get('SN_AGENT_SLUG', '')}")
    if status >= 400:
        return _render(status, me)
    body = {"slug": slug, "title": title, "role": role, "specialist_body": instructions, "model": me.get("model"),
            "tenant_id": me.get("tenant_id")}
    return _render(*await _request("POST", "/api/agents", {k: v for k, v in body.items() if v is not None}))


@mcp.tool()
async def update_agent(slug: str, title: Optional[str] = None, role: Optional[str] = None,
                       instructions: Optional[str] = None, enabled: Optional[bool] = None) -> str:
    """Change an agent: pass only what changes. instructions replaces its whole text."""
    body = {"title": title, "role": role, "specialist_body": instructions, "enabled": enabled}
    return _render(*await _request("PUT", f"/api/agents/{slug}", {k: v for k, v in body.items() if v is not None}))


@mcp.tool()
async def delete_agent(slug: str) -> str:
    """Remove an agent from the node. Only when the owner asked for it."""
    return _render(*await _request("DELETE", f"/api/agents/{slug}"))



@mcp.tool()
async def set_node_instruction(slug: str, title: str, text: str, why: str) -> str:
    """Write the instruction every agent on this node reads, then rebuild every
    agent so it takes effect. Only what the owner approved.

    Keep it short: who the business is, and where its facts live (the documents).
    The facts themselves stay in the documents; an agent's own job stays in that
    agent's instructions. The same slug again replaces the text.

    slug: lowercase latin letters, digits and hyphens: "about-the-business".
    title: a few words people see in the panel.
    text: the instruction, written to the agents.
    why: one line: why the node needs it.
    """
    # A global rule is the one text the composer puts into every agent's prompt.
    rule = {"slug": slug, "category": "global", "title": title, "body_md": text,
            "severity": "info", "rationale": why}
    status, data = await _request("POST", "/api/policies?created_by=configurator", rule)
    if status == 409:
        status, data = await _request(
            "PATCH", f"/api/policies/{slug}?updated_by=configurator",
            {"title": title, "body_md": text, "rationale": why, "category": "global"})
    if status >= 400:
        return _render(status, data)
    # A written rule is in the database, not in any prompt: core-api composes
    # prompts on regenerate. Without this the agents went on without it.
    status, agents = await _request("GET", "/api/agents")
    if status >= 400:
        return _render(status, agents)
    rebuilt, failed = [], []
    for a in agents.get("agents", []):
        s, d = await _request("POST", f"/api/agents/{a['slug']}/regenerate")
        if s >= 400:
            failed.append({"slug": a["slug"], "error": d.get("detail")})
        else:
            rebuilt.append(a["slug"])
    return json.dumps({"instruction": slug, "rebuilt": rebuilt, "failed": failed}, ensure_ascii=False)


@mcp.tool()
async def grant_tools(slug: str, tools: dict[str, str]) -> str:
    """Give an agent tools it does not have yet, keeping the ones it has.

    tools: tool name to mode, "r--" to read, "rw-" to read and write:
        {"doci": "r--"} lets it read the node's documents.
    Give only what its job needs. Configuring the node is never given.
    """
    body: dict = {"grants": tools}
    # An integration whose server reads a key as the agent (gdrive) exits at start
    # without the ref in the agent's secret_refs: the grant alone gave the agent a
    # tool that never came up (2026-10-18). The ref travels with the grant.
    refs = []
    for name in tools:
        s, integ = await _request("GET", f"/api/integrations/{name}")
        ref = (integ.get("metadata") or {}).get("secret_ref") if s < 400 else None
        if ref:
            refs.append(ref)
    if refs:
        body["secret_refs"] = sorted(set(refs))
        # The store answers a ref only to an agent holding a secrets read grant
        # as well: with the ref alone gdrive still got 403 and exited, and Mia
        # made up a price (demo node 2026-12-22). The ref list stays the limit.
        body["grants"] = {**tools, "secrets": tools.get("secrets") or "r--"}
    status, data = await _request("PUT", f"/api/agents/{slug}/grants?merge=true", body)
    if status >= 400:
        return _render(status, data)
    return _render(*await _request("POST", f"/api/agents/{slug}/regenerate"))


def _pick(row: dict, keys: tuple) -> dict:
    return {k: row[k] for k in keys if row.get(k) not in (None, "", [], {})}


@mcp.tool()
async def node_inventory() -> str:
    """Everything this node is made of, in one look: integrations (with status and
    what each needs), MCP servers, agents (model, role), departments and crons.

    Read it before planning, before granting, and whenever an agent says it cannot
    reach something. An MCP server marked "not in the registry" cannot be granted.
    """
    out: dict = {}
    s, d = await _request("GET", "/api/integrations")
    integrations = d.get("integrations", []) if s < 400 else []
    out["integrations"] = [
        {**_pick(i, ("slug", "label", "status", "kind", "description", "tools_count")),
         **({"needs_secret_ref": i["metadata"]["secret_ref"]}
            if (i.get("metadata") or {}).get("secret_ref") else {})}
        for i in integrations]
    known = {i["slug"] for i in integrations}
    s, d = await _request("GET", "/api/mcp/servers")
    out["mcp_servers"] = [
        {**_pick(m, ("slug", "name", "transport", "autoinstall", "default_on")),
         **({} if m.get("slug") in known else {"note": "not in the registry"})}
        for m in (d.get("servers", []) if s < 400 else [])]
    s, d = await _request("GET", "/api/agents")
    out["agents"] = [_pick(a, ("slug", "title", "role", "model", "status", "department"))
                     for a in (d.get("agents", []) if s < 400 else [])]
    s, d = await _request("GET", "/api/departments")
    out["departments"] = [_pick(x, ("slug", "name", "title", "lead"))
                          for x in (d.get("departments", []) if s < 400 else [])]
    s, d = await _request("GET", "/api/crons")
    out["crons"] = [_pick(c, ("id", "slug", "schedule", "description", "enabled", "crontab_user"))
                    for c in (d.get("crons", []) if s < 400 else [])]
    return json.dumps(out, ensure_ascii=False, default=str)


if __name__ == "__main__":
    import asyncio
    import inspect
    _r = mcp.run()
    if inspect.isawaitable(_r):
        asyncio.run(_r)
