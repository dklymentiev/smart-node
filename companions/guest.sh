#!/bin/bash
#
# guest.sh -- Smart Node installer, Layer C companion: guest links.
#
# Runs INSIDE the target node as root. Idempotent. Off by default: nothing installs it
# unless install-on.sh is given --guest-links.
#
# Creates:
#   - OS user and group smart-node-guest, in no other group of the node
#   - /run/smart-node/guest (tmpfiles.d), where core-api opens the guests' socket
#   - /etc/smart-node/guest.env, read by core-api: the socket, the public address, brin's
#     address. No secret in it
#   - /opt/smart-node/guest, smart-node-guest.socket (port 8051), smart-node-guest.service
#   - the route guest.<domain>, with no sign-in: it is for people from outside
#
# Usage:
#   guest.sh                   full run
#   guest.sh --contracts-only  the same: it is all contracts and a few small files
#   guest.sh --verify          check; exit 0 / N failures
#   guest.sh --status          read the stage state
#   guest.sh --uninstall       close the door; links and chats stay in the database
#   guest.sh --help            this message

set -euo pipefail

case "${1:-}" in
    --help|-h) awk '/^#!/ {next} /^[^#]/ {exit} {sub(/^# ?/, ""); print}' "$0"; exit 0 ;;
esac

STAGE_ID="guest"
STAGE_VERSION="1.0.0"
SRC="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)/guest"
INSTALL_DIR="/opt/smart-node/guest"
GUEST_USER="smart-node-guest"
CORE_USER="smart-node-core-api"
CORE_UNIT="smart-node-core-api.service"
SOCKET_DIR="/run/smart-node/guest"
SOCKET="$SOCKET_DIR/core-api.sock"
ENV_FILE="/etc/smart-node/guest.env"
TMPFILES="/etc/tmpfiles.d/smart-node-guest.conf"
ROUTE="/etc/smart-node/traefik/dynamic/71-guest.yml"
UNITS=(smart-node-guest.socket smart-node-guest.service)
PORT=8051

LIB="/usr/local/lib/smart-node/lib.sh"
[[ -r "$LIB" ]] || { echo "[ERROR] lib.sh not installed ($LIB) -- run B01-core first" >&2; exit 1; }
# shellcheck source=/dev/null
source "$LIB"

derive_domain() {
    [[ -n "${SMART_NODE_DOMAIN:-}" ]] && return 0
    [[ -f /etc/smart-node/routing.env ]] || die "no /etc/smart-node/routing.env -- run B03-routing first"
    # shellcheck source=/dev/null
    source /etc/smart-node/routing.env
    SMART_NODE_DOMAIN="${SMART_NODE_DOMAIN:-}"
}

served() { public_route_eligible "${SMART_NODE_DOMAIN:+guest.$SMART_NODE_DOMAIN}"; }

put() {   # put MODE FILE < text
    local tmp; tmp=$(mktemp); cat > "$tmp"
    install -m "$1" -o root -g root "$tmp" "$2"
    rm -f "$tmp"
    manifest_record file "$2"
}

