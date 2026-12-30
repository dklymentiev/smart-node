#!/bin/bash
# The installer keeps a panel image it already has under the same version, so a change of the panel without a new VERSION never reaches a node (2026-12-25).
set -euo pipefail
cd "$(dirname "$0")/../bootstrap/smart-node-ui"
v=$(git log -1 --format=%H -- VERSION)
if git diff --quiet HEAD -- VERSION && ! git diff --quiet "$v" -- src Dockerfile nginx.conf nginx.local.conf; then
  echo "FAIL the panel changed after VERSION $(cat VERSION):"; git diff --stat "$v" -- src Dockerfile nginx.conf nginx.local.conf; exit 1
fi
echo "ok the panel's version is newer than its pages"
