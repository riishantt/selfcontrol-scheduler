#!/bin/bash
# Stops and removes the LaunchDaemon. Does NOT stop a block that's already running (SelfControl won't allow that).
set -euo pipefail
LABEL="com.rishant.selfcontrol-scheduler"
DEST="/Library/LaunchDaemons/$LABEL.plist"
[ "$(id -u)" -eq 0 ] || { echo "run as root: sudo $0"; exit 1; }
launchctl bootout system "$DEST" 2>/dev/null || true
rm -f "$DEST"
echo "removed $LABEL"
