#!/usr/bin/env bash
#
# Gate: who the client is, the per-name limit, and recovery codes.
#
# WHY THIS EXISTS. Behind Cloudflare every sign-in attempt was counted against
# the Cloudflare edge it came through (Authum took the left-most
# X-Forwarded-For entry), so the attempt limit did not limit an attacker and a
# client could even write that entry itself. And with password sign-in off,
# losing every passkey left only a shell command on the server.
#
# WHAT IS CHECKED, against a throwaway container of the Authum image running the
# index.php under test:
#   1. the client is the right-most X-Forwarded-For entry that is not a trusted
#      proxy: an address the client wrote on the left is never taken, a trusted
#      edge is skipped; with no trusted proxies, the right-most entry.
#   2. tries at one name from many addresses stop at the limit.
#   3. recovery codes: made once a fresh sign-in, shown once; a code signs in
#      only to the settings page (no Remote-User for the node, no password
#      change, no re-confirmation); it burns after one use; a wrong code fails.
# Needs root (docker) and an Authum image; without them it prints SKIP, never PASS.
#
# USAGE: sudo tests/authum-login-guard.test.sh [--baseline REF]
set -uo pipefail
HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
ROOT="$(cd "$HERE/.." && pwd)"
SRC_REL="bootstrap/authum/src/index.php"
IMAGE="smart-node-authum:$(cat "$ROOT/bootstrap/authum/VERSION")"
NAME="t4486-authum-$$"
PORT=$(( 20000 + $$ % 20000 ))
FAILS=0
fail() { echo "FAIL: $*"; FAILS=$((FAILS + 1)); }
ok() { echo "ok    $*"; }

if ! docker image inspect "$IMAGE" >/dev/null 2>&1; then
    IMAGE="$(docker inspect smart-node-authum --format '{{.Config.Image}}' 2>/dev/null || true)"
fi
if [[ -z "$IMAGE" ]] || ! docker image inspect "$IMAGE" >/dev/null 2>&1; then
    echo "SKIP  no docker or no Authum image"
    exit 0
fi
WORK="$(mktemp -d)"
cleanup() { docker rm -f "$NAME" "$NAME-plain" >/dev/null 2>&1; rm -rf "$WORK"; }
trap cleanup EXIT
if [[ "${1:-}" == "--baseline" ]]; then
    git -C "$ROOT" show "${2:?}:$SRC_REL" > "$WORK/index.php" || { echo "cannot read $SRC_REL at $2"; exit 2; }
else
    cp "$ROOT/$SRC_REL" "$WORK/index.php"
fi
chmod 644 "$WORK/index.php"
mkdir -p "$WORK/auth" "$WORK/data/ratelimit" "$WORK/data/sessions"
echo '{}' > "$WORK/auth/credentials.json"
start() {  # $1 name, $2 port, $3 trusted proxies
    docker run -d --name "$1" -p "127.0.0.1:$2:80" \
        -v "$WORK/auth:/app/auth" -v "$WORK/data:/app/data" -v "$WORK/index.php:/app/index.php:ro" \
        -e AUTHUM_DOMAIN=.t4486.local -e AUTHUM_RP_ID=t4486.local -e AUTHUM_AUTH_URL=https://auth.t4486.local \
        -e AUTHUM_TRUSTED_PROXIES="$3" "$IMAGE" >/dev/null || { echo "FAIL: container did not start"; exit 1; }
    for _ in $(seq 1 40); do curl -s -o /dev/null "http://127.0.0.1:$2/?action=health" && break; sleep 0.25; done
}
start "$NAME" "$PORT" "172.64.0.0/13, 2606:4700::/32"
HASH=$(docker exec "$NAME" php -r 'echo password_hash("pass-4486", PASSWORD_BCRYPT);')
printf '{"tester":{"password":"%s"},"victim":{"password":"%s"}}' "$HASH" "$HASH" > "$WORK/auth/users.json"
chown -R 82:82 "$WORK/auth" "$WORK/data"
U="http://127.0.0.1:$PORT"
JAR="$WORK/sid"
C() {
    curl -s -D "$WORK/last.h" -H "Cookie: authum_session=$(cat "$JAR" 2>/dev/null)" "$@"
    local n
    n=$(grep -i '^set-cookie: authum_session=' "$WORK/last.h" | tail -1 | sed 's/.*authum_session=\([^;]*\).*/\1/' | tr -d '\r')
    if [[ -n "$n" ]]; then printf '%s' "$n" > "$JAR"; fi
}
login() { C -o /dev/null -H 'Content-Type: application/json' -H "X-Forwarded-For: ${2:-198.51.100.1}" \
              -d "{\"username\":\"tester\",\"password\":\"$1\"}" "$U/?action=password"; }
lastip() { docker logs "$1" 2>&1 | grep -o '"event":"auth_failed"[^}]*' | tail -1 | grep -o '"ip":"[^"]*"' | cut -d'"' -f4; }

# 1. the client address
C -o /dev/null -H 'Content-Type: application/json' -H 'X-Forwarded-For: 6.6.6.6, 203.0.113.9, 172.69.7.131' \
    -d '{"username":"tester","password":"wrong"}' "$U/?action=password"
ip=$(lastip "$NAME")
[[ "$ip" == "203.0.113.9" ]] && ok "behind a trusted edge: the client, not the edge, not what the client wrote" || fail "client address taken as '$ip'"
start "$NAME-plain" "$((PORT + 1))" ""
curl -s -o /dev/null -H 'Content-Type: application/json' -H 'X-Forwarded-For: 6.6.6.6, 203.0.113.10' \
    -d '{"username":"nobody","password":"wrong"}' "http://127.0.0.1:$((PORT + 1))/?action=password"
