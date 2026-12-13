#!/bin/bash
# Installs the scheduler as a root LaunchDaemon (runs every 10 min). Run with: sudo ./install.sh
set -euo pipefail
DIR="$(cd "$(dirname "$0")" && pwd)"
LABEL="com.rishant.selfcontrol-scheduler"
DEST="/Library/LaunchDaemons/$LABEL.plist"
[ "$(id -u)" -eq 0 ] || { echo "run as root: sudo $0"; exit 1; }
"$DIR/tools/allow-root-start.sh"
"$DIR/sc_scheduler.py" check --schedule "$DIR/schedule.json"
launchctl bootout system "$DEST" 2>/dev/null || true
cp "$DIR/$LABEL.plist" "$DEST"
chown root:wheel "$DEST"; chmod 644 "$DEST"
mkdir -p "$DIR/logs" "$DIR/state"
launchctl bootstrap system "$DEST"
echo "installed + started: $LABEL (every 10 min)"
launchctl print "system/$LABEL" | grep -E "state|last exit" || true