run_intent() {
    require_root
    log "companion guest -- start"
    derive_domain
    local node_bin; node_bin=$(command -v node) || die "node is missing -- install the studio companion first"
    [[ -f /opt/smart-node/studio/public/ui/tokens.css ]] || die "the UI kit is missing -- install the studio companion first"
    id "$CORE_USER" >/dev/null 2>&1 || die "core-api is not installed"

    # a group of its own and no other: the node's groups open doors to its services
    id "$GUEST_USER" >/dev/null 2>&1 \
        || useradd --system --user-group --no-create-home --shell /usr/sbin/nologin "$GUEST_USER" \
        || die "useradd $GUEST_USER failed"
    manifest_record user "$GUEST_USER"

    put 0644 "$TMPFILES" <<CONF
# Smart Node: where core-api opens the guests' socket. Generated; do not edit.
d /run/smart-node 0755 root root -
d $SOCKET_DIR 2750 $CORE_USER $GUEST_USER -
CONF
    systemd-tmpfiles --create "$TMPFILES" || die "could not create $SOCKET_DIR"

    local brin_port url="" before=""
    brin_port=$(_envfile_get /opt/smart-node/dispatcher/.env PORT)
    if served; then url="$(web_scheme)://guest.$SMART_NODE_DOMAIN"; fi
    [[ -f "$ENV_FILE" ]] && before=$(cat "$ENV_FILE")
    put 0644 "$ENV_FILE" <<CONF
# Smart Node: guest links, read by core-api. Written by guest.sh; do not edit.
CORE_API_GUEST_UDS=$SOCKET
CORE_API_GUEST_GROUP=$GUEST_USER
GUEST_PUBLIC_URL=$url
BRIN_URL=http://127.0.0.1:${brin_port:-8101}
CONF

    install -d -m 0755 -o root -g root "$INSTALL_DIR"
    rsync -a --delete --chown=root:root --chmod=D755,F644 --exclude=test "$SRC/" "$INSTALL_DIR/"
    manifest_record dir "$INSTALL_DIR"
    local u
    for u in "${UNITS[@]}"; do
        sed "s#^ExecStart=/usr/bin/node #ExecStart=$node_bin #" "$SRC/systemd/$u" | put 0644 "/etc/systemd/system/$u"
        manifest_record systemd-unit "$u"
    done

    # core-api opens the socket when it starts, so it starts again only if something changed
    if [[ "$before" != "$(cat "$ENV_FILE")" || ! -S "$SOCKET" ]]; then
        systemctl restart "$CORE_UNIT" || die "core-api did not restart"
        for _ in $(seq 1 60); do [[ -S "$SOCKET" ]] && break; sleep 1; done
        [[ -S "$SOCKET" ]] || die "core-api did not open $SOCKET"
    fi
    systemctl daemon-reload
    systemctl enable "${UNITS[@]}" >/dev/null 2>&1 || die "systemctl enable failed"
    systemctl restart smart-node-guest.socket smart-node-guest.service || die "the door did not start"
    # started is not serving: a process that dies at once is still "started" to systemd
    for _ in $(seq 1 15); do curl -fsS -m 2 -o /dev/null "http://127.0.0.1:$PORT/" 2>/dev/null && break; sleep 1; done
    curl -fsS -m 5 -o /dev/null "http://127.0.0.1:$PORT/" \
        || die "the door does not answer on port $PORT -- see: journalctl -u smart-node-guest"

    local cidr
    cidr=$(docker network inspect "${SMART_NODE_DOCKER_NETWORK:-smart-node}" \
        --format '{{range .IPAM.Config}}{{.Subnet}} {{end}}' 2>/dev/null | tr ' ' '\n' | grep -m1 . || true)
    if command -v ufw >/dev/null 2>&1 && [[ -n "$cidr" ]]; then
        ufw allow from "$cidr" to any port "$PORT" proto tcp >/dev/null 2>&1 || true
    fi

    if [[ -n "$url" ]]; then
        install -d "$(dirname "$ROUTE")"
        put 0644 "$ROUTE" <<CONF
# Smart Node: the guests' door. No sign-in on purpose: a guest shows a link.
# Written by guest.sh@$STAGE_VERSION.
http:
  routers:
    smart-node-guest:
      rule: "Host(\`guest.$SMART_NODE_DOMAIN\`)"
      entryPoints: ["$(web_entry)"]
      service: "smart-node-guest"
      $(web_tls_yaml)
  services:
    smart-node-guest:
      loadBalancer:
        servers:
          - url: "http://host.docker.internal:$PORT"
CONF
    else
        retire_route guest "$ROUTE" "$PUBLIC_ROUTE_SKIP_REASON"
    fi

    register_companion "$STAGE_ID" "$STAGE_VERSION" "core-api,dispatcher,studio"
    report_section "Companion guest" "- Guest links: ${url:-no public address}
- The door: smart-node-guest.service, port $PORT, no network of its own"
    stage_mark "$STAGE_ID" done "version=guest@$STAGE_VERSION"
    log "companion guest -- done"
}

run_verify() {
    VERIFY_TOTAL=0 VERIFY_ERRORS=0
    derive_domain
    verify_check "the guests' socket is open"            test -S "$SOCKET"
    verify_check "the door is running"                   systemctl is-active smart-node-guest.service
    verify_check "the door starts with the node"         systemctl is-enabled "${UNITS[@]}"
    verify_check "the page answers"                      curl -fsS -m 5 -o /dev/null "http://127.0.0.1:$PORT/"
    # 403 is core-api's own answer to a wrong link; anything else means the door does not reach it
    verify_check "the door reaches core-api"             bash -c "[[ \$(curl -s -m 5 -o /dev/null -w '%{http_code}' -H 'Content-Type: application/json' -d '{\"link\":\"verify\"}' http://127.0.0.1:$PORT/api/enter) == 403 ]]"
    verify_check "its user is in no other group"         bash -c "[[ \$(id -nG $GUEST_USER) == $GUEST_USER ]]"
    verify_check "its user cannot open the agents' socket" bash -c "! runuser -u $GUEST_USER -- test -r /run/smart-node/api/core-api.sock"
    verify_check "the door has no network"               bash -c "[[ \$(nsenter -t \$(systemctl show -p MainPID --value smart-node-guest.service) -n ip -o link | wc -l) == 1 ]]"
    if served; then verify_check "route present" test -f "$ROUTE"
    else verify_check "no route this node cannot serve" test ! -f "$ROUTE"; fi
    if (( VERIFY_ERRORS > 0 )); then echo "[FAIL] $VERIFY_ERRORS check(s) failed" >&2; exit "$VERIFY_ERRORS"; fi
    echo "[OK] $VERIFY_TOTAL/$VERIFY_TOTAL checks passed"
}

run_uninstall() {
    require_root
    systemctl disable --now "${UNITS[@]}" 2>/dev/null || true
    rm -f "$ROUTE" "$TMPFILES" "$ENV_FILE" "${UNITS[@]/#//etc/systemd/system/}"
    systemctl daemon-reload
    rm -rf "$INSTALL_DIR"
    systemctl restart "$CORE_UNIT" || die "core-api did not restart"
    rm -rf "$SOCKET_DIR"
    unregister_companion "$STAGE_ID"
    rm -f "$SMART_NODE_STATE_DIR/$STAGE_ID.state"
    log "companion guest uninstalled; links and chats stay in the database"
}

case "${1:-}" in
    ""|--contracts-only) run_intent ;;
    --verify)            run_verify ;;
    --status)            stage_status "$STAGE_ID" ;;
    --uninstall)         run_uninstall ;;
    *)                   die "unknown arg: $1 (use --help)" ;;
esac
