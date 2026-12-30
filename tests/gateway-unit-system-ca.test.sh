#!/usr/bin/env bash
#
# gateway-unit-system-ca.test.sh -- both gateway units point Python at the system CA store.
#
# The door is Python, and Python reads certifi's bundle, not the system store: a model router
# signed by the node's own CA failed with CERTIFICATE_VERIFY_FAILED and the first agent turn came
# back 502 (demo node). render_unit_env, the block both units load, now names the
# system bundle when the node has one, and leaves the line out when it does not.
#
#   tests/gateway-unit-system-ca.test.sh
set -uo pipefail
ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
fail=0
check() { # name expected actual
    if [[ "$2" == "$3" ]]; then echo "[OK]   $1"; else echo "[FAIL] $1: expected '$2', got '$3'"; fail=1; fi
}

# shellcheck source=/dev/null
source <(sed -n '/^render_unit_env() {/,/^}/p' "$ROOT/companions/gateway.sh")
resolve_cli_path() { echo /usr/local/bin/claude; }
FLINT_ABS_PATH=/usr/local/bin/flint WRAPPER_BIN=/usr/local/bin/wrap
BUDGET_NOTIFICATIONS_ENV=/x GATEWAY_CORE_API_ENV=/y

tmp=$(mktemp -d)
trap 'rm -rf "$tmp"' EXIT
touch "$tmp/ca.crt"

check "a node with a system bundle names it" "Environment=SSL_CERT_FILE=$tmp/ca.crt" \
    "$(SN_SYSTEM_CA_BUNDLE="$tmp/ca.crt" render_unit_env | grep '^Environment=SSL_CERT_FILE=')"
check "a node without one gets no line" "" \
    "$(SN_SYSTEM_CA_BUNDLE="$tmp/missing.crt" render_unit_env | grep '^Environment=SSL_CERT_FILE=')"
check "the rest of the block is still there" "Environment=CLI_PATH=/usr/local/bin/claude" \
    "$(SN_SYSTEM_CA_BUNDLE="$tmp/ca.crt" render_unit_env | grep '^Environment=CLI_PATH=')"

# Both units take the shared block, so neither can miss the line.
n=$(grep -c 'render_unit_env' "$ROOT/companions/gateway.sh")
if (( n >= 3 )); then echo "[OK]   both units render the shared block ($n uses)"; else
    echo "[FAIL] render_unit_env used $n times"; fail=1; fi

exit $fail
