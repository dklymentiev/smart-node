#!/bin/bash
# Readiness checks of the web stages ask a name at the address it leads to on
# this machine, so an owner's "VPN only" rule does not read as "not ready".
set -uo pipefail
ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
fail=0
is() { if [[ "$2" == "$3" ]]; then echo "ok: $1"; else echo "FAIL: $1: expected '$3', got '$2'"; fail=1; fi; }

eval "$(sed -n '/^web_poll_addr() {$/,/^}$/p' "$ROOT/bootstrap/lib.sh")"
ip() { printf '1: lo    inet 127.0.0.1/8 scope host lo\n2: eth0    inet 203.0.113.7/24 scope global eth0\n3: wg0    inet 10.88.0.1/24 scope global wg0\n'; }
getent() {
    case "$2" in
        vpn.example)    printf '10.88.0.1       STREAM vpn.example\n10.88.0.1       DGRAM\n' ;;
        proxy.example)  printf '198.51.100.9    STREAM proxy.example\n' ;;
        prefix.example) printf '10.88.0.10      STREAM prefix.example\n' ;;
        two.example)    printf '198.51.100.9    STREAM two.example\n203.0.113.7     STREAM\n' ;;
        *) return 2 ;;
    esac
}
is "a name on the tunnel is asked there"             "$(web_poll_addr vpn.example)"    10.88.0.1
is "a name on another machine is asked on loopback"  "$(web_poll_addr proxy.example)"  127.0.0.1
is "an address is compared whole"                    "$(web_poll_addr prefix.example)" 127.0.0.1
is "the machine's own address is found among others" "$(web_poll_addr two.example)"    203.0.113.7
is "a name that does not resolve"                    "$(web_poll_addr none.example)"   127.0.0.1
is "no name"                                         "$(web_poll_addr '')"             127.0.0.1

left=$(grep -nE -- '-H .*://127\.0\.0\.1' "$ROOT/bootstrap/B05-identity.sh" "$ROOT/bootstrap/B06-web-interface.sh")
is "no web check with a host name is tied to loopback" "$left" ""
exit $fail