ip=$(lastip "$NAME-plain")
[[ "$ip" == "203.0.113.10" ]] && ok "no trusted proxies: the address the proxy appended" || fail "plain client address taken as '$ip'"

# 2. one name, many addresses
for i in $(seq 1 20); do
    curl -s -o /dev/null -H 'Content-Type: application/json' -H "X-Forwarded-For: 192.0.2.$i" \
        -d '{"username":"victim","password":"wrong"}' "$U/?action=password"
done
code=$(curl -s -o /dev/null -w '%{http_code}' -H 'Content-Type: application/json' -H 'X-Forwarded-For: 192.0.2.99' \
    -d '{"username":"victim","password":"pass-4486"}' "$U/?action=password")
[[ "$code" == "429" ]] && ok "tries at one name from twenty addresses stop the next (per-name limit 20)" || fail "per-name limit: got $code"

# a sign-in with no page to go back to lands in the Studio
rm -f "$JAR"
out=$(C -H 'Content-Type: application/json' -H 'X-Forwarded-For: 198.51.100.2' -d '{"username":"tester","password":"pass-4486"}' "$U/?action=password")
[[ "$out" == *'"redirect":"https:\/\/studio.example.com\/"'* ]] && ok "a sign-in with nowhere to go back to opens the Studio" || fail "sign-in lands at: $out"

# 3. recovery codes
rm -f "$JAR"
login pass-4486
csrf=$(C "$U/?page=settings" | grep -o 'name="csrf_token" value="[^"]*"' | head -1 | sed 's/.*value="//; s/"$//')
C -o /dev/null --data-urlencode "csrf_token=$csrf" "$U/?action=recovery_codes"
page=$(C "$U/?page=settings")
mapfile -t CODES < <(printf '%s' "$page" | sed -n '/<pre class="recover-codes">/,/<\/pre>/p' | grep -oE '[2-9a-z]{4}-[2-9a-z]{4}-[2-9a-z]{4}')
[[ ${#CODES[@]} -eq 10 ]] && ok "ten codes, shown on the settings page" || fail "codes shown: ${#CODES[@]}"
again=$(C "$U/?page=settings")
[[ "$again" != *'class="recover-codes"'* && "$again" == *"10 unused codes."* ]] && ok "shown once; the page then says how many are left" || fail "codes shown twice or not counted"
grep -q "${CODES[0]:-none}" "$WORK/auth/users.json" && fail "a code is stored in clear" || ok "only hashes are stored"
rm -f "$JAR"
rec() { C -H 'Content-Type: application/json' -H 'X-Forwarded-For: 198.51.100.7' -d "{\"username\":\"tester\",\"code\":\"$1\"}" "$U/?action=recovery"; }
out=$(rec "aaaa-bbbb-cccc")
[[ "$out" == *'"success":false'* ]] && ok "a wrong code fails" || fail "a wrong code: $out"
out=$(rec "${CODES[0]:-none}")
[[ "$out" == *'"success":true'* && "$out" == *'page=settings'* ]] && ok "a code signs in, to the settings page" || fail "a right code: $out"
C -o /dev/null "$U/?action=verify"
hcode=$(grep -m1 '^HTTP' "$WORK/last.h" | awk '{print $2}')
grep -qi '^remote-user:' "$WORK/last.h" && fail "a recovery session reached the node (Remote-User)" || ok "a recovery session gives the node nobody (verify $hcode)"
[[ "$(C "$U/?page=settings")" == *"You signed in with a recovery code"* ]] && ok "the settings page opens and says what to do" || fail "settings page in a recovery session"
csrf=$(C "$U/?page=settings" | grep -o 'name="csrf_token" value="[^"]*"' | head -1 | sed 's/.*value="//; s/"$//')
C -o /dev/null --data-urlencode "csrf_token=$csrf" --data-urlencode current=pass-4486 --data-urlencode new=another-pass-1 \
    --data-urlencode repeat=another-pass-1 "$U/?action=change_password"
rm -f "$JAR"; rec "${CODES[1]:-none}" >/dev/null
C -o /dev/null --data-urlencode "csrf_token=$csrf" --data-urlencode current=pass-4486 --data-urlencode new=another-pass-1 \
    --data-urlencode repeat=another-pass-1 "$U/?action=change_password"
rm -f "$JAR"
out=$(C -H 'Content-Type: application/json' -d '{"username":"tester","password":"pass-4486"}' "$U/?action=password")
[[ "$out" == *'"success":true'* ]] && ok "a recovery session cannot change the password" || fail "the password changed from a recovery session"
rm -f "$JAR"; rec "${CODES[2]:-none}" >/dev/null
out=$(C "$U/?action=reconfirm_challenge&bind=$(printf x | sha256sum | cut -c1-64)")
[[ "$out" == *'Not signed in'* ]] && ok "a recovery session cannot re-confirm an answer" || fail "re-confirm from a recovery session: $out"
rm -f "$JAR"
out=$(rec "${CODES[0]:-none}")
[[ "$out" == *'"success":false'* ]] && ok "a used code does not work again" || fail "a code worked twice"
grep -q '"recovery_codes"' "$WORK/auth/users.json" && [[ $(python3 -c "import json;print(len(json.load(open('$WORK/auth/users.json'))['tester']['recovery_codes']))") == 7 ]] \
    && ok "three used, seven left" || fail "codes left after three uses"

if [[ $FAILS -gt 0 ]]; then echo "RESULT: FAIL ($FAILS)"; exit 1; fi
echo "RESULT: PASS"
