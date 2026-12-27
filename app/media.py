"""Finds YouTube, SoundCloud and TV and converts them to what the device can play."""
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


def sc_items(url):
    """Public SoundCloud tracks and playlists. Nobody is signed in here."""
    with ydl(extract_flat=True, playlistend=50) as y:
        r = y.extract_info(url, download=False)
    items = []
    for e in (list(r["entries"]) if "entries" in r else [r]):
        page = e.get("webpage_url") or e.get("url") or ""
        path = urlsplit(page).path.strip("/").split("/")
        if not e or not str(e.get("id") or "").isdigit():
            continue
        words = path[-1].replace("-", " ").capitalize()  # playlists come without titles
        art = next((t["url"] for t in e.get("thumbnails") or [] if t.get("id") == "t300x300"), "")
        items.append({"id": str(e["id"]), "title": e.get("title") or words, "artist": e.get("uploader") or path[0].replace("-", " "),
                      "duration": int(e.get("duration") or 0), "art": art, "list": "/sets/" in page})
    return items


def sc_name(s):
    """The account name out of 'name' or a pasted profile address."""
    s = urlsplit(s).path if "//" in s else s
    s = s.strip("/ @").split("/")[0]
    if not s or not s.replace("-", "").replace("_", "").isalnum():
        raise ValueError("bad account name")
    return s


def media(url, fmt):
    """Direct addresses and headers for ffmpeg."""
    with ydl(format=fmt) as y:
        r = y.extract_info(url, download=False)
    parts = r.get("requested_formats") or [r]
    return [(p["url"], p.get("http_headers") or {}) for p in parts], bool(r.get("is_live"))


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
