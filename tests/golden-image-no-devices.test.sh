#!/bin/bash
# The golden image must hold no device nodes: LXD refuses to unpack an image
# with one, and the image is then published but can never be started.
# Runs the very program the builder sends into the container, on a made-up root.
set -uo pipefail
ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
SCRIPT="$ROOT/provision/build-stand-golden.sh"
T=$(mktemp -d); trap 'rm -rf "$T"' EXIT
fail=0
ok()  { echo "ok: $1"; }
bad() { echo "FAIL: $1"; fail=1; }

sed -n "/<<'DROP'\$/,/^DROP\$/p" "$SCRIPT" | sed '1d;$d' > "$T/drop.sh"
[[ -s "$T/drop.sh" ]] && ok "the builder carries the program" || bad "no program found in the builder"

SNAP="$T/root/var/lib/containerd/io.containerd.snapshotter.v1.overlayfs/snapshots"
mkdir -p "$SNAP/12/work/work" "$SNAP/12/fs/etc"
echo keep > "$SNAP/12/fs/etc/file"
# 0:0 is the overlayfs whiteout; the kernel lets an ordinary user create it.
mknod "$SNAP/12/work/work/#210" c 0 0 || { echo "FAIL: cannot create a 0:0 device here"; exit 1; }
if bash "$T/drop.sh" "$T/root" && [[ ! -e "$SNAP/12/work/work/#210" ]]; then
    ok "a scratch device is removed"
else bad "a scratch device is left"; fi
[[ "$(cat "$SNAP/12/fs/etc/file")" == keep ]] && ok "layer files stay" || bad "a layer file is gone"

# A whiteout inside a layer is data (it hides a file): not removed, and the build stops.
mknod "$SNAP/12/fs/etc/hidden" c 0 0
if bash "$T/drop.sh" "$T/root" 2>/dev/null; then bad "a device in a layer passed"; else ok "a device in a layer stops the build"; fi
[[ -c "$SNAP/12/fs/etc/hidden" ]] && ok "it is not deleted silently" || bad "layer data was deleted"

mkdir "$T/empty"
bash "$T/drop.sh" "$T/empty" && ok "a root without Docker passes" || bad "a root without Docker fails"

at() { grep -nF -- "$1" "$SCRIPT" | head -1 | cut -d: -f1; }
d=$(at 'drop-scratch-devices /'); p=$(at 'if ! lxc publish'); c=$(at 'lxc init "$ALIAS"')
[[ -n "$d" && -n "$p" && -n "$c" && "$d" -lt "$p" && "$p" -lt "$c" ]] \
    && ok "clean, publish, then open the image" || bad "wrong order of steps"
exit $fail
