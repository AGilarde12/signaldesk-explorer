#!/usr/bin/env bash
# The live scorer on the server: pipeline/live.py serve on 127.0.0.1:8787 as a launchd job, reached only through the
# signal-desk nginx container at /api/ (same basic auth as the page). No tunnel or DNS change.
# SessionCreate: the job gets its own security session, so the Claude CLI reads the login file that `claude /login` over
# SSH writes (~/.claude/.credentials.json) instead of an older keychain entry the GUI session may still hold.
#   deploy/live.sh            # push code + config, (re)start the job, reload nginx with the /api/ route
set -euo pipefail
HOST="${HOST:?set HOST (ssh alias)}"; REMOTE="fireworks-desk"; LABEL="${LABEL:-ai.signaldesk.live}"
RHOME="${RHOME:?set RHOME (remote home dir)}"
cd "$(dirname "$0")/.."
RP='export PATH=/usr/local/bin:/opt/homebrew/bin:$PATH;'

echo "== code + config"
ssh "$HOST" "mkdir -p $REMOTE/live/data/raw $REMOTE/live/data/live && ln -sfn ../site $REMOTE/live/site"
rsync -az --delete --exclude __pycache__ pipeline/ "$HOST:$REMOTE/live/pipeline/"
rsync -az --delete config/ "$HOST:$REMOTE/live/config/"
rsync -az data/raw/openrouter.json "$HOST:$REMOTE/live/data/raw/"
rsync -az --ignore-existing data/live/ "$HOST:$REMOTE/live/data/live/"  # seed runs for replay; never overwrite the server's own

echo "== launchd job"
ssh "$HOST" "cat > ~/Library/LaunchAgents/$LABEL.plist" <<PLIST
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0"><dict>
  <key>Label</key><string>$LABEL</string>
  <key>ProgramArguments</key><array><string>/usr/bin/python3</string><string>pipeline/live.py</string><string>serve</string></array>
  <key>WorkingDirectory</key><string>$RHOME/$REMOTE/live</string>
  <key>EnvironmentVariables</key><dict>
    <key>PATH</key><string>$RHOME/.local/bin:/usr/local/bin:/opt/homebrew/bin:/usr/bin:/bin</string>
    <key>CLAUDE_BIN</key><string>$RHOME/.local/bin/claude</string>
    <key>PYTHONUNBUFFERED</key><string>1</string>
  </dict>
  <key>RunAtLoad</key><true/><key>KeepAlive</key><true/>
  <key>SessionCreate</key><true/>
  <key>StandardOutPath</key><string>$RHOME/Library/Logs/signaldesk-live.log</string>
  <key>StandardErrorPath</key><string>$RHOME/Library/Logs/signaldesk-live.log</string>
</dict></plist>
PLIST
ssh "$HOST" "launchctl unload ~/Library/LaunchAgents/$LABEL.plist 2>/dev/null; launchctl load ~/Library/LaunchAgents/$LABEL.plist"

echo "== nginx /api/ route"
rsync -az deploy/nginx.conf "$HOST:$REMOTE/"
ssh "$HOST" "$RP cd $REMOTE && docker compose restart signal-desk >/dev/null"

echo "== verify"
for i in 1 2 3 4 5; do ssh "$HOST" "curl -s -m 5 127.0.0.1:8787/api/runs" | head -c 120 && break; sleep 2; done; echo
