"""What every agent is given without asking: the registry rows marked as such.

A tool is granted by default when sn_core.tools.default_caps is set (the caps it
is granted with); an MCP server is in every agent's .mcp.json when
sn_config.mcp_servers.default_on is true. The installer marks its own rows; no
tool name is written here. One function grants the marked tools to one agent
when it is created and to every agent when core-api starts, so a new agent no
longer waits for the next install: one created between two installs had its
messaging and reminders servers but none of their contracts (2026-10-29).
"""


def keep_runtime_tools(cur) -> int:
    """Once per node: write down the shell, files and web that agents on a CLI
    runtime already use. Until 1.15.7 the runtime gave them to every agent whatever
    the grants said; now the grants decide, and an update must not take a tool from
    an agent at work. From here the owner narrows them in the panel. An agent
    created later gets only what it is granted, and an agent on an HTTP runtime is
    left alone: for it the grant would be a new tool, not one it already has."""
    cur.execute("UPDATE sn_config.node_control SET runtime_tools_granted = true "
                " WHERE id AND NOT runtime_tools_granted")
    if not cur.rowcount:
        return 0
    cur.execute(
        "INSERT INTO sn_config.agent_tools (agent_id, tool_id, granted_caps) "
        "SELECT a.id, t.id, '{read,write,delete}' "
        "  FROM sn_config.agents a, sn_core.tools t "
        " WHERE t.name IN ('bash', 'fs', 'fetch') AND a.archived_at IS NULL "
        "   AND EXISTS (SELECT 1 FROM sn_config.cli_providers cp "
        "                WHERE cp.slug LIKE '%-cli' AND cp.slug = CASE "
        "                      WHEN position('/' IN a.model) = 0 THEN 'claude-cli' "
        "                      ELSE split_part(a.model, '/', 1) END) "
        "ON CONFLICT (agent_id, tool_id) DO UPDATE SET granted_caps = EXCLUDED.granted_caps")
    return cur.rowcount


def apply(cur, agent_id=None) -> None:
    """Grant the tools marked default to one agent, or to every active agent
    when agent_id is None. A grant the agent already holds is left as it is."""
    cur.execute(
        "INSERT INTO sn_config.agent_tools (agent_id, tool_id, granted_caps) "
        "SELECT a.id, t.id, t.default_caps "
        "  FROM sn_config.agents a, sn_core.tools t "
        " WHERE t.default_caps IS NOT NULL "
        "   AND a.enabled AND a.archived_at IS NULL "
        "   AND (%s::int IS NULL OR a.id = %s::int) "
        "ON CONFLICT (agent_id, tool_id) DO NOTHING",
        (agent_id, agent_id),
    )
