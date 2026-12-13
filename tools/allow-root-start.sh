#!/bin/bash
# SelfControl 4.x defines the authorization right "org.eyebeam.SelfControl.startBlock"
# with allow-root=false, so even root gets a password dialog when starting a block —
# which means a LaunchDaemon can't start blocks at all. This flips ONLY allow-root to
# true (everything else in the rule stays the same: the GUI still asks normal users for
# a password). SelfControl never re-writes an existing right, so this persists.
# Run with: sudo tools/allow-root-start.sh      (use --revert to undo)
set -euo pipefail
RIGHT="org.eyebeam.SelfControl.startBlock"
[ "$(id -u)" -eq 0 ] || { echo "run as root: sudo $0"; exit 1; }
TMP="$(mktemp)"; trap 'rm -f "$TMP"' EXIT
security authorizationdb read "$RIGHT" > "$TMP" 2>/dev/null || { echo "right $RIGHT not found — open SelfControl once so it registers, then retry"; exit 1; }
if [ "${1:-}" = "--revert" ]; then VAL=false; else VAL=true; fi
plutil -replace allow-root -bool "$VAL" "$TMP"
security authorizationdb write "$RIGHT" < "$TMP"
echo "$RIGHT allow-root is now: $(security authorizationdb read "$RIGHT" 2>/dev/null | plutil -extract allow-root raw -)"
