#!/bin/sh
# Runs inside the container. YouTube changes often, so yt-dlp is renewed at every start; the server restarts itself once a day.
export PYTHONPATH=/data/lib PYTHONDONTWRITEBYTECODE=1
timeout 300 python -m pip install -q --disable-pip-version-check --no-cache-dir --root-user-action=ignore -U --target /data/lib.new yt-dlp imageio-ffmpeg websocket-client \
    && rm -rf /data/lib && mv /data/lib.new /data/lib
rm -rf /data/lib.new
[ -d /data/lib/yt_dlp ] && [ -d /data/lib/websocket ] || { echo "yt-dlp could not be downloaded, trying again"; sleep 10; exit 1; }
exec python -u /app/server.py
