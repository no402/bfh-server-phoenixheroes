#!/usr/bin/env python3
"""bfh-update - keeps a Battlefield Heroes (Phoenix Heroes) dedicated server up to date.

Runs inside the container. The entrypoint calls it; you normally do not have to.

  bfh-update status            installed / available revision, player activity, camera fix
  bfh-update check             look for a new revision (exit code 10 = update available)
  bfh-update apply             download + install changed files (server must be stopped)
  bfh-update watch --pid PID   background watcher: on a new revision, download it, wait for
                               round end or an empty server, then stop the game (PID) so the
                               entrypoint restarts it with the new files; also does the
                               daily restart (DAILY_RESTART)
  bfh-update cameras           apply CAMERA_FIX (1 = turn off the round cameras, 0 = original)
  bfh-update rollback          put back the files replaced by the last update (server stopped)
  bfh-update wait-idle         block until the round ends or the server is empty
                               (used by bfhctl for graceful restarts)

Source of truth: the public Phoenix manifest (no login). It installs a complete server
from scratch: Phoenix files from their CDN, the original EA base files from EA's patch
archives (HTTP range request + LZMA). Every file is checked with sha256.
Server-local settings (installOnce in the manifest) are only installed when missing; if Phoenix changes them upstream, the new version is saved next to them as
<name>.upstream.

Settings (environment, see .env.example):
  MANIFEST_URL       default https://cdn.phoenixnetwork.net/game/4/manifest.json
  UPDATE_INTERVAL    seconds between checks in watch mode (default 3600)
  UPDATE_MAX_WAIT    give up waiting for round end after N seconds and restart anyway
                     (default 0 = wait as long as it takes)
  CAMERA_FIX         1 = possible workaround for the exit 42 crash after a round (default 0)
  DAILY_RESTART      restart the game at these times, e.g. 05:00 or 05:00,17:00 (default:
                     off), as soon as the server is empty
"""
import datetime, hashlib, json, lzma, os, re, shutil, signal, sys, time, urllib.parse, urllib.request, zipfile

GAME = os.environ.get("GAME_DIR", "/game")
STATE_DIR = os.path.join(GAME, ".bfh-update")
STATE_FILE = os.path.join(STATE_DIR, "state.json")
STAGING = os.path.join(STATE_DIR, "staging")
BACKUP = os.path.join(STATE_DIR, "backup")
RESTART_FLAG = os.path.join(STATE_DIR, "restart-requested")
ROUNDS_LOG = os.path.join(GAME, "mm_ph_rounds.log")
LEVELS = os.path.join(GAME, "mods", "bfheroes", "Levels")

MANIFEST_URL = os.environ.get("MANIFEST_URL", "https://cdn.phoenixnetwork.net/game/4/manifest.json")
UPDATE_INTERVAL = int(os.environ.get("UPDATE_INTERVAL", "3600"))
UPDATE_MAX_WAIT = int(os.environ.get("UPDATE_MAX_WAIT", "0"))
CAMERA_FIX = os.environ.get("CAMERA_FIX", "0") == "1"
AUTO_UPDATE = os.environ.get("AUTO_UPDATE", "1") == "1"
# Daily restart of the game, e.g. "05:00" in the time zone TZ; empty = off. From that time
# on it waits for an empty server; if nobody leaves within DAILY_RESTART_WINDOW seconds it
# restarts at the next round end instead. Skipped if the game started less than 6 h before.
DAILY_RESTART = os.environ.get("DAILY_RESTART", "").strip()
DAILY_RESTART_WINDOW = int(os.environ.get("DAILY_RESTART_WINDOW", "7200"))
DAILY_MIN_UPTIME = int(os.environ.get("DAILY_MIN_UPTIME", str(6 * 3600)))   # mainly for tests
KEEP_BACKUPS = 2

# No player sends packets -> the server is empty. Measured: one player ~30 UDP packets/s,
# empty server 0/s. Counted in the container's own network namespace (no host access needed).
EMPTY_PPS = 2
EMPTY_SECONDS = 120
ROUND_END_GRACE = 10   # seconds after the ROUND line before stopping (stats still on their way)

# Installed only when missing, never overwritten (installOnce in the manifest; listed here
# as well in case the flag ever disappears).
PROTECTED = {p.lower() for p in (
    "mods/bfheroes/Settings/maplist.con",
    "mods/bfheroes/Settings/ServerSettings.con",
    "mods/bfheroes/Settings/modmanager.con",
)}

