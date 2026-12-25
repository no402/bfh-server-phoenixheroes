# Battlefield Heroes (Phoenix Heroes) dedicated server for Linux

Runs the Phoenix Heroes dedicated server in Docker with Wine, with automatic game updates.
One install command, one settings file.

- Debian 13 + Wine 10 (32-bit prefix), no X server, no winetricks
- Installs the complete game from the public Phoenix manifest (no Windows PC needed)
- Updates are sha256-checked and installed at round end or when the server is empty
- Your server settings (maplist, ServerSettings, modmanager) are never overwritten
- Locked-down container: no root, no capabilities, read-only filesystem, resource limits

## Requirements

- Linux x86_64 with Docker and the Compose plugin
- About 1 CPU core and 500 MB RAM per server, ~3 GB disk for the game files
- A server key from the Phoenix Heroes website

## Install

```sh
curl -fsSL https://github.com/no402/bfh-server-phoenixheroes/releases/latest/download/install.sh | sudo bash
```

The script asks for your server key (input hidden), writes `/opt/bfh-server/.env` and
starts the server. The first start downloads the game (~2.4 GB) - watch it with
`docker compose logs -f`. Options:

```sh
curl -fsSL .../install.sh | sudo bash -s -- --dir /opt/bfh-server-2 --port 18568 --name bfh-server-2
```

| Option | Default | |
|---|---|---|
| `--dir` | `/opt/bfh-server` | install directory |
| `--port` | `18567` | game port (UDP) |
| `--name` | `bfh-server` | container name |
| `--game-from PATH` | | copy existing game files instead of downloading |
| `--ref` | latest release | tag or branch |
| `--now` | | on upgrade: switch right away instead of at round end |

Open the game port (UDP) in your firewall - voice chat uses it too - for example:

```sh
sudo ufw allow 18567/udp
```

Docker publishes the ports itself, so with plain iptables/nftables the rules belong in
the `DOCKER-USER` chain, not `INPUT`.

### Game files

The server is the game itself (`BFHeroes.exe +dedicated 1`). The updater installs it the
same way the Phoenix launcher does: Phoenix files from the Phoenix CDN, the original EA
base files from EA's patch archives. URLs come from the manifest, every file is checked
with sha256. Nothing of the game is stored in this repository or in the image.

Ranked works under Wine as long as `BFHeroes.exe`, `dice_py.dll` and `pn_bfh.dll` are
unmodified (the updater keeps them that way).

Like the launcher, the updater patches EA's `BFHeroes.exe` right after download so it
loads `pn_bfh.dll` (`patch_ea_exe.py`, from the Phoenix team). The result is byte for byte
the launcher's file; any other exe is left alone and the update stops with an error.

## Everyday use

Run `bfhctl` in the install directory. Nothing drops players in the middle of a round:
restart, stop and applying changes wait for the round end or an empty server
(`--now` skips the wait). They run detached, so you can close the SSH session; progress
goes to `bfhctl.log`.

```sh
./bfhctl status              # container, revision, player traffic, camera fix
./bfhctl logs                # server output
./bfhctl restart             # restart at the next round end
./bfhctl stop / start        # stop at the next round end / start
nano .env && ./bfhctl apply  # change settings, active at the next round end
sudo ./bfhctl upgrade        # newest release of this package, active at the next round end
```

Settings are in `.env` (see `.env.example`).
Server name, banner, player and bot counts are set in the Phoenix web console, which
overrides the local files on every start.

The map list can be edited on the website too, but the change is written straight into
`game/mods/bfheroes/Settings/maplist.con` on your server (Windows line endings) - the site
keeps no copy and does not restore it. The updater never overwrites that file; **back it up**
like your `.env`.

The server key is passed to the game on its command line. By default **every local user on
the host** can read it with `ps`, and the `docker` group with `docker inspect`. Run the
server on a host without untrusted shell users, or hide other users' processes by mounting
`/proc` with `hidepid=2`.

## Updates

On start and then every hour (`UPDATE_INTERVAL`) the server compares its files with the
Phoenix manifest. New files are downloaded while the server keeps running. At the next
round end, or once nobody is connected, the game stops and starts again with the new
files - the container keeps running.

