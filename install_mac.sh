#!/bin/bash
# Sets up the job finder on your Mac and schedules it for 10:00 and 16:00 every day.
# Run from this folder:  bash install_mac.sh
set -euo pipefail
cd "$(dirname "$0")"
DIR="$(pwd)"
LABEL="com.hiddenjobs.finder"
PLIST="$HOME/Library/LaunchAgents/$LABEL.plist"

if ! command -v python3 >/dev/null; then
  echo "python3 not found. Install it first:  xcode-select --install   (or from python.org)"; exit 1
fi

echo "==> Creating virtual environment"
python3 -m venv venv
./venv/bin/pip install --upgrade pip -q
./venv/bin/pip install -r requirements.txt -q
echo "==> Installing the headless browser for JavaScript careers pages"
./venv/bin/python -m playwright install chromium || echo "(Browser install failed; JavaScript-only pages will be skipped.)"

if [ ! -f .env ]; then
  cp .env.example .env
  echo "==> Created .env. Open it and fill in your keys before the first run."
fi
mkdir -p logs data

echo "==> Scheduling runs at 10:00 and 16:00"
mkdir -p "$HOME/Library/LaunchAgents"
cat > "$PLIST" <<EOF
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<dict>
  <key>Label</key><string>$LABEL</string>
  <key>ProgramArguments</key>
  <array>
    <string>$DIR/venv/bin/python</string>
    <string>-m</string>
    <string>hiddenjobs</string>
    <string>run</string>
  </array>
  <key>WorkingDirectory</key><string>$DIR</string>
  <key>StartCalendarInterval</key>
  <array>
    <dict><key>Hour</key><integer>10</integer><key>Minute</key><integer>0</integer></dict>
    <dict><key>Hour</key><integer>16</integer><key>Minute</key><integer>0</integer></dict>
  </array>
  <key>StandardOutPath</key><string>$DIR/logs/launchd.out.log</string>
  <key>StandardErrorPath</key><string>$DIR/logs/launchd.err.log</string>
  <key>ProcessType</key><string>Background</string>
</dict>
</plist>
EOF
launchctl bootout "gui/$(id -u)/$LABEL" 2>/dev/null || true
launchctl bootstrap "gui/$(id -u)" "$PLIST"
echo
echo "Done. The finder runs every day at 10:00 and 16:00 (if the Mac was asleep, it runs when it wakes)."
echo "Run it now by hand:   ./venv/bin/python -m hiddenjobs run"
echo "See what it knows:    ./venv/bin/python -m hiddenjobs status"
echo "Stop the schedule:    launchctl bootout gui/\$(id -u)/$LABEL"
