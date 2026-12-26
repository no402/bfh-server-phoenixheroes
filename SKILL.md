---
name: bfh-server-phoenixheroes
description: Operate a Battlefield Heroes (Phoenix Heroes) dedicated server installed with this repository - status, logs, settings, restarts, upgrades, crash capture, backups. Use when asked to check, change, restart, upgrade or debug such a server.
---

# Operating a Phoenix Heroes server

The server runs in Docker, one install directory per server (default `/opt/bfh-server`,
further servers e.g. `/opt/bfh-server-2`). Work inside that directory. Every
`bfhctl` command needs root (`sudo`): it reads `.env`, which holds the server key.

## Rules

- **Never drop a running round.** Use `sudo ./bfhctl restart|stop|apply` - they wait for the
  round end or an empty server. Use `--now` only when the user asks for it explicitly.
  Never `docker restart`, `docker compose down/up` or `docker kill` a running server.
- **Never print the server key.** It is `SERVER_KEY` in `.env` and appears on the game's
  command line (`ps`, `docker inspect`) and possibly in `logs/game.log`. Read
  `.env` keys only (`sudo cut -d= -f1 .env`), never values; redact logs before sharing.
- **Do not edit package files** (`compose.yml`, `Dockerfile`, `entrypoint.sh`, `bfhctl`,
  `bfh-update.py`, `install.sh`) - upgrades replace them. Settings go into `.env`, host
  extras into `compose.override.yml`.
- **Do not delete** `game/` (game files, settings, logs), `.env`, `.previous/` or the
  `wineprefix` volume.

## Tasks

| Task | Command |
|---|---|
| Status, installed game revision | `sudo ./bfhctl status` |
| Installed / latest package release | `sudo ./bfhctl upgrade --check` |
| Server log (start, updates, restarts, exit codes) | `tail -n 200 logs/server.log` |
| Game / Wine output, timestamped | `tail -n 200 logs/game.log` |
| Rounds played | `tail game/mm_ph_rounds.log` |
| Progress of a scheduled restart/apply/upgrade | `tail -n 50 bfhctl.log` |
| Change a setting | edit `.env`, then `sudo ./bfhctl apply` |
| Restart at round end | `sudo ./bfhctl restart` |
| Upgrade the package | `sudo ./bfhctl upgrade` (switch at round end, automatic rollback if unhealthy) |
| Undo the last game update | `AUTO_UPDATE=0` in `.env`, then `sudo ./bfhctl stop --now && sudo docker compose run --rm bfh bfh-update rollback && sudo ./bfhctl start` (only on request - it stops the server immediately) |
| Back up settings | `sudo sh -c 'umask 077; tar czf /root/bfh-settings-$(date +%F).tgz .env compose.override.yml game/mods/bfheroes/Settings/*.con'` (holds the server key) |

Server name, players, bots and maps are set in the Phoenix web console, not locally.
Map edits there are written to `game/mods/bfheroes/Settings/maplist.con` - back it up.

## Capture a crash

1. `.env`: `WINEDEBUG=err+all,+seh`, then `sudo ./bfhctl apply`.
2. After the next crash: `grep "exit code" logs/server.log` gives exit code and time;
   in `logs/game.log` find the same "exit code" line and take the ~300 lines
   before it (look for `dispatch_exception code=... addr=...`).
3. Redact the server key, then hand the excerpt to the user for the Phoenix team.
4. `.env`: `WINEDEBUG=-all`, then `sudo ./bfhctl apply`.

Exit 42 right after a round end is a known game crash with an unknown cause. `CAMERA_FIX=1` is a
possible workaround (no exit 42 since it was turned on on one server, but not proven).
Docker restarts the server automatically after any crash.

## When an upgrade failed

`bfhctl.log` says "rolled back" - the server runs the previous version again (files in
`.previous/`, image `<image>-previous`). Report the log lines around it; do not retry in
a loop.