If Phoenix changes one of your settings files, your version stays and theirs is saved as
`<name>.upstream` next to it.

### Daily restart

`DAILY_RESTART=05:00` in `.env` (several times: `05:00,17:00`) restarts the game once a day, at that time in the time zone
`TZ` (e.g. `TZ=Europe/Berlin`; the installer sets the host's zone), as soon as the server is
empty (default in new installs; leave it empty to turn it off). If players stay online,
it waits up to `DAILY_RESTART_WINDOW` seconds (2 h) and then restarts at the next round
end. The Phoenix team recommends a daily restart for servers that run for days.

Undo the last update: set `AUTO_UPDATE=0` in `.env`, then

```sh
./bfhctl stop --now && docker compose run --rm bfh bfh-update rollback && ./bfhctl start
```

Upgrade this package (game updates from Phoenix are installed automatically, see above):
run the install command again - it always fetches the latest release. Add `--dir` if the
server is not in `/opt/bfh-server`; port and container name are read from its `.env`.

```sh
curl -fsSL https://github.com/no402/bfh-server-phoenixheroes/releases/latest/download/install.sh \
  | sudo bash -s -- --dir /opt/bfh-server-2
```

From v0.1.5 on, `sudo ./bfhctl upgrade` in the install directory does the same, and
`./bfhctl upgrade --check` shows the installed and the latest release.

`.env`, `compose.override.yml` and `game/` are kept; the new image is built right away and
activated at the next round end (`--now` to switch immediately). Releases are listed at
<https://github.com/no402/bfh-server-phoenixheroes/releases>.

## Several servers on one host

Install each server into its own directory with its own ports, container name and key:

```sh
curl -fsSL .../install.sh | sudo bash -s -- --dir /opt/bfh-server-2 --port 18568 --name bfh-server-2
```

Host-specific extras (DNS servers, a fixed subnet, AppArmor profile, ...) go into
`compose.override.yml` next to `compose.yml`. Docker Compose merges it automatically and
the installer never touches it:

```yaml
services:
  bfh:
    dns: [1.1.1.1, 9.9.9.9]
```

## Uninstall

```sh
cd /opt/bfh-server && sudo docker compose down -v   # container, network, Wine prefix
sudo rm -rf /opt/bfh-server                          # game files, settings and .env
```

## Exit 42 crash

Some servers occasionally exit with code 42 right after a round ends. Docker restarts
them within seconds. `CAMERA_FIX=1` applies a workaround suggested by the Phoenix team
(turns off the round cameras in the level files); `CAMERA_FIX=0` puts the originals back.

## FAQ

**The website's Restart button does nothing.** `PN_RELAUNCH=1` is set in `compose.yml`;
the server must be restarted by Docker after it exits (`restart: unless-stopped`).

**Does the server count as ranked?** Yes, as long as `BFHeroes.exe`, `dice_py.dll` and
`pn_bfh.dll` are the files the updater installs (patched exe `b395103d...`).

**Where are the logs?** `docker compose logs -f`, and the game's own logs in
`game/mods/bfheroes/Logs/` and `game/Logs/wine/wine.log`.

**Change server name, bots, max players, maps?** In the Phoenix web console. Server
settings are applied on every start; map list changes are written to your local
`maplist.con`, so keep a backup of it.

## Files

| File | |
|---|---|
| `install.sh` | installer / upgrader |
| `compose.yml` | container definition, reads `.env` |
| `Dockerfile` | Debian + Wine image |
| `entrypoint.sh` | update, start, restart-for-update loop |
| `bfh-update.py` | updater, runs inside the container |
| `bfhctl` | graceful restart / stop / apply on the host |
| `patch_ea_exe.py` | turns EA's `BFHeroes.exe` into the launcher's (Phoenix team) |
| `.env` | your settings and server key - keep private |

The server key is passed to the game as `+soldierName <first 8 characters> +sessionId <key>`
and never written to a file or into the image.

## Credits

Built and run by no402 ("[DE] no402" servers). The exit 42 camera workaround and the
install rules for the EA base files come from the Phoenix Heroes team. Battlefield Heroes is a trademark of Electronic Arts; Phoenix
Heroes is a community project. This repository contains no game files.

## License

MIT, see [LICENSE](LICENSE).
