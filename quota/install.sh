#!/bin/bash
# Quota relay installer - https://gerros.app/quota
#
#   curl -fsSL https://gerros.app/quota/install.sh | bash -s YOURCODE     install or change the code
#   curl -fsSL https://gerros.app/quota/install.sh | bash -s uninstall    remove everything
#
# Installs a small script in ~/.quota that runs every 6 minutes (launchd on macOS, cron on Linux),
# reads your Claude Code / Codex usage limits and sends one line of numbers to your watch through
# https://ntfy.sh/quota-YOURCODE. No account, no tokens leave your computer. Read it before you run it:
# https://gerros.app/quota/install.sh and https://gerros.app/quota/quota-relay.py
set -euo pipefail

BASE="https://gerros.app/quota"
DIR="$HOME/.quota"
LABEL="app.gerros.quota"
PLIST="$HOME/Library/LaunchAgents/$LABEL.plist"
ARG="${1:-}"

say() { printf '%s\n' "$*"; }

remove_schedule() {
  if [ "$(uname)" = "Darwin" ]; then
    launchctl bootout "gui/$(id -u)/$LABEL" 2>/dev/null || true
    rm -f "$PLIST"
  elif command -v crontab >/dev/null 2>&1; then
    (crontab -l 2>/dev/null | grep -v 'quota-relay.py' || true) | crontab -
  fi
}

if [ "$ARG" = "uninstall" ]; then
  remove_schedule
  rm -rf "${DIR:?}"
  say "Quota relay removed."
  exit 0
fi

CODE=$(printf '%s' "$ARG" | tr '[:lower:]' '[:upper:]' | tr -cd 'A-Z0-9')
if [ ${#CODE} -lt 6 ] || [ ${#CODE} -gt 16 ]; then
  say "Usage: curl -fsSL $BASE/install.sh | bash -s YOURCODE"
  say "The code is on your watch (Quota watch face, under PAIR CODE)."
  exit 1
fi

PY=""
for p in /usr/bin/python3 "$(command -v python3 || true)"; do
  if [ -n "$p" ] && [ -x "$p" ] && "$p" -c 'import json, select' >/dev/null 2>&1; then PY="$p"; break; fi
done
if [ -z "$PY" ]; then
  say "Python 3 is needed. On a Mac: run  xcode-select --install  and then this command again."
  exit 1
fi

CLAUDE=$(command -v claude || true)
CODEX=$(command -v codex || true)
if [ -z "$CLAUDE" ] && [ -z "$CODEX" ] && [ ! -f "$HOME/.claude/.credentials.json" ]; then
  say "Neither Claude Code (claude) nor the Codex CLI (codex) was found in your PATH."
  say "Install and log in to at least one of them, then run this command again."
  exit 1
fi

mkdir -p "$DIR"
curl -fsSL "$BASE/quota-relay.py" -o "$DIR/quota-relay.py"
chmod 700 "$DIR"
"$PY" - "$DIR/config.json" "$CODE" "$PATH" "$CLAUDE" "$CODEX" <<'EOF'
import json, sys
path, code, p, claude, codex = sys.argv[1:6]
json.dump({"code": code, "path": p, "claude": claude, "codex": codex}, open(path, "w"), indent=1)
EOF

remove_schedule
if [ "$(uname)" = "Darwin" ]; then
  mkdir -p "$HOME/Library/LaunchAgents"
  cat > "$PLIST" <<EOF
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<dict>
  <key>Label</key><string>$LABEL</string>
  <key>ProgramArguments</key>
  <array><string>$PY</string><string>$DIR/quota-relay.py</string></array>
  <key>StartInterval</key><integer>360</integer>
  <key>RunAtLoad</key><false/>
  <key>StandardOutPath</key><string>/dev/null</string>
  <key>StandardErrorPath</key><string>$DIR/error.log</string>
</dict>
</plist>
EOF
  launchctl bootstrap "gui/$(id -u)" "$PLIST"
  WHERE="launchd ($LABEL)"
else
  (crontab -l 2>/dev/null | grep -v 'quota-relay.py' || true; echo "*/6 * * * * $PY $DIR/quota-relay.py >/dev/null 2>&1") | crontab -
  WHERE="cron"
fi

say ""
say "Installed in $DIR, runs every 6 minutes via $WHERE."
if [ "$(uname)" = "Darwin" ]; then
  say "macOS may ask whether 'security' may read 'Claude Code-credentials'. Choose Always Allow,"
  say "so the relay can read your Claude usage while you are not looking."
fi
say "First run now..."
if "$PY" "$DIR/quota-relay.py" --show; then
  say ""
  say "Done. Your watch shows it within about 5 minutes (code $CODE)."
else
  say ""
  say "The first run did not work yet. The notes above say why; it retries every 6 minutes."
  say "Log: $DIR/relay.log"
fi