# Possible exit 42 workaround (Phoenix team idea, cause not confirmed): comment out the four gameLogic camera
# commands in every level's server.zip (GameModes/*/*/GameLogicSettings.con).
CAMERA = re.compile(rb"(?im)^([ \t]*)(gameLogic\.(?:setTeamSpawnCamera|setOverheadCamAtDeath|"
                    rb"setOverheadCamAtEndOfRound(?:Win|Lose)Team)\b)")
CAMERA_SETTINGS = re.compile(r"(?i)^GameModes/[^/]+/[^/]+/GameLogicSettings\.con$")
CAMERA_BACKUP = ".orig-cameras"

# The launcher patches EA's BFHeroes.exe after download (import of pn_bfh.dll, large address
# aware). patch_ea_exe.py (from the Phoenix team) does the same, byte for byte. The manifest
# lists EA's hash; the patched file counts as up to date.
EXE = "bfheroes.exe"
PATCHER = os.environ.get("BFH_PATCHER", "/usr/local/bin/patch_ea_exe.py")


def patcher():
    import importlib.util
    spec = importlib.util.spec_from_file_location("patch_ea_exe", PATCHER)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def patched_hash(e):
    """sha256 an installed file may have instead of the manifest's: only for EA's BFHeroes.exe,
    the one the launcher patches. Any other version Phoenix may ship is installed as it is."""
    if rel_of(e).lower() == EXE:
        p = patcher()
        if e["sha256"] == p.EA:
            return p.PATCHED
    return None


def log(msg):
    print(f"[{datetime.datetime.now():%Y-%m-%d %H:%M:%S}] bfh-update: {msg}", flush=True)


# ------------------------------------------------------------------ helpers

def fetch(url, dest=None, timeout=120, tries=3, headers=None):
    for attempt in range(1, tries + 1):
        try:
            req = urllib.request.Request(url, headers={"User-Agent": "bfh-update/3", **(headers or {})})
            with urllib.request.urlopen(req, timeout=timeout) as r:
                if dest is None:
                    return r.read()
                tmp = dest + ".part"
                with open(tmp, "wb") as f:
                    shutil.copyfileobj(r, f, 1 << 20)
                os.replace(tmp, dest)
                return None
        except Exception:
            if attempt == tries:
                raise
            time.sleep(5 * attempt)


def fetch_lzma_range(url, offset, length, dest, tries=3):
    """Byte range of an EA patch archive, LZMA-decompressed while streaming to dest
    (memory stays small even for the 400+ MB client archives)."""
    for attempt in range(1, tries + 1):
        try:
            req = urllib.request.Request(url, headers={
                "User-Agent": "bfh-update/3", "Range": f"bytes={offset}-{offset + length - 1}"})
            got, tmp = 0, dest + ".part"
            dec = lzma.LZMADecompressor(format=lzma.FORMAT_ALONE)
            with urllib.request.urlopen(req, timeout=120) as r, open(tmp, "wb") as f:
                while True:
                    chunk = r.read(1 << 20)
                    if not chunk:
                        break
                    got += len(chunk)
                    f.write(dec.decompress(chunk))
            if got != length:
                raise RuntimeError(f"range request returned {got} bytes, expected {length}")
            os.replace(tmp, dest)
            return
        except Exception:
            if attempt == tries:
                raise
            time.sleep(5 * attempt)


def manifest():
    return json.loads(fetch(MANIFEST_URL, timeout=30))


def sha256(path):
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def file_ok(path, e):
    if not path or not os.path.isfile(path):
        return False
    if os.path.getsize(path) == e["size"] and sha256(path) == e["sha256"]:
        return True
    alt = patched_hash(e)
    return bool(alt) and sha256(path) == alt


def patch_exe(path):
    """EA BFHeroes.exe -> launcher version. The patcher refuses unknown files."""
    p = patcher()
    with open(path, "rb") as f:
        data = f.read()
    h = hashlib.sha256(data).hexdigest()
    if h == p.PATCHED:
        return
    if h != p.EA:
        raise RuntimeError(f"unknown BFHeroes.exe (sha256 {h[:12]}), not patching")
    out = p.patch(data)
    if hashlib.sha256(out).hexdigest() != p.PATCHED:
        raise RuntimeError("patched BFHeroes.exe has an unexpected sha256")
    tmp = path + ".tmp"
    with open(tmp, "wb") as f:
        f.write(out)
    os.replace(tmp, path)
    log("BFHeroes.exe patched for Phoenix (pn_bfh.dll import)")


