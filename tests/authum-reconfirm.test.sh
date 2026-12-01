#!/usr/bin/env bash
#
# Gate: Authum says how a session was signed in, and re-confirms one answer.
#
# WHY THIS EXISTS. The person answers an agent's question in the Studio. An
# ordinary answer is confirmed by their sign-in; an important one by a fresh
# check of THAT answer, with what they sign in with (passkey or password).
# The Studio and core-api learn both facts only from Authum, through the proxy.
#
# WHAT IS CHECKED, against a throwaway container of the Authum image running the
# index.php under test (same harness as authum-signin.test.sh):
#   1. verify always sends Remote-Auth-Method and Remote-Reconfirm, "-" when
#      there is nothing to say, so a header of that name from the browser is
#      replaced by the proxy and can never pass as a fact.
#   2. password re-confirmation: refused signed out, with a wrong password, for
#      a bind that was not asked; accepted with the right one; verify then says
#      "<bind> <time> password"; refused when password sign-in is off.
#   3. passkey re-confirmation with a real P-256 signature: refused without
#      user verification, from a page outside the node, with another user's
#      passkey; accepted on a page of the node; verify says "<bind> <time> passkey".
#   4. passkey sign-in still works (the check it shares with re-confirmation).
# Needs root (docker) and an Authum image; without them it prints SKIP, never PASS.
#
# USAGE: sudo tests/authum-reconfirm.test.sh [--baseline REF]
set -uo pipefail
HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
ROOT="$(cd "$HERE/.." && pwd)"
SRC_REL="bootstrap/authum/src/index.php"
IMAGE="smart-node-authum:$(cat "$ROOT/bootstrap/authum/VERSION")"
NAME="t6190-authum-$$"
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
cleanup() { docker rm -f "$NAME" "$NAME-off" >/dev/null 2>&1; rm -rf "$WORK"; }
trap cleanup EXIT
if [[ "${1:-}" == "--baseline" ]]; then
    git -C "$ROOT" show "${2:?}:$SRC_REL" > "$WORK/index.php" || { echo "cannot read $SRC_REL at $2"; exit 2; }
else
    cp "$ROOT/$SRC_REL" "$WORK/index.php"
fi
chmod 644 "$WORK/index.php"
mkdir -p "$WORK/auth" "$WORK/data/ratelimit" "$WORK/data/sessions"

# Two passkeys, one each for tester and other, made here with known keys.
python3 - "$WORK" <<'EOF'
import json, sys
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.hazmat.primitives import serialization
work = sys.argv[1]
creds = {}
for user in ("tester", "other"):
    key = ec.generate_private_key(ec.SECP256R1())
    open(f"{work}/{user}.key", "wb").write(key.private_bytes(
        serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption()))
    creds[f"cred-{user}"] = {"user": user, "signCount": 0, "publicKey": key.public_key().public_bytes(
        serialization.Encoding.PEM, serialization.PublicFormat.SubjectPublicKeyInfo).decode()}
