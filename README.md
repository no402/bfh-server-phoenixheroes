# Battlefield Heroes (Phoenix Heroes) dedicated server for Linux

A Phoenix Heroes server in Docker that installs itself, keeps itself up to date and never
drops a round. One command, one settings file.

```sh
curl -fsSL https://github.com/no402/bfh-server-phoenixheroes/releases/latest/download/install.sh | sudo bash
```

## Why this setup

- **Always on the current game version.** The server checks the Phoenix manifest every hour,
  downloads new files while it keeps running and restarts the game at the next round end or
  when nobody is online. On by default (`AUTO_UPDATE=1`).
- **Never interrupts a round.** Game updates, restarts, settings changes and upgrades of
  this package all wait for the round end or an empty server.
- **No Windows PC, no game files to copy.** The complete game is installed the way the
  Phoenix launcher does it - Phoenix files from the Phoenix CDN, EA base files from EA's
  archives, every file sha256-checked. Ranked stays intact.
- **Safe upgrades with automatic rollback.** A new release is built before anything is
  touched; if the server does not come up healthy, it switches back to the previous version
  by itself.
- **Daily restart** at a time of your choice, in your time zone, as the Phoenix team
  recommends for long-running servers.
- **Your settings stay yours.** Map list, server settings and modmanager config are never
  overwritten by updates.
- **Locked-down container.** No root, no capabilities, read-only filesystem, resource
  limits. Several servers per host.

## Install

You need Linux x86_64 with Docker and the Compose plugin, about 1 CPU core, 500 MB RAM and
3 GB disk per server, and a server key from the Phoenix Heroes website.

```sh
curl -fsSL https://github.com/no402/bfh-server-phoenixheroes/releases/latest/download/install.sh | sudo bash
```

The installer asks for your server key (input hidden), writes `/opt/bfh-server/.env` and
starts the server. The first start downloads the game (~2.4 GB): `sudo ./bfhctl logs`.

Open the game port in your firewall (voice chat uses it too), e.g.
`sudo ufw allow 18567/udp`. With plain iptables/nftables the rule belongs in the
`DOCKER-USER` chain, because Docker publishes the port itself.

| Option (after `bash -s --`) | Default | |
|---|---|---|
| `--dir` | `/opt/bfh-server` | install directory |
| `--port` | `18567` | game port (UDP) |
| `--name` | `bfh-server` | container name |
| `--game-from PATH` | | copy existing game files instead of downloading |
| `--ref` | latest release | tag or branch |
| `--now` | | on upgrade: switch right away instead of at round end |

## Updates

**Game updates** from Phoenix install themselves (see above).

**This package:** run the install command again - it always fetches the latest release.
For a server outside `/opt/bfh-server` add `--dir`; port and container name are read from
its `.env`.

```sh
curl -fsSL https://github.com/no402/bfh-server-phoenixheroes/releases/latest/download/install.sh \
  | sudo bash -s -- --dir /opt/bfh-server-2
```

