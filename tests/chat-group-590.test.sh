#!/usr/bin/env bash
# The Studio chat (task 590, docs/chat-contract.md): the companion tests that pin
# it, run by the release gate. They lived in the components and no gate ran them
# (task 590 review D9), so a later edit could break the chat with every gate green.
#
#   tests/chat-group-590.test.sh
#
# Each part runs with its component's python (SN_BRIN_PY, SN_GATEWAY_PY,
# CORE_API_PY; default: the node's venvs). A part whose python, node or initdb is
# not on this machine cannot run here (exit 2), which the gate reports apart from
# a failure. core-api's tests start a throwaway postgres (disposable_pg) and so
# need initdb and a user that is not root.
set -uo pipefail
ROOT="$(cd "$(dirname "$0")/.." && pwd)"
C="$ROOT/companions"
fail=0
cannot=()
part() { # name, rc: 0 ok, 77 cannot run here, anything else a failure (pytest's
         # own 2 is a collection error: a broken import is a failure, not a skip)
    if [[ $2 -eq 0 ]]; then echo "  ok   $1"
    elif [[ $2 -eq 77 ]]; then echo "  SKIP $1"; cannot+=("$1")
    else echo "  FAIL $1"; fail=1; fi
}
# The component's python: the one named, else the node's venv, else the first
# python on PATH that has what the part needs (tests/run-source.sh puts its test
# python first). Nothing found is "cannot run here", said by name.
pick() { # needs, candidates...
    local need="$1" c; shift
    for c in "$@"; do
        [[ -n "$c" ]] || continue
        { [[ -x "$c" ]] || command -v "$c" >/dev/null 2>&1; } && "$c" -c "$need" 2>/dev/null             && { echo "$c"; return 0; }
    done
    return 1
}

# Studio: pure, no server (the route and e2e tests need running services)
if command -v node >/dev/null 2>&1; then
    (cd "$C/studio" && node --test test/chat-shell-model.test.mjs test/chat-author-from-record.test.mjs \
        test/chat-one-stream.test.mjs test/chat-send-accepted.test.mjs test/live-chat.test.mjs \
        test/live-indicator.test.mjs test/read-receipts.test.mjs test/queue-cancel.test.mjs \
        test/thinking-settles.test.mjs test/compacting-label.test.mjs >/tmp/chat590-studio.$$ 2>&1)
    rc=$?; [[ $rc -ne 0 ]] && tail -20 /tmp/chat590-studio.$$; rm -f /tmp/chat590-studio.$$
    part "studio chat tests" $rc
else
    part "studio chat tests (no node)" 77
fi

# brin: the turn's record on the bus, the tail, a 202 turn's watch
if BRIN_PY="$(pick 'import pytest, httpx, mcp' "${SN_BRIN_PY:-}" /opt/smart-node/dispatcher/venv/bin/python python3)"; then
    (cd "$C/brin" && PGHOST=/nonexistent-guard "$BRIN_PY" -m pytest -q -p no:cacheprovider \
        tests/test_turn_watch.py tests/test_chat_record.py tests/test_wake_text.py 2>&1 | tail -15)
    part "brin chat tests" "${PIPESTATUS[0]}"
else
    part "brin chat tests (no python with pytest, httpx and mcp; set SN_BRIN_PY)" 77
fi

# gateway: a turn's end on the bus, the queue and the handoff, the live line
if GW_PY="$(pick 'import pytest, fastapi, httpx' "${SN_GATEWAY_PY:-}" /opt/smart-node/gateway/venv/bin/python python3)"; then
    (cd "$C/gateway" && PGHOST=/nonexistent-guard SMARTNODE_DB_DSN=host=/nonexistent-guard \
        "$GW_PY" -m pytest -q -p no:cacheprovider --noconftest \
        tests/test_context_handoff.py tests/test_turn_reaches_the_bus.py tests/test_live_progress.py 2>&1 | tail -15)
    part "gateway chat tests" "${PIPESTATUS[0]}"
else
    part "gateway chat tests (no python with pytest, fastapi and httpx; set SN_GATEWAY_PY)" 77
fi

# core-api: the chat's rows, calls, receipts, indexes (a throwaway postgres)
initdb_ok() { command -v initdb >/dev/null 2>&1 || ls /usr/lib/postgresql/*/bin/initdb >/dev/null 2>&1; }
if [[ $(id -u) -ne 0 ]] && initdb_ok     && CORE_PY="$(pick 'import pytest, fastapi, psycopg2' "${CORE_API_PY:-}" /opt/smart-node/core-api/venv/bin/python python3)"; then
    (cd "$C/core-api" && PGHOST=/nonexistent-guard SMARTNODE_DB_DSN=host=/nonexistent-guard \
        SN_AGENTS_ROOT=/tmp/agents-guard SN_AGENT_TEMPLATE=/tmp/template-guard \
        "$CORE_PY" -m pytest -q -p no:cacheprovider --noconftest \
        tests/test_webchat_turn_record.py tests/test_agents_in_chat.py tests/test_chat_tail.py \
        tests/test_chat_bus_indexes.py tests/test_delivery_guard.py 2>&1 | tail -15)
    part "core-api chat tests" "${PIPESTATUS[0]}"
else
    part "core-api chat tests (needs a non-root user, initdb and a python with pytest, fastapi and psycopg2)" 77
fi

if [[ $fail -ne 0 ]]; then echo "FAIL: Studio chat"; exit 1; fi
if [[ ${#cannot[@]} -gt 0 ]]; then echo "could not run here: ${cannot[*]}"; exit 2; fi
echo "PASS: Studio chat"