json.dump(creds, open(f"{work}/auth/credentials.json", "w"))
EOF
start() {  # $1 name, $2 password login on|off
    docker run -d --name "$1" -p "127.0.0.1:$3:80" \
        -v "$WORK/auth:/app/auth" -v "$WORK/data:/app/data" -v "$WORK/index.php:/app/index.php:ro" \
        -e AUTHUM_DOMAIN=.t6190.local -e AUTHUM_RP_ID=t6190.local -e AUTHUM_AUTH_URL=https://auth.t6190.local \
        -e AUTHUM_DEFAULT_REDIRECT=https://studio.t6190.local/ -e AUTHUM_PASSWORD_LOGIN="$2" "$IMAGE" >/dev/null || { echo "FAIL: container did not start"; exit 1; }
    for _ in $(seq 1 40); do curl -s -o /dev/null "http://127.0.0.1:$3/?action=health" && break; sleep 0.25; done
}
start "$NAME" on "$PORT"
HASH=$(docker exec "$NAME" php -r 'echo password_hash("pass-6190", PASSWORD_BCRYPT);')
printf '{"tester":{"password":"%s"},"other":{"password":"%s"}}' "$HASH" "$HASH" > "$WORK/auth/users.json"
chown -R 82:82 "$WORK/auth" "$WORK/data"
U="http://127.0.0.1:$PORT"
# The session cookie is set for the node's domain and marked Secure, so a cookie
# jar would not send it to 127.0.0.1: it is carried by hand, renewed from every
# answer. The headers of the last answer stay in $WORK/last.h.
JAR="$WORK/sid"
C() {
    curl -s -D "$WORK/last.h" -H "Cookie: authum_session=$(cat "$JAR" 2>/dev/null)" "$@"
    local n
    n=$(grep -i '^set-cookie: authum_session=' "$WORK/last.h" | tail -1 | sed 's/.*authum_session=\([^;]*\).*/\1/' | tr -d '\r')
    if [[ -n "$n" ]]; then printf '%s' "$n" > "$JAR"; fi
}
hdr() { C -o /dev/null "$U/?action=verify"; grep -i "^$1:" "$WORK/last.h" | sed 's/^[^:]*: *//' | tr -d '\r'; }
# a WebAuthn assertion for $1 user, challenge $2 (base64), origin $3, flags $4, counter $5
assertion() {
    python3 - "$WORK" "$1" "$2" "$3" "$4" "$5" <<'EOF'
import base64, hashlib, json, sys
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
work, user, challenge, origin, flags, count = sys.argv[1:]
key = serialization.load_pem_private_key(open(f"{work}/{user}.key", "rb").read(), None)
auth = hashlib.sha256(b"t6190.local").digest() + bytes([int(flags)]) + int(count).to_bytes(4, "big")
chal = base64.urlsafe_b64encode(base64.b64decode(challenge)).decode().rstrip("=")
client = json.dumps({"type": "webauthn.get", "challenge": chal, "origin": origin}).encode()
sig = key.sign(auth + hashlib.sha256(client).digest(), ec.ECDSA(hashes.SHA256()))
b = lambda x: base64.b64encode(x).decode()
print(json.dumps({"credentialId": f"cred-{user}", "authenticatorData": b(auth),
                  "clientDataJSON": b(client), "signature": b(sig)}))
EOF
}
field() { python3 -c "import json,sys; print(json.load(sys.stdin).get('$1',''))"; }
BIND=$(printf 'r|publish|' | sha256sum | cut -d' ' -f1)
OTHER=$(printf 'r|skip|' | sha256sum | cut -d' ' -f1)

# 4 + 1: sign in with tester's passkey on Authum's own page
CH=$(C "$U/?action=challenge" | field challenge)
out=$(C -H 'Content-Type: application/json' -d "$(assertion tester "$CH" https://auth.t6190.local 5 1)" "$U/?action=authenticate")
[[ "$out" == *'"success":true'* ]] && ok "passkey sign-in works through the shared check" || { fail "passkey sign-in refused: $out"; }
[[ "$(hdr Remote-Auth-Method)" == "passkey" ]] && ok "verify: signed in with a passkey" || fail "verify method: '$(hdr Remote-Auth-Method)'"
[[ "$(hdr Remote-Reconfirm)" == "-" ]] && ok "verify: no re-confirmation, said as '-'" || fail "verify reconfirm: '$(hdr Remote-Reconfirm)'"