Container managers (Dockhand, What's Up Docker, Watchtower) are told to leave the
container alone - the image is built locally and an automatic recreate would end the round.

Since v0.1.5 `sudo ./bfhctl upgrade` does the same, `sudo ./bfhctl upgrade --check` only shows
the installed and the latest release. Watch the repository (Watch -> Custom -> Releases) to
hear about new ones.

What an upgrade does:

1. Downloads the release and builds the new image - if that fails, nothing has changed.
2. Keeps the current files in `.previous/` and the current image as `<image>-previous`.
3. Replaces only the package files. `.env` (new settings are appended), `compose.override.yml`
   and `game/` are kept.
4. Switches at the next round end, then waits until the server is healthy. If it is not,
   it goes back to the previous version automatically (`bfhctl.log` says so).

## Everyday use

Run `bfhctl` in the install directory, with `sudo`: every command reads `.env`, which only root
may read because it holds the server key. Everything that would drop players waits for the
round end or an empty server (`--now` skips the wait) and runs detached, so you can close
the SSH session; progress goes to `bfhctl.log`.
One command waits at a time: a newer one replaces it.

```sh
sudo ./bfhctl status         # container, revision, player traffic
sudo ./bfhctl logs           # server output
sudo ./bfhctl restart        # restart at the next round end
sudo ./bfhctl stop           # stop at the next round end
sudo ./bfhctl start          # start
sudo nano .env && sudo ./bfhctl apply   # change settings, active at the next round end
sudo ./bfhctl upgrade        # newest release of this package
```

Server name, banner, player and bot counts and the map list are set in the Phoenix web
console.

## Settings (`.env`)

| Setting | Default | |
|---|---|---|
| `AUTO_UPDATE` | `1` | install Phoenix game updates automatically |
| `UPDATE_INTERVAL` | `3600` | seconds between update checks |
| `DAILY_RESTART` | `05:00` | daily restart when the server is empty; several: `05:00,17:00`; empty = off |
| `TZ` | host zone | time zone for `DAILY_RESTART` and all log timestamps |
| `BIND_IP` | all | listen on one address only |
| `CAMERA_FIX` | `0` | possible workaround for the occasional "exit 42" crash after a round (turns off the round cameras; cause still unknown) |
| `CPUS` / `MEM_LIMIT` | `2.0` / `1536m` | resources per server |
| `WINEDEBUG` | `-all` | Wine output in `logs/game.log`: `-all` off, `err+all` errors only, `err+all,+seh` crash details |
| `LOG_MAX_MB` / `LOG_KEEP` | `50` / `3` | every file in `logs/` is rotated at this size, this many old files kept |
| `GAME_OUTPUT_TO_DOCKER_LOGS` | `0` | also show the game output in `docker compose logs` |

All settings with explanations: [`.env.example`](.env.example).

## Several servers on one host

Each server gets its own directory, port, container name and key:

```sh
curl -fsSL https://github.com/no402/bfh-server-phoenixheroes/releases/latest/download/install.sh \
  | sudo bash -s -- --dir /opt/bfh-server-2 --port 18568 --name bfh-server-2
```

## Host-specific settings (`compose.override.yml`)

`compose.yml` belongs to the package and is replaced on every upgrade. Anything your host
needs on top goes into `compose.override.yml` in the same directory: Docker Compose merges
it automatically, and upgrades never touch it. Typical uses - DNS servers when the host
firewall blocks Docker's resolver, a fixed subnet for firewall rules, an AppArmor profile,
CPU priority:

```yaml
services:
  bfh:
    dns: [1.1.1.1, 9.9.9.9]
    cpu_shares: 256
networks:
  default:
    ipam:
      config:
        - subnet: 172.30.10.0/28
```

Settings that the package knows about (port, time zone, restarts, ...) belong in `.env`.

## Common tasks

Logs are in the install directory, one file per source. Those in `logs/` are rotated at
`LOG_MAX_MB` (50 MB, `LOG_KEEP` = 3 old files kept):

| File | Content |
|---|---|
| `logs/server.log` | start, game updates, restarts, exit codes (= `docker compose logs`) |
| `logs/game.log` | everything Wine and the game print, timestamped |
| `bfhctl.log` | scheduled restarts, applies, upgrades and their health checks |

The game's own logs (rounds, modmanager, backend) stay in `game/`.


All commands in the install directory (`cd /opt/bfh-server`).

| Task | Command |
|---|---|
| Is it running, which revision? | `sudo ./bfhctl status` |
| What did the server do? | `tail -f logs/server.log` (start, updates, restarts - same as `docker compose logs`) |
| What did the game print? | `tail -f logs/game.log` |
| What did bfhctl do? | `tail -f bfhctl.log` (scheduled restarts, applies, upgrades) |
| Change a setting | `sudo nano .env && sudo ./bfhctl apply` |
| Restart | `sudo ./bfhctl restart` (round end) / `sudo ./bfhctl restart --now` |
| Upgrade this package | `sudo ./bfhctl upgrade` |
| Back up your settings | `sudo sh -c 'umask 077; tar czf /root/bfh-settings.tgz .env compose.override.yml game/mods/bfheroes/Settings/*.con'` (it holds your server key: keep it private) |

**Capture a crash for the Phoenix team**

1. In `.env` set `WINEDEBUG=err+all,+seh`, then `sudo ./bfhctl apply` (active at the next round
   end). Wine now writes exception codes and addresses to `logs/game.log`.
2. Wait for the crash. Docker restarts the server by itself; the exit code is in
   `logs/server.log` ("Server exited, exit code ...").
3. Send the end of the log before the crash:
   `grep -n "exit code" logs/game.log | tail -1`, then the ~300 lines before
   that line number. The log can contain your server key - search for it and remove it
   before sharing.
4. Set `WINEDEBUG=-all` again and `sudo ./bfhctl apply`.

To see the game output in `docker compose logs` as well, set `GAME_OUTPUT_TO_DOCKER_LOGS=1`.

## Good to know

- **Back up your map list.** Map edits on the website are written straight into
  `game/mods/bfheroes/Settings/maplist.con` on your server; the site keeps no copy. Back it
  up together with `.env`.
- **Server key visibility.** The key is passed to the game on its command line, so every
  local user can see it with `ps` (and the `docker` group with `docker inspect`). Use a host
  without untrusted shell users, or mount `/proc` with `hidepid=2`.
- **Ranked** works as long as `BFHeroes.exe`, `dice_py.dll` and `pn_bfh.dll` are the files
  the updater installs. Like the launcher, it patches EA's `BFHeroes.exe` to load
  `pn_bfh.dll` (`patches/patch_ea_exe.py`, from the Phoenix team) - byte for byte the launcher's file.
- **Changed settings files from Phoenix** are saved as `<name>.upstream` next to yours.
- **Undo the last game update:** set `AUTO_UPDATE=0`, then
  `sudo ./bfhctl stop --now && sudo docker compose run --rm bfh bfh-update rollback && sudo ./bfhctl start`.
- **Logs:** the game's own logs (rounds, modmanager, backend) are in
  `game/mods/bfheroes/Logs/` and `game/modmanager.log`.
- **The website's Restart button** works because Docker restarts the server after it exits
  (`PN_RELAUNCH=1`, `restart: unless-stopped`).

## Uninstall

```sh
cd /opt/bfh-server && sudo docker compose down -v   # container, network, Wine prefix
sudo rm -rf /opt/bfh-server                          # game files, settings and .env
```

<details>
<summary>Files in this repository</summary>

| File | |
|---|---|
| `install.sh` | installer and upgrader |
| `compose.yml` | container definition, reads `.env` |
| `Dockerfile` | Debian 13 + Wine 10 (32-bit prefix), no X server |
| `entrypoint.sh` | update, start, restart-for-update loop |
| `bfh-update.py` | game updater, runs inside the container |
| `bfhctl` | graceful restart / stop / apply / upgrade on the host |
| `patches/patch_ea_exe.py` | turns EA's `BFHeroes.exe` into the launcher's (Phoenix team) |
| `SKILL.md` | operating guide for AI agents (same tasks as "Common tasks") |

Nothing of the game is stored in this repository or in the image.
</details>

## Credits

Built and run by no402 ("[DE] no402" servers). The exit 42 camera idea (a possible workaround), the exe
patcher and the install rules for the EA base files come from the Phoenix Heroes team.
Battlefield Heroes is a trademark of Electronic Arts; Phoenix Heroes is a community
project. This repository contains no game files.

## License

MIT, see [LICENSE](LICENSE).
