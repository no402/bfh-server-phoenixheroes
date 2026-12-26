#!/bin/bash
# Starts the Battlefield Heroes (Phoenix Heroes) dedicated server inside the container.
#
#  1. install / update the game from the Phoenix manifest (AUTO_UPDATE=1)
#  2. write the game port from .env into ServerSettings.con
#  3. start BFHeroes.exe under Wine, plus the update watcher in the background
#  4. watcher found an update (or the daily restart is due) -> it waits for round end
#     or an empty server, stops the game, and we loop back to 1 without leaving the
#     container.
#
# Any other exit of the game ends the container with the game's exit code, so Docker
# restarts it (restart: unless-stopped) and "docker events" shows it as a crash.
set -euo pipefail

# "docker compose run --rm bfh bfh-update ..." runs a single command instead of the server
if [ $# -gt 0 ]; then exec "$@"; fi

GAME_DIR=/game
STATE_DIR="$GAME_DIR/.bfh-update"
# Logs live in /logs (= logs/ in the install directory), one file per source:
#   server.log  this script and the updater - the same as "docker compose logs"
#   game.log    everything Wine and the game print
# (bfhctl on the host writes bfhctl.log in the install directory.) The game's own logs stay
# in game/.
LOG_DIR=/logs
[ -d "$LOG_DIR" ] && [ -w "$LOG_DIR" ] || LOG_DIR="$GAME_DIR/Logs"
LOG_MAX_MB=${LOG_MAX_MB:-${WINE_LOG_MAX_MB:-50}}
LOG_KEEP=${LOG_KEEP:-${WINE_LOG_KEEP:-3}}
GAME_LOG="$LOG_DIR/game.log"
GAME_PORT=${GAME_PORT:-18567}
AUTO_UPDATE=${AUTO_UPDATE:-1}

# Time zone: Wine and the game read /etc/localtime (-> /tmp/localtime), the scripts read TZ
TZ=${TZ:-UTC}
if [ -e "/usr/share/zoneinfo/$TZ" ]; then
  ln -sfn "/usr/share/zoneinfo/$TZ" /tmp/localtime
else
  echo "WARN: unknown time zone TZ=$TZ, using UTC" >&2
  TZ=UTC; ln -sfn /usr/share/zoneinfo/UTC /tmp/localtime
fi
export TZ

mkdir -p "$STATE_DIR" "$LOG_DIR" "$XDG_RUNTIME_DIR"
chmod 700 "$XDG_RUNTIME_DIR"

# logpipe <file> [stamp] [dropseh] [echo]: copy stdin to <file>, rotated at LOG_MAX_MB with
# LOG_KEEP old files (<file>.1 ...), so logs/ never grows past MAX_MB x (KEEP + 1) per file.
#   stamp    prefix every line with [YYYY-MM-DD HH:MM:SS]
#   dropseh  drop Wine's NtGetContextThread dumps (WINEDEBUG +seh: thousands per hour)
#   echo     also write to stdout
logpipe() {
  LP_FILE="$1" LP_OPTS="${*:2}" LP_MAX="$LOG_MAX_MB" LP_KEEP="$LOG_KEEP" python3 -u -c '
import os, sys, time
path, opts = os.environ["LP_FILE"], os.environ["LP_OPTS"].split()
limit, keep = int(os.environ["LP_MAX"]) * 1024 * 1024, max(1, int(os.environ["LP_KEEP"]))
def rotate():
    for i in range(keep - 1, 0, -1):
        if os.path.exists(f"{path}.{i}"):
            os.replace(f"{path}.{i}", f"{path}.{i + 1}")
    os.replace(path, f"{path}.1")
log = open(path, "ab")
for line in sys.stdin.buffer:
    if "dropseh" in opts and b"trace:seh:NtGetContextThread" in line:
        continue
    if "stamp" in opts:
        line = time.strftime("[%Y-%m-%d %H:%M:%S] ").encode() + line
    if log.tell() + len(line) > limit:
        log.close(); rotate(); log = open(path, "ab")
    log.write(line); log.flush()
    if "echo" in opts:
        sys.stdout.buffer.write(line); sys.stdout.flush()
'
}

# Everything this script and the updater print: Docker log + logs/server.log
exec > >(logpipe "$LOG_DIR/server.log" echo) 2>&1

# Markers (start, exit code) also go into game.log, so a crash can be read in one file.
log() { local l="[$(date '+%F %T')] $*"; echo "$l"; echo "$l" >> "$GAME_LOG"; }

# Game output: logs/game.log only (timestamped); with GAME_OUTPUT_TO_DOCKER_LOGS=1 also stdout.
game_output() {
  if [ "${GAME_OUTPUT_TO_DOCKER_LOGS:-0}" = 1 ]; then logpipe "$GAME_LOG" stamp dropseh echo
  else logpipe "$GAME_LOG" stamp dropseh; fi
}

stopping=0
child=""
watcher=""
on_stop() {
  stopping=1
  log "Stop signal received, stopping server ..."
  [ -n "$watcher" ] && kill -TERM "$watcher" 2>/dev/null || true
  [ -n "$child" ] && kill -TERM "$child" 2>/dev/null || true
}
trap on_stop TERM INT

# --- server key ---------------------------------------------------------------
if [ -z "${SERVER_KEY:-}" ]; then
  log "ERROR: SERVER_KEY is not set. Put your server key into .env (SERVER_KEY=...)."
  exit 1
fi
# The key is only passed on the command line (+soldierName = first 8 characters,
# +sessionId = full key). No file: server_key.txt is only read by Phoenix's .bat.

# --- ports into the game config (keeps the CRLF line endings) ----------------------
set_ports() {
  local ss="$GAME_DIR/mods/bfheroes/Settings/ServerSettings.con"
  if [ -f "$ss" ]; then
    sed -i -E "s/^(sv\.serverPort )[0-9]+/\1${GAME_PORT}/" "$ss"
  fi
}

# --- Wine prefix (named volume, created once) --------------------------------------
if [ ! -d "$WINEPREFIX/drive_c" ]; then
  log "Creating Wine prefix (32-bit) ..."
  wineboot --init >/dev/null 2>&1 || true
  wineserver -w
fi

cd "$GAME_DIR"
while [ "$stopping" = "0" ]; do
  rm -f "$STATE_DIR/restart-requested"

  if [ "$AUTO_UPDATE" = "1" ]; then
    bfh-update apply || log "WARN: update failed, starting with the current files"
  fi
  bfh-update cameras || log "WARN: CAMERA_FIX step failed"
  [ -f "$GAME_DIR/BFHeroes.exe" ] || { log "ERROR: BFHeroes.exe missing in $GAME_DIR (install needs AUTO_UPDATE=1 and internet access)"; exit 1; }
  set_ports
  [ "$stopping" = "0" ] || break

  log "Starting server on UDP ${GAME_PORT} | $(wine --version 2>/dev/null) | WINEDEBUG=${WINEDEBUG:-}"
  start=$SECONDS
  # Without TZ: the game's C runtime (msvcrt) reads TZ itself and does not understand tz
  # database names like Europe/Berlin (it falls back to UTC). Without it, Wine takes the
  # zone from /etc/localtime, which follows TZ (see above).
  env -u TZ wine BFHeroes.exe \
      +soldierName "${SERVER_KEY:0:8}" \
      +dedicated 1 \
      +multi 1 \
      +lang "${LANG_CODE:-en}" \
      +checkEntitlement 1 \
      +magma 1 \
      +magmaProtocol https \
      +magmaHost "${MAGMA_HOST:-phoenixheroes.net}" \
      +sessionId "$SERVER_KEY" > >(game_output) 2>&1 &
  child=$!

  if [ "$AUTO_UPDATE" = "1" ] || [ -n "${DAILY_RESTART:-}" ]; then
    bfh-update watch --pid "$child" &
    watcher=$!
  fi

  set +e
  wait "$child"; rc=$?
  # wait returns early when a signal arrives - wait for the real end
  while kill -0 "$child" 2>/dev/null; do wait "$child"; rc=$?; done
  set -e
  [ -n "$watcher" ] && { kill -TERM "$watcher" 2>/dev/null; wait "$watcher" 2>/dev/null; } || true
  watcher=""
  wineserver -k 2>/dev/null || true

  if [ "$stopping" = "0" ] && [ -f "$STATE_DIR/restart-requested" ]; then
    log "Server stopped for update or daily restart (uptime $(( (SECONDS - start) / 60 )) min), restarting ..."
    continue
  fi
  # This line format is stable; external tools may parse it.
  log "Server exited, exit code $rc (uptime $(( (SECONDS - start) / 60 )) min)"
  exit "$rc"
done
log "Stopped before the server started"
exit 0
