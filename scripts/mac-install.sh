#!/usr/bin/env bash
# Install the monitor as a macOS LaunchAgent: starts at login, restarts on crash,
# keeps the Mac from idle-sleeping while it runs, and pushes heartbeats for the watchdog.
#   ./scripts/mac-install.sh          # install + start
#   ./scripts/mac-uninstall.sh        # stop + remove
set -euo pipefail
cd "$(dirname "$0")/.."
REPO="$(pwd)"
LABEL="com.doomsday-monitor"
PLIST="$HOME/Library/LaunchAgents/$LABEL.plist"
PY="$REPO/.venv/bin/python"

[ -x "$PY" ] || { echo "Missing .venv - run: python3 -m venv .venv && .venv/bin/pip install -r requirements.txt"; exit 1; }
grep -q '^TELEGRAM_CHAT_ID=' .env 2>/dev/null || { echo "Missing .env values - run: .venv/bin/python -m monitor.setup_telegram"; exit 1; }
git remote get-url origin >/dev/null || { echo "No git remote 'origin' (needed for watchdog heartbeats)"; exit 1; }

# Worktree for the `state` branch (heartbeats/state are force-pushed there as a single commit).
if [ ! -e .state/.git ]; then
  rm -rf .state
  if git ls-remote --exit-code --heads origin state >/dev/null 2>&1; then
    git fetch -q --depth=1 origin state
    git worktree add -q --detach .state FETCH_HEAD
  else
    git worktree add -q --detach .state
    git -C .state checkout -q --orphan state
    git -C .state rm -rfq . >/dev/null 2>&1 || true
  fi
fi
git -C .state config user.name "doomsday-monitor (mac)"
git -C .state config user.email "$(git config user.email || echo monitor@localhost)"

mkdir -p logs "$HOME/Library/LaunchAgents"
cat > "$PLIST" <<EOF
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<dict>
  <key>Label</key><string>$LABEL</string>
  <key>WorkingDirectory</key><string>$REPO</string>
  <key>ProgramArguments</key>
  <array>
    <string>$REPO/scripts/doomsday-ticket-monitor</string>
  </array>
  <key>EnvironmentVariables</key>
  <dict><key>PATH</key><string>$HOME/.local/bin:/usr/local/bin:/opt/homebrew/bin:/usr/bin:/bin</string></dict>
  <key>RunAtLoad</key><true/>
  <key>KeepAlive</key><dict><key>SuccessfulExit</key><false/></dict>
  <key>ThrottleInterval</key><integer>30</integer>
  <key>StandardOutPath</key><string>$REPO/logs/monitor.log</string>
  <key>StandardErrorPath</key><string>$REPO/logs/monitor.log</string>
</dict>
</plist>
EOF

launchctl bootout "gui/$(id -u)/$LABEL" 2>/dev/null || true
chmod +x scripts/doomsday-ticket-monitor
launchctl bootstrap "gui/$(id -u)" "$PLIST"
launchctl enable "gui/$(id -u)/$LABEL" 2>/dev/null || true
echo "Installed and started $LABEL"
echo "  macOS may show 'Background Items Added: doomsday-ticket-monitor'. That's this monitor."
echo "  If you switched it off in System Settings > General > Login Items & Extensions,"
echo "  turn 'doomsday-ticket-monitor' back on there."
echo "  logs:   tail -f $REPO/logs/monitor.log"
echo "  status: launchctl print gui/$(id -u)/$LABEL | grep -E 'state|pid'"
