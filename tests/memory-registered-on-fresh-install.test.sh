#!/usr/bin/env bash
# A fresh node offers its memory to agents.
# Memory is installed before core-api, because core-api writes the address of memory into its own unit. But the
# records of a companion are written through core-api, which was not there yet: both were refused with a warning,
# the install passed validation, and the memory of the new node could not be given to any agent.
set -u
cd "$(dirname "$0")/.."
fail=0; ok() { echo "  ok   $1"; }; no() { echo "  FAIL $1"; fail=1; }
order="$(grep -oE '^ +run_companion (memory|core-api) ' orchestrator/install-on.sh | awk '{print $2}' | xargs)"
[ "$order" = "memory core-api memory" ] && ok "memory registers again once core-api is up" || no "order is: $order"

# the check of validate.sh, run for real against a stand-in for the registry
check="$(grep -A1 'memory is registered as a tool server' validate.sh)"
[ -n "$check" ] || { no "validate.sh does not look at it"; echo FAIL; exit 1; }
tmp="$(mktemp -d)"; trap 'rm -rf "$tmp"' EXIT; touch "$tmp/memory.state"
printf '#!/bin/sh\ncat "%s/answer"\n' "$tmp" > "$tmp/curl"; chmod +x "$tmp/curl"
errors() (
    export PATH="$tmp:$PATH"; SMART_NODE_STATE_DIR="$tmp"; n=0
    verify_check() { shift; "$@" >/dev/null 2>&1 || n=1; }
    eval "$check"; echo "$n"
)
echo '{"servers": [{"slug": "doci"}, {"slug": "mesh"}]}' > "$tmp/answer"
[ "$(errors)" = 0 ] && ok "a registered memory passes" || no "a registered memory is refused"
echo '{"servers": [{"slug": "doci"}]}' > "$tmp/answer"
[ "$(errors)" = 1 ] && ok "a memory nobody can be given is reported" || no "a missing record passes"
rm "$tmp/memory.state"
[ "$(errors)" = 0 ] && ok "a node without memory is not asked for it" || no "a node without memory fails"
[ $fail = 0 ] && echo PASS || { echo FAIL; exit 1; }
