"""Finds YouTube videos and converts sound, video and pictures to what the device can play."""
import threading
import time
from urllib.parse import urlsplit

import imageio_ffmpeg
import yt_dlp

FFMPEG = imageio_ffmpeg.get_ffmpeg_exe()
FPS = 15
SMALL = "bv*[height<=360]+ba/b[height<=360]/b"


def ydl(**opts):
    return yt_dlp.YoutubeDL({"quiet": True, "no_warnings": True, "noplaylist": True, "socket_timeout": 15,
                              "extractor_args": {"youtube": {"lang": ["vi"]}}, **opts})


def yt_search(q, n=20):
    if q.startswith(("http://", "https://")):
        if (urlsplit(q).hostname or "").removeprefix("www.").removeprefix("m.").removeprefix("music.") not in ("youtube.com", "youtu.be"):
            return []
    else:
        q = f"ytsearch{n}:{q}"
    with ydl(extract_flat=True) as y:
        r = y.extract_info(q, download=False)
    found = r.get("entries") if r.get("entries") is not None else [r]
    return [{"id": e["id"], "title": e.get("title") or "", "artist": e.get("uploader") or e.get("channel") or "",
             "duration": int(e.get("duration") or 0)} for e in found if e and len(e.get("id") or "") == 11][:n]


_found = {}  # (page, format): (time, result). Looking an address up takes a second or more; it stays valid for hours.
_busy = {}


def media(url, fmt, fresh=False):
    """Direct addresses and headers for ffmpeg."""
    k = (url, fmt)
    lock = _busy.setdefault(k, threading.Lock())
    with lock:  # a second request for the same song waits for the first answer
        t, r = _found.get(k, (0, None))
        if r and not fresh and time.time() - t < 3600:
            return r
        with ydl(format=fmt) as y:
            i = y.extract_info(url, download=False)
        parts = i.get("requested_formats") or [i]
        r = [(p["url"], p.get("http_headers") or {}) for p in parts], bool(i.get("is_live"))
        _found[k] = (time.time(), r)
        if len(_found) > 300:
            for old in sorted(_found, key=lambda x: _found[x][0])[:100]:
                _found.pop(old, None)
                _busy.pop(old, None)
        return r


def inputs(parts, start):
    a = []
    for url, headers in parts:
        if start:
            a += ["-ss", str(start)]
        if headers:
            a += ["-headers", "".join(f"{k}: {v}\r\n" for k, v in headers.items())]
        a += ["-reconnect", "1", "-reconnect_streamed", "1", "-reconnect_delay_max", "5", "-i", url]
    return a


def video_args(parts, start=0):
    # 320x240 MJPEG with 16-bit PCM in AVI is what the device decodes.
    vf = f"fps={FPS},scale=320:240:force_original_aspect_ratio=decrease,pad=320:240:(ow-iw)/2:(oh-ih)/2,setsar=1"
    return [*inputs(parts, start), "-map", "0:v:0", "-map", f"{len(parts) - 1}:a:0?", "-vf", vf, "-c:v", "mjpeg", "-pix_fmt", "yuvj420p",
            "-q:v", "6", "-c:a", "pcm_s16le", "-ar", "44100", "-ac", "2", "-f", "avi", "pipe:1"]


def audio_args(parts, start=0):
    return [*inputs(parts, start), "-vn", "-c:a", "libmp3lame", "-b:a", "256k", "-ar", "44100", "-ac", "2", "-f", "mp3", "pipe:1"]


def picture_args(w, h):
    vf = f"scale={w}:{h}:force_original_aspect_ratio=increase,crop={w}:{h},setsar=1"
    return ["-i", "pipe:0", "-frames:v", "1", "-vf", vf, "-c:v", "mjpeg", "-pix_fmt", "yuvj420p", "-q:v", "4", "-f", "mjpeg", "pipe:1"]
