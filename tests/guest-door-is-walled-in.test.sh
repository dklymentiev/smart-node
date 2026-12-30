#!/usr/bin/env bash
# The guests door is the one process strangers reach: it must have no network, no
# key and no group of the node, and must never be installed unless the owner asks.
set -uo pipefail
cd "$(dirname "$0")/.."
fail=0; ok() { if eval "$2"; then echo "ok   $1"; else echo "FAIL $1"; fail=1; fi; }
U=companions/guest/systemd/smart-node-guest.service
for l in PrivateNetwork=true User=smart-node-guest Group=smart-node-guest NoNewPrivileges=true ProtectSystem=strict CapabilityBoundingSet=; do
    ok "unit: $l" "grep -qx \"$l\" $U"
done
ok "the unit reads no settings file"          "! grep -q EnvironmentFile $U"
ok "the user joins no group of the node"      "grep -q -- \"--user-group\" companions/guest.sh && ! grep -qE \"usermod|create_service_user\" companions/guest.sh"
ok "files are readable by the door, whatever the modes of the source" "grep -q -- \"--chmod=D755,F644\" companions/guest.sh"
ok "the installer waits for the page"         "grep -q \"does not answer on port\" companions/guest.sh"
ok "off unless asked for or already there"    "grep -qF \"\\\"\\\$GUEST_LINKS\\\" -eq 1 || \\\"\\\$_guest_prev\\\" == yes\" orchestrator/install-on.sh"
ok "off by default"                           "grep -qx GUEST_LINKS=0 orchestrator/install-on.sh"
ok "core-api starts without the module"       "grep -qx \"EnvironmentFile=-/etc/smart-node/guest.env\" companions/core-api.sh"
if command -v node >/dev/null; then ok "the door itself" "node --test companions/guest/test/*.mjs >/dev/null 2>&1"; fi
exit $fail
