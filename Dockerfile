# Battlefield Heroes (Phoenix Heroes) dedicated server under Wine.
#
# The dedicated server is the regular BFHeroes.exe started with "+dedicated 1":
# a 32-bit Windows program that runs headless. 32-bit Wine is enough - no X server,
# no winetricks, no extra runtimes (the game folder ships its own DLLs).
FROM debian:13-slim

ENV DEBIAN_FRONTEND=noninteractive \
    WINEDEBUG=-all \
    WINEPREFIX=/data/wineprefix \
    WINEARCH=win32 \
    WINEDLLOVERRIDES="mscoree,mshtml=" \
    HOME=/tmp \
    XDG_CACHE_HOME=/tmp/.cache \
    XDG_RUNTIME_DIR=/tmp/xdg-runtime \
    PYTHONDONTWRITEBYTECODE=1

RUN dpkg --add-architecture i386 && \
    apt-get update && \
    apt-get install -y --no-install-recommends \
        wine wine32:i386 python3 ca-certificates tini procps tzdata && \
    apt-get clean && rm -rf /var/lib/apt/lists/*

# Wine takes the time zone from /etc/localtime, not from TZ. The root filesystem is
# read-only at runtime, so /etc/localtime points into /tmp and the entrypoint links it to
# the zone in TZ on every start.
RUN ln -sf /tmp/localtime /etc/localtime

# Unprivileged user; the game folder (bind mount) must belong to this UID.
RUN useradd -m -u 10001 -s /usr/sbin/nologin bfh && \
    mkdir -p /data /game && chown bfh:bfh /data /game

COPY --chmod=0755 entrypoint.sh /usr/local/bin/entrypoint.sh
COPY --chmod=0755 bfh-update.py /usr/local/bin/bfh-update
COPY --chmod=0644 patches/patch_ea_exe.py /usr/local/bin/patch_ea_exe.py

USER bfh
WORKDIR /game

ENTRYPOINT ["/usr/bin/tini", "--", "/usr/local/bin/entrypoint.sh"]
