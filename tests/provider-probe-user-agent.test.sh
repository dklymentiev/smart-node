#!/usr/bin/env bash
#
# The provider check names itself, and a proxy's refusal is not blamed on the key.
#
# WHAT WENT WRONG. Studio's first-run page checks a custom model address with
# core-api's _ask (routes/gateway_secrets.py), which sends plain urllib requests.
# urllib's default agent, "Python-urllib/3.x", is on Cloudflare's bot list: it
# answers 403, error 1010, before the request reaches the model. Every Runpod
# proxy address sits behind Cloudflare. _ask mapped any 403 to "the address did
# not accept the key", so the owner was told a right key was wrong and the
# reader of the setup guide could not get past the AI step (reader run
# 2026-12-13). curl, httpx, requests and the OpenAI SDK all passed.
#
# THE PROPERTIES:
#   1. a request through _ask reaches an address that refuses Python-urllib
#   2. a 403 carrying a Cloudflare page says a proxy refused, not the key
#   3. a plain 401 still says the key was not accepted
#
# The test runs the real _ask, taken from the source by its syntax tree, against
# a local server that behaves like the proxy; fastapi is stubbed, nothing else.
#
#   tests/provider-probe-user-agent.test.sh                  # working tree, PASS
#   tests/provider-probe-user-agent.test.sh --baseline REF   # git:REF, expect FAIL
set -uo pipefail

HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO="$(cd "$HERE/.." && pwd)"
BASELINE=""
[[ "${1:-}" == "--baseline" ]] && BASELINE="${2:-}"
SRC=companions/core-api/routes/gateway_secrets.py

TMP=$(mktemp)
trap 'rm -f "$TMP"' EXIT
if [[ -n "$BASELINE" ]]; then
    echo "provider probe user agent (git:$BASELINE)"
    git -C "$REPO" show "$BASELINE:$SRC" > "$TMP" 2>/dev/null
else
    echo "provider probe user agent (working tree)"
    cat "$REPO/$SRC" > "$TMP"
fi

python3 - "$TMP" <<'PY'
import ast, http.server, json, ssl, sys, threading, types, urllib.error, urllib.request

src = open(sys.argv[1]).read()
tree = ast.parse(src)
want = {"_ask", "_unreachable"}
funcs = [n for n in tree.body if isinstance(n, ast.FunctionDef) and n.name in want]

class HTTPException(Exception):
    def __init__(self, status_code, detail):
        super().__init__(detail); self.status_code = status_code; self.detail = detail

ns = {"urllib": urllib, "json": json, "ssl": ssl, "HTTPException": HTTPException}
exec(compile(ast.Module(body=funcs, type_ignores=[]), "gateway_secrets", "exec"), ns)
_ask = ns["_ask"]

CF_PAGE = b'{"type":"https://developers.cloudflare.com/support/troubleshooting/http-status-codes/cloudflare-1xxx-errors/error-1010/","title":"Error 1010: Access denied"}'

class Proxy(http.server.BaseHTTPRequestHandler):
    def log_message(self, *a): pass
    def do_GET(self):
        if self.path == "/v1/models":
            if self.headers.get("User-Agent", "").startswith("Python-urllib"):
                self.send_response(403); self.end_headers(); self.wfile.write(CF_PAGE); return
            self.send_response(200); self.end_headers(); self.wfile.write(b'{"data":[{"id":"m"}]}'); return
        if self.path == "/cf/models":       # refuses everyone, the Cloudflare way
            self.send_response(403); self.end_headers(); self.wfile.write(CF_PAGE); return
        self.send_response(401); self.end_headers(); self.wfile.write(b'{"error":"invalid api key"}')

srv = http.server.HTTPServer(("127.0.0.1", 0), Proxy)
threading.Thread(target=srv.serve_forever, daemon=True).start()
base = f"http://127.0.0.1:{srv.server_port}"

failed = 0
def check(name, fn):
    global failed
    try:
        ok, got = fn()
    except Exception as e:
        ok, got = False, repr(e)
    print(f"  {'ok  ' if ok else 'FAIL'} {name}" + ("" if ok else f" (got {got})"))
    failed += 0 if ok else 1

def reaches():
    d = _ask(urllib.request.Request(base + "/v1/models"))
    return d.get("data", [{}])[0].get("id") == "m", d

def proxy_said():
    try:
        _ask(urllib.request.Request(base + "/cf/models")); return False, "no error"
    except HTTPException as e:
        return "proxy" in e.detail and "key" in e.detail and "not checked" in e.detail, e.detail

def key_said():
    try:
        _ask(urllib.request.Request(base + "/bad/models")); return False, "no error"
    except HTTPException as e:
        return e.detail == "the address did not accept the key", e.detail

check("a request reaches an address that refuses the Python-urllib agent", reaches)
check("a Cloudflare 403 says a proxy refused, not that the key was wrong", proxy_said)
check("a plain 401 still says the key was not accepted", key_said)
srv.shutdown()
print()
print("FAIL  %d check(s)" % failed if failed else "PASS")
sys.exit(1 if failed else 0)
PY
