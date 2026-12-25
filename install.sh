#!/usr/bin/env bash
# Installs or upgrades a Battlefield Heroes (Phoenix Heroes) dedicated server in Docker.
#
#   curl -fsSL https://raw.githubusercontent.com/no402/bfh-server-phoenixheroes/main/install.sh | sudo bash
#
# Options (after "bash -s --"):
#   --dir DIR          install directory              (default /opt/bfh-server)
#   --port N           game port, UDP                 (default 18567)
#   --voice N          voice port, UDP                (default 55125)
#   --name NAME        container name                 (default bfh-server)
#   --game-from PATH   copy the game files from PATH (a Phoenix launcher install)
#   --ref REF          git branch or tag to install   (default main)
#   --no-start         prepare everything, do not start
#
# The server key is read from $SERVER_KEY or asked for interactively (not echoed).
# Re-running upgrades the scripts; .env and game/ are kept.
set -euo pipefail

REPO="no402/bfh-server-phoenixheroes"
DIR=/opt/bfh-server
PORT=18567
VOICE=55125
NAME=bfh-server
GAME_FROM=""
REF=main
START=1
SRC="${BFH_SRC:-}"          # local source directory instead of GitHub (for testing)

while [ $# -gt 0 ]; do
  case "$1" in
    --dir) DIR=$2; shift 2 ;;
    --port) PORT=$2; shift 2 ;;
    --voice) VOICE=$2; shift 2 ;;
    --name) NAME=$2; shift 2 ;;
    --game-from) GAME_FROM=$2; shift 2 ;;
    --ref) REF=$2; shift 2 ;;
    --no-start) START=0; shift ;;
    -h|--help) sed -n '2,16p' "$0" 2>/dev/null || true; exit 0 ;;
    *) echo "unknown option: $1" >&2; exit 2 ;;
  esac
done

say() { printf '\033[1m==>\033[0m %s\n' "$*"; }
die() { printf 'ERROR: %s\n' "$*" >&2; exit 1; }

[ "$(id -u)" = 0 ] || die "run as root (sudo), the game folder must be owned by UID 10001"
command -v docker >/dev/null || die "Docker is not installed: https://docs.docker.com/engine/install/"
docker compose version >/dev/null 2>&1 || die "the Docker Compose plugin is missing"

# --- fetch the package --------------------------------------------------------------
say "Installing into $DIR"
mkdir -p "$DIR"
tmp=$(mktemp -d)
trap 'rm -rf "$tmp"' EXIT
if [ -n "$SRC" ]; then
  cp -r "$SRC"/. "$tmp/"
else
  curl -fsSL "https://codeload.github.com/$REPO/tar.gz/$REF" | tar -xz -C "$tmp" --strip-components=1
fi
for f in Dockerfile .dockerignore entrypoint.sh bfh-update.py compose.yml .env.example README.md; do
  install -m 0644 "$tmp/$f" "$DIR/$f"
done
chmod 0755 "$DIR/entrypoint.sh" "$DIR/bfh-update.py"

# --- .env ---------------------------------------------------------------------------
if [ ! -f "$DIR/.env" ]; then
  key="${SERVER_KEY:-}"
  if [ -z "$key" ] && [ -r /dev/tty ]; then
    printf 'Server key (from the Phoenix Heroes website, input hidden): ' > /dev/tty
    IFS= read -rs key < /dev/tty || true
    echo > /dev/tty
  fi
  [ -n "$key" ] || die "no server key given (set SERVER_KEY=... or run interactively)"
  # values go through the environment, not the command line (not visible in ps)
  ( umask 077
    K="$key" P="$PORT" V="$VOICE" N="$NAME" awk '
      /^SERVER_KEY=/     { print "SERVER_KEY=" ENVIRON["K"]; next }
      /^GAME_PORT=/      { print "GAME_PORT=" ENVIRON["P"]; next }
      /^VOICE_PORT=/     { print "VOICE_PORT=" ENVIRON["V"]; next }
      /^CONTAINER_NAME=/ { print "CONTAINER_NAME=" ENVIRON["N"]; next }
      { print }' "$DIR/.env.example" > "$DIR/.env" )
  unset key
  say "Wrote $DIR/.env (mode 600)"
else
  say "Keeping existing $DIR/.env"
fi
chmod 600 "$DIR/.env"

# --- game files ---------------------------------------------------------------------
mkdir -p "$DIR/game"
if [ -n "$GAME_FROM" ]; then
  [ -f "$GAME_FROM/BFHeroes.exe" ] || die "$GAME_FROM does not contain BFHeroes.exe"
  say "Copying game files from $GAME_FROM ..."
  cp -a "$GAME_FROM"/. "$DIR/game/"
fi
chown -R 10001:10001 "$DIR/game"

if [ ! -f "$DIR/game/BFHeroes.exe" ]; then
  cat <<EOF

The game files are missing in $DIR/game.
Install Phoenix Heroes with the launcher on a Windows PC, copy the whole game folder
to $DIR/game on this server, then run:

  cd $DIR && sudo chown -R 10001:10001 game && sudo docker compose up -d --build

EOF
  exit 0
fi

[ "$START" = 1 ] || { say "Prepared. Start with: cd $DIR && docker compose up -d --build"; exit 0; }

# --- start --------------------------------------------------------------------------
say "Building the image and starting the server ..."
(cd "$DIR" && docker compose up -d --build)
cat <<EOF

Done. Useful commands (in $DIR):
  docker compose logs -f                          server output
  docker compose exec bfh bfh-update status       revision, players, camera fix
  docker compose restart                          restart now
  nano .env && docker compose up -d               change settings

Open UDP $PORT and $VOICE in your firewall.
EOF
