#!/usr/bin/env bash
# A backup that failed stops the update before anything is installed: the node was changed
# with no way back and, an earlier phase having failed, without being checked either.
set -uo pipefail
REPO="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
D="$(mktemp -d)"; trap 'rm -rf "$D"' EXIT
mkdir -p "$D/tools" "$D/orchestrator" "$D/bin"
cp "$REPO/tools/update-on.sh" "$REPO/tools/grants-snapshot.py" "$D/tools/"
printf '#!/bin/sh\necho ran > "%s/installed"\nexit 1\n' "$D" > "$D/orchestrator/install-on.sh"
printf '#!/bin/sh\nfor last; do :; done\ncase "$last" in *"test -x"*) exit 0;; *sn-backup*) echo "No space left on device"; exit $BACKUP_RC;; esac\necho "{}"\n' > "$D/bin/ssh"
printf '#!/bin/sh\nexit 0\n' > "$D/bin/scp"
chmod +x "$D/orchestrator/install-on.sh" "$D/bin/ssh" "$D/bin/scp"; touch "$D/key"
FAILED=0
run() { rm -f "$D/installed"
        BACKUP_RC="$1" PATH="$D/bin:$PATH" timeout 40 bash "$D/tools/update-on.sh" --ip 192.0.2.1 --ssh-user x \
            --ssh-key "$D/key" --name "stub$$" --skip-smoke "${@:2}" > "$D/out" 2>&1; }
check() { if [[ "$2" == "$3" ]]; then echo "  ok   $1"; else echo "  FAIL $1 (got $3)"; FAILED=1; fi; }
installed() { if [[ -e "$D/installed" ]]; then echo yes; else echo no; fi; }
run 1; rc=$?
check "a failed backup installs nothing" no "$(installed)"
check "and the update says it failed" yes "$([[ $rc -ne 0 && $rc -ne 124 ]] && echo yes || echo "no, rc=$rc")"
run 0
check "a good backup lets the installer run" yes "$(installed)"
run 1 --no-backup
check "--no-backup is the owner's word to go on without" yes "$(installed)"
rm -f /tmp/sn-update-stub$$-*
exit $FAILED
