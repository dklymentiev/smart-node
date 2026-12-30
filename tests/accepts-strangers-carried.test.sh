#!/usr/bin/env bash
# The node-wide inbound switch became one per agent. An update silences
# nobody: a node that answered everybody keeps the agents it has open, one that
# refused strangers keeps refusing, and it happens once.
set -uo pipefail
ROOT="$(cd "$(dirname "$0")/.." && pwd)"
W="$(mktemp -d)"; trap "rm -rf \"$W\"" EXIT
SRC="$ROOT/companions/communication.sh"
rc=0
{ awk "/^_envfile_get\\(\\)/,/^}/" "$ROOT/bootstrap/lib.sh"; awk "/^keep_open_doors\\(\\)/,/^}/" "$SRC"; } > "$W/fn.sh"
grep -q "^keep_open_doors()" "$W/fn.sh" && grep -q "^_envfile_get()" "$W/fn.sh" \
    || { echo "  FAIL keep_open_doors or _envfile_get not found"; exit 1; }

check() {  # name, .env content or "absent", expected number of updates
    rm -f "$W/.env" "$W/sql"; : > "$W/sql"
    [ "$2" = absent ] || printf "%s\n" "$2" > "$W/.env"
    ENV_FILE="$W/.env" SQL_LOG="$W/sql" bash -c ". \"$W/fn.sh\"; log(){ :; }; die(){ exit 9; }
        psql_core(){ printf \"%s\\n\" \"\$*\" >> \"\$SQL_LOG\"; }; keep_open_doors" || { echo "  FAIL $1: died"; rc=1; return; }
    local n; n=$(grep -c "SET accepts_strangers = true" "$W/sql")
    if [ "$n" = "$3" ]; then echo "  ok   $1"; else echo "  FAIL $1 (updates: $n, wanted $3)"; rc=1; fi
}
check "a fresh install leaves every agent closed" absent 0
check "a node that never had the switch keeps its agents open" "DISPATCH_INTERVAL=3" 1
check "a node with the gate off keeps its agents open" "CONTACT_GATE_INBOUND=off" 1
check "a node with the gate on keeps refusing" "CONTACT_GATE_INBOUND=on" 0
check "a node that already moved is not touched again" "CONTACT_GATE_INBOUND=per-agent" 0

n=$(grep -cE "^    keep_open_doors$" "$SRC")
before=$(grep -A1 -E "^    keep_open_doors$" "$SRC" | grep -cE "^    write_env$")
if [ "$n" = 2 ] && [ "$before" = 2 ]; then echo "  ok   install and update carry it over before the .env is rewritten"
else echo "  FAIL called $n times, $before of them right before write_env"; rc=1; fi
exit $rc
