#!/usr/bin/env bash
# Installs or upgrades a Battlefield Heroes (Phoenix Heroes) dedicated server in Docker.
#
#   curl -fsSL https://github.com/no402/bfh-server-phoenixheroes/releases/latest/download/install.sh | sudo bash
#
# The same command upgrades an existing install (add --dir if it is not /opt/bfh-server).
#
# Options (after "bash -s --"):
#   --dir DIR          install directory              (default /opt/bfh-server)
#   --port N           game port, UDP                 (default 18567)
#   --name NAME        container name                 (default bfh-server)
#   --game-from PATH   copy existing game files from PATH (optional; otherwise the
#                      server downloads the full game, ~2.4 GB, on first start)
#   --ref REF          git tag or branch to install   (default: the latest release)
#   --no-start         prepare everything, do not start
#   --now              on upgrade: restart right away instead of at the next round end
#
# The server key is read from $SERVER_KEY or asked for interactively (not echoed).
# Re-running upgrades the scripts; .env, compose.override.yml and game/ are kept, port and
# container name are taken from the existing .env.
set -euo pipefail
# Reproducible image IDs: without build attestations the same release builds the same image,
# so re-running the installer does not restart the server for nothing.
export BUILDX_NO_DEFAULT_ATTESTATIONS=1

REPO="no402/bfh-server-phoenixheroes"
DIR=/opt/bfh-server
PORT=18567
NAME=bfh-server
GAME_FROM=""
REF=""          # set to the release tag by the release-asset workflow; empty = latest release
NOW=0
START=1
PORT_SET=0
NAME_SET=0
SRC="${BFH_SRC:-}"          # local source directory instead of GitHub (for testing)

while [ $# -gt 0 ]; do
  case "$1" in
    --dir) DIR=$2; shift 2 ;;
    --port) PORT=$2; PORT_SET=1; shift 2 ;;
    --voice) echo "note: --voice is no longer needed (voice chat uses the game port)" >&2; shift 2 ;;
    --name) NAME=$2; NAME_SET=1; shift 2 ;;
    --game-from) GAME_FROM=$2; shift 2 ;;
    --ref) REF=$2; shift 2 ;;
    --no-start) START=0; shift ;;
    --now) NOW=1; shift ;;
    -h|--help) sed -n '2,20p' "$0" 2>/dev/null || true; exit 0 ;;
    *) echo "unknown option: $1" >&2; exit 2 ;;
  esac
done

say() { printf '\033[1m==>\033[0m %s\n' "$*"; }
die() { printf 'ERROR: %s\n' "$*" >&2; exit 1; }

[ "$(id -u)" = 0 ] || die "run as root (sudo), the game folder must be owned by UID 10001"
command -v docker >/dev/null || die "Docker is not installed: https://docs.docker.com/engine/install/"
docker compose version >/dev/null 2>&1 || die "the Docker Compose plugin is missing"

# Upgrade: port and container name come from the existing .env unless given explicitly.
if [ -f "$DIR/.env" ]; then
  [ "$PORT_SET" = 1 ] || PORT=$(sed -n 's/^GAME_PORT=//p' "$DIR/.env" | tail -1 | tr -d '"' ); PORT=${PORT:-18567}
  [ "$NAME_SET" = 1 ] || NAME=$(sed -n 's/^CONTAINER_NAME=//p' "$DIR/.env" | tail -1 | tr -d '"'); NAME=${NAME:-bfh-server}
fi

# No tag given (installer taken straight from the repository): use the latest release.
if [ -z "$REF" ] && [ -z "$SRC" ]; then
  REF=$(curl -fsSI "https://github.com/$REPO/releases/latest" | tr -d '\r' \
        | awk 'tolower($1)=="location:" {print $2}' | sed 's#.*/##' || true)
  [[ $REF =~ ^v[0-9]+\.[0-9]+\.[0-9]+$ ]] || die "could not determine the latest release (use --ref)"
fi

# --- fetch the package --------------------------------------------------------------
FILES="Dockerfile .dockerignore entrypoint.sh bfh-update.py patches/patch_ea_exe.py compose.yml .env.example README.md SKILL.md bfhctl"
UPGRADE=0; [ -f "$DIR/compose.yml" ] && [ -f "$DIR/.env" ] && UPGRADE=1
BUILT=0
say "Installing $REF into $DIR"
mkdir -p "$DIR"
tmp=$(mktemp -d)
trap 'rm -rf "$tmp"' EXIT
if [ -n "$SRC" ]; then
  cp -r "$SRC"/. "$tmp/"
else
  curl -fsSL "https://codeload.github.com/$REPO/tar.gz/$REF" | tar -xz -C "$tmp" --strip-components=1
fi
for f in $FILES; do [ -f "$tmp/$f" ] || die "download incomplete ($f missing) - nothing changed"; done

# Upgrade: build the new image from the download BEFORE touching the installation. If the
# build fails, nothing has changed. What gets replaced is kept: the files in .previous/,
# the image of the running server as <image>-previous. bfhctl switches back to both if the
# new version does not become healthy (.previous/pending).
if [ "$UPGRADE" = 1 ]; then              # not while bfhctl switches or checks the server
  exec 9> "$DIR/.bfhctl.lock"
  flock -w 10 9 || die "the server is being switched or checked right now - nothing changed, try again when that is done (tail -f $DIR/bfhctl.log)"