def load_state():
    try:
        with open(STATE_FILE) as f:
            return json.load(f)
    except (OSError, ValueError):
        return {}


def save_state(st):
    os.makedirs(STATE_DIR, exist_ok=True)
    tmp = STATE_FILE + ".tmp"
    with open(tmp, "w") as f:
        json.dump(st, f, indent=1)
    os.replace(tmp, STATE_FILE)


def game_index():
    """lowercase relative path -> real path (Windows game on a case-sensitive filesystem)."""
    idx = {}
    for d, dirs, files in os.walk(GAME):
        if os.path.abspath(d) == os.path.abspath(STATE_DIR):
            dirs[:] = []
            continue
        dirs[:] = [x for x in dirs if os.path.join(d, x) != STATE_DIR]
        for fn in files:
            p = os.path.join(d, fn)
            idx[os.path.relpath(p, GAME).lower()] = p
    return idx


def target_path(rel, idx):
    """Reuse the existing spelling; otherwise resolve folders case-insensitively."""
    key = rel.lower()
    if key in idx:
        return idx[key]
    cur, parts = GAME, rel.split("/")
    for part in parts[:-1]:
        match = None
        if os.path.isdir(cur):
            match = next((x for x in os.listdir(cur)
                          if x.lower() == part.lower() and os.path.isdir(os.path.join(cur, x))), None)
        cur = os.path.join(cur, match or part)
    return os.path.join(cur, parts[-1])


def rel_of(e):
    return e["path"].replace("\\", "/")


def entries(m):
    """All files of a complete install, launcher rules:
    - Phoenix "files" win over EA "cdnFiles" with the same path (case-insensitive)
    - cdnFiles listed in ignoredFiles are skipped
    Each entry gets "_src" = "phoenix" or "ea"."""
    out, seen = [], set()
    for e in m["files"]:
        out.append(dict(e, _src="phoenix"))
        seen.add(rel_of(e).lower())
    ignored = {p.replace("\\", "/").lower() for p in m.get("ignoredFiles", [])}
    for e in m.get("cdnFiles", []):
        key = rel_of(e).lower()
        if key not in seen and key not in ignored:
            out.append(dict(e, _src="ea"))
    return out


def is_once(e):
    return bool(e.get("installOnce")) or rel_of(e).lower() in PROTECTED


def download(m, e, dest):
    """Phoenix file: plain HTTPS. EA file: byte range of an LZMA-compressed patch archive.
    URLs are built from the manifest each time (Phoenix may move the EA files)."""
    rel = rel_of(e)
    if e["_src"] == "phoenix":
        fetch(m["baseUrl"].rstrip("/") + "/" + urllib.parse.quote(rel), dest)
    else:
        url = f"{m['customCdnUrl'].rstrip('/')}/build_{m['buildId']}/{e['archive']}"
        fetch_lzma_range(url, e["offset"], e["length"], dest)
    if not file_ok(dest, e):   # plain HTTP for EA files - the checksum is the only guarantee
        raise RuntimeError(f"checksum mismatch for {rel} ({e['_src']})")
    if patched_hash(e):
        patch_exe(dest)


# ------------------------------------------------------------------ plan / stage / apply

def plan(m, st):
    """Files to download: (todo, protected_upstream_changes)."""
    idx = game_index()
    known = st.get("protected_upstream", {})
    todo, upstream = [], []
    for e in entries(m):
        key = rel_of(e).lower()
        cur = idx.get(key)
        if is_once(e):
            if not cur:
                todo.append(e)                      # fresh install: take the default
            elif known.get(key) not in (None, e["sha256"]):
                upstream.append(e)                  # Phoenix changed it: save as .upstream
            continue
        if file_ok(cur, e):
            continue
        if cur and file_ok(cur + CAMERA_BACKUP, e):  # zip patched by CAMERA_FIX, original is current
            continue
        todo.append(e)
    return todo, upstream


def stage(m, items):
    """Download into staging/<revision>/ and verify. Reuses already staged files."""
    rev = str(m.get("revision"))
    d = os.path.join(STAGING, rev)
    if os.path.isdir(STAGING):
        for old in os.listdir(STAGING):
            if old != rev:
                shutil.rmtree(os.path.join(STAGING, old), ignore_errors=True)
    total = 0
    for e in items:
        rel = rel_of(e)
        dest = os.path.join(d, rel)
        if file_ok(dest, e):
            if patched_hash(e):
                patch_exe(dest)        # staged by an interrupted run: may still be EA's original
            continue
        os.makedirs(os.path.dirname(dest), exist_ok=True)
        download(m, e, dest)
        total += e["size"]
    return d, total


