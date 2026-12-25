# Battlefield Heroes (Phoenix Heroes) dedicated server for Linux

Runs the Phoenix Heroes dedicated server in Docker with Wine, with automatic game updates.
One install command, one settings file.

- Debian 13 + Wine 10 (32-bit prefix), no X server, no winetricks
- Installs the complete game from the public Phoenix manifest (no Windows PC needed)
- Updates are sha256-checked and installed at round end or when the server is empty
- Your server settings (maplist, ServerSettings, modmanager, voip) are never overwritten
- Locked-down container: no root, no capabilities, read-only filesystem, resource limits

## Requirements

- Linux x86_64 with Docker and the Compose plugin
- About 1 CPU core and 500 MB RAM per server, ~3 GB disk for the game files
- A server key from the Phoenix Heroes website

## Install

```sh
curl -fsSL https://raw.githubusercontent.com/no402/bfh-server-phoenixheroes/main/install.sh | sudo bash
```

The script asks for your server key (input hidden), writes `/opt/bfh-server/.env` and
starts the server. The first start downloads the game (~2.4 GB) - watch it with
`docker compose logs -f`. Options:

```sh
curl -fsSL .../install.sh | sudo bash -s -- --dir /opt/bfh-server-2 --port 18568 --voice 55126 --name bfh-server-2
```

| Option | Default | |
|---|---|---|
| `--dir` | `/opt/bfh-server` | install directory |
| `--port` | `18567` | game port (UDP) |
| `--voice` | `55125` | voice port (UDP) |
| `--name` | `bfh-server` | container name |
| `--game-from PATH` | | copy existing game files instead of downloading |
| `--ref` | `main` | branch or tag |

Open the game and voice port (UDP) in your firewall.

### Game files

The server is the game itself (`BFHeroes.exe +dedicated 1`). The updater installs it the
same way the Phoenix launcher does: Phoenix files from the Phoenix CDN, the original EA
base files from EA's patch archives. URLs come from the manifest, every file is checked
with sha256. Nothing of the game is stored in this repository or in the image.

Ranked works under Wine as long as `BFHeroes.exe`, `dice_py.dll` and `pn_bfh.dll` are
unmodified (the updater keeps them that way).

> **Known gap (Dec 2026):** a fully downloaded install currently exits with code 42 on
> start, because the `BFHeroes.exe` from the EA archive is not the one the Phoenix launcher
> installs. Until that is solved, copy `BFHeroes.exe` from a launcher install into `game/`
> (or use `--game-from`). Installed EA files are never replaced by the updater.

## Everyday use

Run in the install directory:

```sh
docker compose logs -f                        # server output
docker compose exec bfh bfh-update status     # revision, player traffic, camera fix
docker compose restart                        # restart now
docker compose down / up -d                   # stop / start
```

Settings are in `.env` (see `.env.example`); apply changes with `docker compose up -d`.
Server name, banner, player and bot counts are set in the Phoenix web console, which
overrides the local files on every start. The map list stays local:
`game/mods/bfheroes/Settings/maplist.con` (Windows line endings).

Several servers on one host: install each into its own directory with its own ports,
container name and server key.

## Updates

On start and then every hour (`UPDATE_INTERVAL`) the server compares its files with the
Phoenix manifest. New files are downloaded while the server keeps running. At the next
round end, or once nobody is connected, the game stops and starts again with the new
files - the container keeps running.

If Phoenix changes one of your settings files, your version stays and theirs is saved as
`<name>.upstream` next to it.

Undo the last update: set `AUTO_UPDATE=0` in `.env`, then

```sh
docker compose stop && docker compose run --rm bfh bfh-update rollback && docker compose up -d
```

Upgrade these scripts: run the install command again (`.env` and `game/` are kept).

## Exit 42 crash

Some servers occasionally exit with code 42 right after a round ends. Docker restarts
them within seconds. `CAMERA_FIX=1` applies a workaround suggested by the Phoenix team
(turns off the round cameras in the level files); `CAMERA_FIX=0` puts the originals back.

## Files

| File | |
|---|---|
| `install.sh` | installer / upgrader |
| `compose.yml` | container definition, reads `.env` |
| `Dockerfile` | Debian + Wine image |
| `entrypoint.sh` | update, start, restart-for-update loop |
| `bfh-update.py` | updater, runs inside the container |
| `.env` | your settings and server key - keep private |

The server key is passed to the game as `+soldierName <first 8 characters> +sessionId <key>`
and never written to a file or into the image.

## Credits

Built and run by no402 ("[DE] no402" servers). The exit 42 camera workaround and the
install rules for the EA base files come from the Phoenix Heroes team. Battlefield Heroes is a trademark of Electronic Arts; Phoenix
Heroes is a community project. This repository contains no game files.

## License

MIT, see [LICENSE](LICENSE).
