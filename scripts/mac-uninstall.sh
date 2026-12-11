#!/usr/bin/env bash
# Stop the monitor and remove its LaunchAgent (state/logs are kept).
set -euo pipefail
LABEL="com.doomsday-monitor"
launchctl bootout "gui/$(id -u)/$LABEL" 2>/dev/null && echo "Stopped $LABEL" || echo "$LABEL was not running"
rm -f "$HOME/Library/LaunchAgents/$LABEL.plist"
echo "Removed LaunchAgent. Also disable the GitHub 'Watchdog' workflow so it stops alerting."