def ensure_exe_patched():
    """Also covers an EA original that got into the game folder some other way."""
    exe = game_index().get(EXE)
    if exe and sha256(exe) == patcher().EA:
        patch_exe(exe)


def cmd_apply():
    try:
        return _apply()
    finally:
        try:
            ensure_exe_patched()
        except Exception as ex:
            log(f"ERROR: {ex}")


def _apply():
    st = load_state()
    try:
        m = manifest()
    except Exception as ex:
        log(f"WARN: manifest unreachable ({type(ex).__name__}), keeping current files")
        return 0
    rev = m.get("revision")
    if "protected_upstream" not in st:          # first run: remember upstream versions
        st["protected_upstream"] = {rel_of(e).lower(): e["sha256"] for e in entries(m) if is_once(e)}
    todo, upstream = plan(m, st)
    if not todo and not upstream:
        if st.get("installed_revision") != rev:
            log(f"files match revision {rev}")
        st["installed_revision"] = rev
        st["last_check"] = datetime.datetime.now().isoformat(timespec="seconds")
        save_state(st)
        shutil.rmtree(STAGING, ignore_errors=True)
        return 0

    size = sum(e["size"] for e in todo) / 1e6
    log(f"updating to revision {rev}: {len(todo)} files, {size:.0f} MB"
        + (f", {len(upstream)} upstream settings" if upstream else "")
        + (" - first install, this takes a while" if size > 500 else ""))
    try:
        d, total = stage(m, todo + upstream)
    except Exception as ex:
        log(f"ERROR: download failed ({ex}) - nothing changed")
        return 1
    if total:
        log(f"downloaded {total / 1e6:.1f} MB")

    idx = game_index()
    bdir = os.path.join(BACKUP, str(rev))
    shutil.rmtree(bdir, ignore_errors=True)
    replaced = []
    for e in todo:
        rel = rel_of(e)
        dst = target_path(rel, idx)
        if os.path.exists(dst):
            b = os.path.join(bdir, "files", rel)
            os.makedirs(os.path.dirname(b), exist_ok=True)
            shutil.copy2(dst, b)
            replaced.append(rel)
        if os.path.exists(dst + CAMERA_BACKUP):  # original was replaced, old backup is stale
            os.remove(dst + CAMERA_BACKUP)
        os.makedirs(os.path.dirname(dst), exist_ok=True)
        shutil.move(os.path.join(d, rel), dst)
    for e in upstream:
        rel = rel_of(e)
        dst = target_path(rel, idx) + ".upstream"
        shutil.move(os.path.join(d, rel), dst)
        st["protected_upstream"][rel.lower()] = e["sha256"]
        log(f"NOTE: Phoenix changed {rel}; your version is kept, theirs saved as {os.path.basename(dst)}")
    if replaced:
        with open(os.path.join(bdir, "replaced.json"), "w") as f:
            json.dump({"from_revision": st.get("installed_revision"), "to_revision": rev,
                       "files": replaced}, f, indent=1)
    backups = sorted(os.listdir(BACKUP), key=lambda x: os.path.getmtime(os.path.join(BACKUP, x))) \
        if os.path.isdir(BACKUP) else []
    for old in backups[:-KEEP_BACKUPS]:
        shutil.rmtree(os.path.join(BACKUP, old), ignore_errors=True)
    shutil.rmtree(STAGING, ignore_errors=True)
    st["previous_revision"] = st.get("installed_revision")
    st["installed_revision"] = rev
    st["last_apply"] = datetime.datetime.now().isoformat(timespec="seconds")
    save_state(st)
    log(f"revision {rev} installed")
    return 0


def cmd_rollback():
    if not os.path.isdir(BACKUP) or not os.listdir(BACKUP):
        log("no backup available")
        return 1
    last = max(os.listdir(BACKUP), key=lambda x: os.path.getmtime(os.path.join(BACKUP, x)))
    bdir = os.path.join(BACKUP, last)
    with open(os.path.join(bdir, "replaced.json")) as f:
        info = json.load(f)
    idx = game_index()
    for rel in info["files"]:
        shutil.copy2(os.path.join(bdir, "files", rel), target_path(rel, idx))
    st = load_state()
    st["installed_revision"] = info.get("from_revision")
    st["rolled_back_from"] = info.get("to_revision")
    save_state(st)
    log(f"restored {len(info['files'])} files from before revision {last}. "
        "Set AUTO_UPDATE=0 in .env, otherwise the next start installs it again.")
    return 0


