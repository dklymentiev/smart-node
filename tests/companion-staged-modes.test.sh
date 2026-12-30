#!/usr/bin/env bash
# A companion's source reaches the node with git's modes, not the checkout's.
# A file left 0770 in the checkout was installed unreadable to agents and John's
# agents MCP server failed to start (demo node 2026-12-22).
set -euo pipefail
repo="$(cd "$(dirname "$0")/.." && pwd)"
f="$repo/orchestrator/install-on.sh"
tmp="$(mktemp -d)"
trap 'rm -rf "$tmp"' EXIT

fail() { echo "FAIL: $*"; exit 1; }

# the staged dir is normalized after the sidecars are pushed
# grep reads to the end: with -q it left early and awk died of SIGPIPE, which pipefail
# turned into a failure every second run
awk '/^run_companion\(\) \{/{on=1} on' "$f" | grep "chmod -R a+rX,go-w '\$rdir'" >/dev/null \
    || fail "run_companion does not normalize the staged modes"

# the same chmod on a tree shaped like the bad checkout gives git's modes
mkdir -p "$tmp/core-api"
echo x > "$tmp/core-api/mcp_agents.py"; chmod 0770 "$tmp/core-api/mcp_agents.py"
echo y > "$tmp/core-api/dispatch.py";   chmod 0660 "$tmp/core-api/dispatch.py"
chmod 0700 "$tmp/core-api"
chmod -R a+rX,go-w "$tmp/core-api"
[ "$(stat -c %a "$tmp/core-api/mcp_agents.py")" = 755 ] || fail "an executable did not come out 755"
[ "$(stat -c %a "$tmp/core-api/dispatch.py")" = 644 ] || fail "a plain file did not come out 644"
[ "$(stat -c %a "$tmp/core-api")" = 755 ] || fail "a directory did not come out 755"
echo "PASS companion-staged-modes"