# 3: passkey re-confirmation
rc() { C -H 'Content-Type: application/json' -d "$1" "$U/?action=reconfirm"; }
CH=$(C "$U/?action=reconfirm_challenge&bind=$BIND" | field challenge)
[[ -n "$CH" ]] && ok "a re-confirmation challenge for one answer" || fail "no re-confirmation challenge"
a=$(assertion tester "$CH" https://studio.t6190.local 1 2 | python3 -c "import json,sys; d=json.load(sys.stdin); d['bind']='$BIND'; print(json.dumps(d))")
[[ "$(rc "$a")" == *'"success":false'* ]] && ok "refused: the person was present but not verified" || fail "accepted without user verification"
CH=$(C "$U/?action=reconfirm_challenge&bind=$BIND" | field challenge)
a=$(assertion tester "$CH" https://other.t6190.local 5 3 | python3 -c "import json,sys; d=json.load(sys.stdin); d['bind']='$BIND'; print(json.dumps(d))")
[[ "$(rc "$a")" == *'"success":false'* ]] && ok "refused: made on another page than the Studio" || fail "accepted from another site"
CH=$(C "$U/?action=reconfirm_challenge&bind=$BIND" | field challenge)
a=$(assertion other "$CH" https://studio.t6190.local 5 1 | python3 -c "import json,sys; d=json.load(sys.stdin); d['bind']='$BIND'; print(json.dumps(d))")
[[ "$(rc "$a")" == *'"success":false'* ]] && ok "refused: another person's passkey" || fail "accepted another user's passkey"
CH=$(C "$U/?action=reconfirm_challenge&bind=$BIND" | field challenge)
a=$(assertion tester "$CH" https://studio.t6190.local 5 4 | python3 -c "import json,sys; d=json.load(sys.stdin); d['bind']='$BIND'; print(json.dumps(d))")
out=$(rc "$a")
[[ "$out" == *'"success":true'* ]] && ok "accepted: verified, on a page of the node" || fail "a right passkey re-confirmation refused: $out"
r=$(hdr Remote-Reconfirm)
[[ "$r" =~ ^$BIND\ [0-9]+\ passkey$ ]] && ok "verify: re-confirmed this answer with a passkey" || fail "verify reconfirm after passkey: '$r'"

# 2: password re-confirmation, a fresh session of the same person
rm -f "$JAR"
out=$(C -H 'Content-Type: application/json' -d '{"bind":"'"$BIND"'","password":"pass-6190"}' "$U/?action=reconfirm")
[[ "$out" == *'Not signed in'* ]] && ok "refused signed out" || fail "re-confirmation without a session: $out"
C -o /dev/null -H 'Content-Type: application/json' -d '{"username":"tester","password":"pass-6190"}' "$U/?action=password"
[[ "$(hdr Remote-Auth-Method)" == "password" ]] && ok "verify: signed in with a password" || fail "verify method after password: '$(hdr Remote-Auth-Method)'"
C -o /dev/null "$U/?action=reconfirm_challenge&bind=$BIND"
out=$(C -H 'Content-Type: application/json' -d '{"bind":"'"$OTHER"'","password":"pass-6190"}' "$U/?action=reconfirm")
[[ "$out" == *'"success":false'* ]] && ok "refused: a bind that was not asked" || fail "accepted another answer's bind"
C -o /dev/null "$U/?action=reconfirm_challenge&bind=$BIND"
out=$(C -H 'Content-Type: application/json' -d '{"bind":"'"$BIND"'","password":"wrong"}' "$U/?action=reconfirm")
[[ "$out" == *'Wrong password'* ]] && ok "refused: wrong password" || fail "wrong password: $out"
C -o /dev/null "$U/?action=reconfirm_challenge&bind=$BIND"
out=$(C -H 'Content-Type: application/json' -d '{"bind":"'"$BIND"'","password":"pass-6190"}' "$U/?action=reconfirm")
[[ "$out" == *'"success":true'* ]] && ok "accepted: the right password" || fail "right password refused: $out"
r=$(hdr Remote-Reconfirm)
[[ "$r" =~ ^$BIND\ [0-9]+\ password$ ]] && ok "verify: re-confirmed this answer with the password" || fail "verify reconfirm after password: '$r'"

# 2: password sign-in off -> no password re-confirmation either
start "$NAME-off" off "$((PORT + 1))"
U2="http://127.0.0.1:$((PORT + 1))"
rm -f "$JAR"
CH=$(C "$U2/?action=challenge" | field challenge)
C -o /dev/null -H 'Content-Type: application/json' \
    -d "$(assertion tester "$CH" https://auth.t6190.local 5 9)" "$U2/?action=authenticate"
ans=$(C "$U2/?action=reconfirm_challenge&bind=$BIND")
[[ "$ans" == *'"password":false'* ]] && ok "password sign-in off: the challenge offers no password" || fail "offers a password when sign-in by password is off: $ans"
out=$(C -H 'Content-Type: application/json' -d '{"bind":"'"$BIND"'","password":"pass-6190"}' "$U2/?action=reconfirm")
[[ "$out" == *'"success":false'* ]] && ok "password sign-in off: a password does not re-confirm" || fail "password re-confirmed while password sign-in is off"

if [[ $FAILS -gt 0 ]]; then echo "RESULT: FAIL ($FAILS)"; exit 1; fi
echo "RESULT: PASS"