# ------------------------------------------------------------------ camera workaround (exit 42)

def server_zips():
    if not os.path.isdir(LEVELS):
        return
    for d, _, files in os.walk(LEVELS):
        for fn in files:
            if fn.lower() == "server.zip":
                yield os.path.join(d, fn)


def patch_zip(path):
    with zipfile.ZipFile(path) as z:
        items, n = [], 0
        for info in z.infolist():
            data = z.read(info)
            if CAMERA_SETTINGS.match(info.filename):
                data, k = CAMERA.subn(rb"\1rem \2", data)
                n += k
            items.append((info, data))
    if not n:
        return 0
    if not os.path.exists(path + CAMERA_BACKUP):
        shutil.copy2(path, path + CAMERA_BACKUP)
    tmp = path + ".tmp"
    with zipfile.ZipFile(tmp, "w") as z:
        for info, data in items:
            z.writestr(info, data)
    os.replace(tmp, path)
    return n


def cmd_cameras():
    zips = list(server_zips())
    if CAMERA_FIX:
        lines = sum(patch_zip(p) for p in zips)
        if lines:
            log(f"CAMERA_FIX: turned off {lines} camera lines")
    else:
        restored = 0
        for p in zips:
            if os.path.exists(p + CAMERA_BACKUP):
                os.replace(p + CAMERA_BACKUP, p)
                restored += 1
        if restored:
            log(f"CAMERA_FIX off: restored {restored} original server.zip")
    return 0


# ------------------------------------------------------------------ watcher

def udp_in():
    with open("/proc/net/snmp") as f:
        rows = [l.split() for l in f if l.startswith("Udp:")]
    return int(rows[1][rows[0].index("InDatagrams")])


def rounds_logged():
    """Rounds in mm_ph_rounds.log; a missing file (fresh install) counts as 0."""
    try:
        with open(ROUNDS_LOG, "rb") as f:
            return sum(1 for l in f if b" ROUND " in l)
    except FileNotFoundError:
        return 0
    except OSError:
        return None


def wait_for_round_end_or_empty(pid, empty_only=0):
    """True at round end or once the server is empty. With empty_only=N, a round end only
    counts after N seconds (the first N seconds wait for an empty server only)."""
    start, rounds0 = time.time(), rounds_logged()
    quiet_since, last_udp, last_t = None, udp_in(), time.time()
    while True:
        time.sleep(5)
        if not os.path.exists(f"/proc/{pid}"):
            return False
        r = rounds_logged()
        now = time.time()
        if rounds0 is None:
            rounds0 = r
        elif r is not None and r > rounds0:
            if now - start >= empty_only:
                log("round end detected, letting the end-of-round stats go out")
                time.sleep(ROUND_END_GRACE)
                return True
            rounds0 = r
        cur = udp_in()
        pps = (cur - last_udp) / max(now - last_t, 1)
        last_udp, last_t = cur, now
        if pps < EMPTY_PPS:
            quiet_since = quiet_since or now
            if now - quiet_since >= EMPTY_SECONDS:
                log("server is empty")
                return True
        else:
            quiet_since = None
        if UPDATE_MAX_WAIT and now - start > max(UPDATE_MAX_WAIT, empty_only):
            log(f"no round end within {UPDATE_MAX_WAIT} s, restarting anyway")
            return True


def game_pid():
    for d in os.listdir("/proc"):
        if d.isdigit():
            try:
                with open(f"/proc/{d}/cmdline", "rb") as f:
                    if b"bfheroes.exe" in f.read().lower():
                        return int(d)
            except OSError:
                pass
    return None


def cmd_wait_idle():
    pid = game_pid()
    if not pid:
        log("game is not running")
        return 0
    log("waiting for round end or an empty server ...")
    wait_for_round_end_or_empty(pid)
    return 0