fi
if [ "$UPGRADE" = 1 ] && [ "$START" = 1 ]; then
  # An earlier upgrade still waits for its round end: .previous/ and the -previous image
  # already hold what is running, the files in $DIR were never tried. Keep both.
  waiting=0; [ ! -f "$DIR/.previous/pending" ] || waiting=1
  img=$(cd "$DIR" && docker compose config --images bfh 2>/dev/null | head -1)
  img=${img:-bfh-phoenix-server:latest}
  c=$(cd "$DIR" && docker compose ps -q bfh 2>/dev/null || true)
  if [ -n "$c" ]; then old_id=$(docker inspect -f '{{.Image}}' "$c")
  else old_id=$(docker image inspect -f '{{.Id}}' "$img" 2>/dev/null || true); fi
  # Tag the current image first: once the build moves the tag, the old image may no longer
  # be addressable (containerd image store).
  prev=""
  if [ -n "$old_id" ] && [ "$waiting" = 0 ]; then docker tag "$old_id" "$img-previous" && prev="$img-previous"; fi
  say "Building the new image ($img) ..."
  docker build --quiet -t "$img" "$tmp" >/dev/null \
    || die "image build failed - nothing changed, the server keeps running as before"
  BUILT=1
  if [ "$waiting" = 0 ]; then
    rm -rf "$DIR/.previous"; mkdir -p "$DIR/.previous"; chmod 700 "$DIR/.previous"
    for f in $FILES patch_ea_exe.py .version .env; do [ -f "$DIR/$f" ] && (cd "$DIR" && cp -p --parents "$f" .previous/); done
    if [ -n "$prev" ]; then echo "$prev" > "$DIR/.previous/image"
    else say "note: the current image could not be kept - an automatic rollback restores the files only"; fi
    touch "$DIR/.previous/pending"
  fi
fi

for f in $FILES; do
  install -D -m 0644 "$tmp/$f" "$DIR/$f"
done
# layout since v0.1.9: the exe patcher lives in patches/, the container's logs in logs/
# (bfhctl.log stays outside: root writes it, and the container can change what is in logs/)
rm -f "$DIR/patch_ea_exe.py"
mkdir -p "$DIR/logs"; chown 10001:10001 "$DIR/logs"
chmod 0755 "$DIR/entrypoint.sh" "$DIR/bfh-update.py" "$DIR/bfhctl"
echo "${REF:-local}" > "$DIR/.version"          # read by "bfhctl upgrade"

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
  tz=$(timedatectl show -p Timezone --value 2>/dev/null || cat /etc/timezone 2>/dev/null || echo UTC)
  ( umask 077
    K="$key" P="$PORT" N="$NAME" Z="${tz:-UTC}" awk '
      /^SERVER_KEY=/     { print "SERVER_KEY=" ENVIRON["K"]; next }
      /^GAME_PORT=/      { print "GAME_PORT=" ENVIRON["P"]; next }
      /^CONTAINER_NAME=/ { print "CONTAINER_NAME=" ENVIRON["N"]; next }
      /^TZ=/             { print "TZ=" ENVIRON["Z"]; next }
      { print }' "$DIR/.env.example" > "$DIR/.env" )
  unset key
  say "Wrote $DIR/.env (mode 600)"
else
  say "Keeping existing $DIR/.env"
  # settings added in newer releases: append with their default (TZ = host time zone)
  tz=$(timedatectl show -p Timezone --value 2>/dev/null || cat /etc/timezone 2>/dev/null || echo UTC)
  added=""
  # a .env edited by hand may lack the final newline: the first appended setting would
  # otherwise end up on the same line as the last one
  [ ! -s "$DIR/.env" ] || [ -z "$(tail -c1 "$DIR/.env")" ] || echo >> "$DIR/.env"
  while IFS= read -r line; do
    k=${line%%=*}
    case "$line" in [A-Z]*=*) ;; *) continue ;; esac
    grep -q "^#\{0,1\}$k=" "$DIR/.env" && continue
    [ "$k" = TZ ] && line="TZ=${tz:-UTC}"
    printf '%s\n' "$line" >> "$DIR/.env"; added="$added $k"
  done < "$DIR/.env.example"
  [ -z "$added" ] || say "Added new settings to .env:$added (see .env.example)"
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
[ -f "$DIR/game/BFHeroes.exe" ] || say "No game files yet - the server downloads them on first start (~2.4 GB)"

[ "$START" = 1 ] || { say "Prepared. Start with: cd $DIR && docker compose up -d --build"; exit 0; }

# --- start --------------------------------------------------------------------------
exec 9>&-                                # bfhctl takes the lock itself
# A running server is never restarted in the middle of a round: the new image is built
# now and bfhctl activates it at the next round end (or when the server is empty).
if [ "$BUILT" = 0 ]; then
  img=$(cd "$DIR" && docker compose config --images bfh | head -1)
  say "Building the image ($img) ..."
  docker build --quiet -t "${img:-bfh-phoenix-server:latest}" "$DIR" >/dev/null
fi
if [ -n "$(cd "$DIR" && docker compose ps -q --status running bfh 2>/dev/null)" ]; then
  if [ "$NOW" = 1 ]; then "$DIR/bfhctl" apply --now; else "$DIR/bfhctl" apply; fi
else
  rm -f "$DIR/.previous/pending"        # nothing running = nothing to fall back to automatically
  say "Starting the server ..."
  (cd "$DIR" && docker compose up -d)
fi
cat <<EOF

Done. Useful commands (in $DIR):
  sudo ./bfhctl status            container, revision, player traffic
  sudo ./bfhctl logs              server output
  sudo ./bfhctl restart           restart at the next round end (--now: right away)
  sudo ./bfhctl upgrade           newest release of this package, active at the next round end
  sudo nano .env, then sudo ./bfhctl apply   change settings, active at the next round end

EOF
# Only a new server needs the firewall hint; an upgrade keeps the port it already has.
[ "$UPGRADE" = 1 ] || echo "Open UDP $PORT in your firewall (voice chat uses it too)."
