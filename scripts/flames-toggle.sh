#!/usr/bin/env bash
# Toggle launcher for Flames: click once to start (daemon + overlay), click
# again to stop. Meant to be run from a .desktop launcher, so it assumes no
# terminal is attached — logs to files instead of stdout.
set -u

PROJECT_DIR="/home/13843K/Desktop/mygitprojects/new"
STATE_DIR="$HOME/.local/share/flames"
ENV_FILE="$HOME/.config/flames/env"
DAEMON_PID_FILE="$STATE_DIR/daemon.pid"
OVERLAY_PID_FILE="$STATE_DIR/overlay.pid"

mkdir -p "$STATE_DIR"

is_running() {
  [ -f "$1" ] && kill -0 "$(cat "$1")" 2>/dev/null
}

if is_running "$DAEMON_PID_FILE" || is_running "$OVERLAY_PID_FILE"; then
  is_running "$DAEMON_PID_FILE" && kill "$(cat "$DAEMON_PID_FILE")" 2>/dev/null
  is_running "$OVERLAY_PID_FILE" && kill "$(cat "$OVERLAY_PID_FILE")" 2>/dev/null
  rm -f "$DAEMON_PID_FILE" "$OVERLAY_PID_FILE"
  notify-send "Flames" "Stopped." 2>/dev/null
  exit 0
fi

# ponytail: a plain `export KEY=...` file, sourced only if present. Keeps the
# credential out of the .desktop file entirely, same as config.toml never
# holding it directly.
[ -f "$ENV_FILE" ] && source "$ENV_FILE"

source "$PROJECT_DIR/.venv/bin/activate"

cd "$PROJECT_DIR"
nohup python3 daemon/main.py >> "$STATE_DIR/daemon.log" 2>&1 &
echo $! > "$DAEMON_PID_FILE"

cd "$PROJECT_DIR/overlay"
nohup ./node_modules/.bin/electron . --no-sandbox >> "$STATE_DIR/overlay.log" 2>&1 &
echo $! > "$OVERLAY_PID_FILE"

notify-send "Flames" "Started." 2>/dev/null