def next_daily(after):
    """Timestamp of the next DAILY_RESTART time after `after` (comma-separated HH:MM list,
    e.g. "05:00,17:00"), or None if off/invalid."""
    if not DAILY_RESTART:
        return None
    best = None
    for t in DAILY_RESTART.replace(" ", "").split(","):
        try:
            hh, mm = (int(x) for x in t.split(":"))
            d = datetime.datetime.fromtimestamp(after).replace(hour=hh, minute=mm, second=0, microsecond=0)
        except ValueError:
            log(f"WARN: DAILY_RESTART={DAILY_RESTART!r}: {t!r} is not HH:MM - daily restart off")
            return None
        if d.timestamp() <= after:
            d += datetime.timedelta(days=1)
        best = d.timestamp() if best is None else min(best, d.timestamp())
    return best


def stop_game(pid, why):
    open(RESTART_FLAG, "w").close()
    log(f"stopping the game ({why})")
    os.kill(pid, signal.SIGTERM)


def update_ready(pid):
    """Check the manifest; download a new revision. True if one is staged."""
    m = manifest()
    st = load_state()
    if m.get("revision") == st.get("installed_revision") or st.get("rolled_back_from") == m.get("revision"):
        return False
    todo, upstream = plan(m, st)
    if not (todo or upstream):
        st["installed_revision"] = m.get("revision")
        save_state(st)
        return False
    log(f"revision {m.get('revision')} available ({len(todo)} files), downloading ...")
    stage(m, todo + upstream)
    return True


def cmd_watch(pid):
    signal.signal(signal.SIGTERM, lambda *_: sys.exit(0))
    started = time.time()
    next_check = started + min(300, UPDATE_INTERVAL) if AUTO_UPDATE else None
    daily = next_daily(started)
    if daily:
        log(f"daily restart at {DAILY_RESTART} {os.environ.get('TZ', 'UTC')} "
            f"(next {time.strftime('%Y-%m-%d %H:%M %Z', time.localtime(daily))})")
    while os.path.exists(f"/proc/{pid}"):
        now = time.time()
        if next_check and now >= next_check:
            next_check = now + UPDATE_INTERVAL
            try:
                if update_ready(pid):
                    log("downloaded; waiting for round end or an empty server")
                    if wait_for_round_end_or_empty(pid):
                        stop_game(pid, "install the update")
                    return 0
            except Exception as ex:
                log(f"WARN: update check failed ({type(ex).__name__}: {ex})")
        if daily and now >= daily:
            if now - started < DAILY_MIN_UPTIME:
                log("daily restart skipped: the game started less than 6 h ago")
            else:
                log("daily restart due, waiting for an empty server")
                if wait_for_round_end_or_empty(pid, empty_only=DAILY_RESTART_WINDOW):
                    stop_game(pid, "daily restart")
                return 0
            daily = next_daily(now)
        time.sleep(30)
    return 0


# ------------------------------------------------------------------ status / check

def cmd_status():
    st = load_state()
    try:
        avail = manifest().get("revision")
    except Exception as ex:
        avail = f"unknown ({type(ex).__name__})"
    a = udp_in()
    time.sleep(5)
    pps = (udp_in() - a) / 5
    zips = list(server_zips())
    patched = sum(1 for p in zips if os.path.exists(p + CAMERA_BACKUP))
    print(f"installed revision : {st.get('installed_revision', '?')}")
    print(f"available revision : {avail}")
    print(f"last update        : {st.get('last_apply', '-')}")
    print(f"player traffic     : {pps:.0f} UDP packets/s ({'players online' if pps >= EMPTY_PPS else 'empty'})")
    print(f"camera fix         : {'on' if CAMERA_FIX else 'off'} ({patched}/{len(zips)} server.zip patched)")
    return 0


def cmd_check():
    st = load_state()
    m = manifest()
    todo, upstream = plan(m, st)
    if todo or upstream:
        print(f"update available: revision {m.get('revision')}, {len(todo)} files")
        return 10
    print(f"up to date (revision {m.get('revision')})")
    return 0


def main(argv):
    if not argv or argv[0] in ("-h", "--help", "help"):
        print(__doc__)
        return 0
    cmd = argv[0]
    if cmd == "watch":
        if len(argv) != 3 or argv[1] != "--pid":
            print("usage: bfh-update watch --pid PID", file=sys.stderr)
            return 2
        return cmd_watch(int(argv[2]))
    fn = {"status": cmd_status, "check": cmd_check, "apply": cmd_apply,
          "cameras": cmd_cameras, "rollback": cmd_rollback, "wait-idle": cmd_wait_idle}.get(cmd)
    if not fn:
        print(f"unknown command: {cmd} (see --help)", file=sys.stderr)
        return 2
    return fn()


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
