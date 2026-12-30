"""Songs from a Spotify or SoundCloud link, one tagged MP3 at a time, and lyrics that follow the music.

Spotify's own sound is protected and is never touched: only the public names are read, and the same song is looked for on YouTube.
"""
import json
import re
import unicodedata
import urllib.parse
import urllib.request

import catalog
import media

SPOTIFY = "https://open.spotify.com"
LYRICS = "https://lrclib.net/api/search?"
NOISE = re.compile(r"official|lyric|video|audio|visuali[sz]er|\bmv\b|m/v|\bhd\b|\b4k\b|prod|explicit|remaster|karaoke|vietsub|teaser|free ?(?:dl|download)|out now", re.I)
OTHER = ("live", "cover", "karaoke", "remix", "sped", "slowed", "nightcore", "instrumental", "beat", "8d", "reverb", "lofi", "acoustic", "mashup", "reaction", "teaser", "1 hour", "loop")


def fold(s):
    s = unicodedata.normalize("NFD", (s or "").lower().replace("đ", "d"))
    return " ".join(re.sub(r"[^\w]+", " ", "".join(c for c in s if not unicodedata.combining(c))).split())


def tidy(title, artist=""):
    """('Artist - Song (Official MV) | label', 'uploader') becomes (song, artist)."""
    t = re.sub(r"[\[({]([^\])}]*)[\])}]", lambda m: "" if NOISE.search(m[1]) else m[0], title)
    t = re.sub(r"#\S+", "", t.split("|")[0].split("//")[0])
    left, dash, right = re.sub(r"\s+[–—]\s+", " - ", t).partition(" - ")
    if dash and right.strip() and not NOISE.fullmatch(right.strip()):
        a, b = left.strip(), right.strip()
        return (a, b) if fold(b) and fold(b) == fold(artist) else (b, a)
    return " ".join(t.split()) or title, artist


# ---- links ------------------------------------------------------------------------------------------------

def follow(url, hosts):
    """Where a short link leads, as long as it stays on these sites."""
    class Stay(urllib.request.HTTPRedirectHandler):
        def redirect_request(self, req, fp, code, msg, headers, new):
            h = urllib.parse.urlsplit(new).hostname or ""
            if not any(h == x or h.endswith("." + x) for x in hosts):
                raise ValueError("Link này dẫn sang trang khác")
            return super().redirect_request(req, fp, code, msg, headers, new)
    r = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
    with urllib.request.build_opener(Stay).open(r, timeout=15) as f:
        return f.geturl(), f.read(300_000).decode("utf-8", "replace")


def spotify(kind, sid):
    page = catalog.fetch(f"{SPOTIFY}/embed/{kind}/{sid}").decode("utf-8", "replace")
    m = re.search(r'<script id="__NEXT_DATA__"[^>]*>(.*?)</script>', page, re.S)
    try:
        e = json.loads(m[1])["props"]["pageProps"]["state"]["data"]["entity"]
    except (TypeError, KeyError, ValueError):
        raise ValueError("Không mở được link Spotify này. Playlist phải để công khai.") from None
    pictures = (e.get("visualIdentity") or {}).get("image") or (e.get("coverArt") or {}).get("sources") or []
    pictures = sorted(pictures, key=lambda p: abs((p.get("maxWidth") or p.get("width") or 300) - 300))
    art = pictures[0]["url"] if pictures else ""
    name = e.get("title") or e.get("name") or "Spotify"
    rows = e.get("trackList") or ([{"uri": "spotify:track:" + sid, "title": name, "subtitle": ", ".join(a["name"] for a in e.get("artists") or []), "duration": e.get("duration")}] if kind == "track" else [])
    items = [{"kind": "match", "id": t["uri"].rsplit(":", 1)[-1], "title": t["title"], "artist": (t.get("subtitle") or "").replace("\xa0", " "),
              "duration": int((t.get("duration") or 0) / 1000), "art": t["uri"], "list": False} for t in rows if t.get("title")]
    return {"title": name, "site": "Spotify", "art": art, "list": kind != "track", "items": items}


def spotify_art(uri):
    """The song's own cover; the list of a playlist does not hold them."""
    if not re.fullmatch(r"spotify:track:[A-Za-z0-9]+", uri):
        raise ValueError("bad address")
    return catalog.cache.get(("art", uri), 86400, lambda: json.loads(catalog.fetch(f"{SPOTIFY}/oembed?url={uri}"))["thumbnail_url"])


def soundcloud(url):
    r = catalog.sc("resolve", url=url)
    kind = r.get("kind")
    if kind == "user":
        raw, name = catalog.sc(f"users/{r['id']}/tracks", limit=100)["collection"], r.get("username")
    elif kind == "playlist":
        raw, name = catalog.sc_tracks([t["id"] for t in r.get("tracks") or []][:500]), r.get("title")
    elif kind == "track":
        raw, name = [r], r.get("title")
    else:
        raise ValueError("Link SoundCloud này không phải bài hát hay playlist")
    items = []
    for t in raw:
        i = catalog.track(t)
        if i:  # where SoundCloud gives only 30 seconds, the song is looked for by its name
            items.append({**i, "kind": "match" if t.get("policy") == "SNIP" else "soundcloud", "duration": int((t.get("full_duration") or t.get("duration") or 0) / 1000)})
    p = catalog.playlist(r) if kind == "playlist" else None
    return {"title": name or "SoundCloud", "site": "SoundCloud", "art": (p or {}).get("art") or (items[0]["art"] if items else ""), "list": kind != "track", "items": items}


def opened(url):
    def make():
        u, link = urllib.parse.urlsplit(url), url
        host = (u.hostname or "").removeprefix("www.").removeprefix("m.")
        if host in ("spotify.link", "spotify.app.link"):
            link, page = follow(url, ("spotify.link", "app.link", "spotify.com"))
            if "open.spotify.com" not in link:
                m = re.search(r"https://open\.spotify\.com/[^\s\"'<>\\]+", page)
                link = m[0] if m else link
            host = "open.spotify.com"
        if host == "on.soundcloud.com":
            link, _ = follow(url, ("soundcloud.com",))
            host = "soundcloud.com"
        m = re.fullmatch(r"spotify:(track|album|playlist|artist):([A-Za-z0-9]+)", link)
        if host == "open.spotify.com":
            m = re.search(r"/(track|album|playlist|artist)/([A-Za-z0-9]+)", urllib.parse.urlsplit(link).path)
        if m:
            r = spotify(*m.groups())
        elif host == "soundcloud.com":
            r = soundcloud(link.split("?")[0])
        else:
            raise ValueError("Chỉ nhận link Spotify và SoundCloud")
        if not r["items"]:
            raise ValueError("Link này không có bài nào phát được")
        return r
    return catalog.cache.get(("link", url), 900, make)


# ---- the same song on YouTube -----------------------------------------------------------------------------

def score(want, seconds, found):
    title, artist = map(fold, want)
    name, owner = fold(found["title"]), fold(found["artist"])
    words = set(title.split())
    hit = len(words & set((name + " " + owner).split())) / max(1, len(words))
    singers = set(artist.split())
    s = hit * 50 + 20 * len(singers & set((name + " " + owner).split())) / max(1, len(singers))
    if seconds and found["duration"]:
        gap = abs(found["duration"] - seconds)
        s -= min(60, gap * 1.5 if gap > 3 else 0)
    s -= 25 * sum(1 for w in OTHER if re.search(rf"\b{w}\b", name) and not re.search(rf"\b{w}\b", title))
    if owner.endswith("topic") or "official audio" in name:
        s += 8
    return s


def match(title, artist, seconds):
    want = tidy(title, artist) if not artist else (title, artist)

    def make():
        q = f"{want[1].split(',')[0]} {want[0]}".strip()
        found = catalog.unique(media.yt_search(q + " audio", 8) + media.yt_search(q, 8))
        best = max(found, key=lambda f: score(want, seconds, f), default=None)
        if not best or score(want, seconds, best) < 25:
            raise ValueError("Không tìm thấy bản khớp với bài này")
        return best["id"]
    return catalog.cache.get(("match", fold(" ".join(want)), seconds), 6 * 3600, make)


def source(kind, vid, title, artist, seconds):
    """(page for yt-dlp, format)"""
    if kind == "soundcloud":
        if not (vid.isascii() and vid.isdigit()):
            raise ValueError("Mã bài không đúng")
        return "https://api.soundcloud.com/tracks/" + vid, "ba/b"
    if not title:
        raise ValueError("Thiếu tên bài")
    return "https://www.youtube.com/watch?v=" + match(title, artist, seconds), "ba/b"


def tag(title, artist="", album="", cover=b""):
    """ID3v2.3 with a JPEG cover, to stand before the sound."""
    def frame(name, data):
        return name + len(data).to_bytes(4, "big") + b"\0\0" + data
    body = b"".join(frame(n, b"\1" + v.encode("utf-16")) for n, v in ((b"TIT2", title), (b"TPE1", artist), (b"TALB", album)) if v)
    if cover:
        body += frame(b"APIC", b"\0image/jpeg\0\3\0" + cover)
    n = len(body)
    return b"ID3\3\0\0" + bytes([n >> 21 & 127, n >> 14 & 127, n >> 7 & 127, n & 127]) + body


def file_args(parts):
    return [*media.inputs(parts, 0), "-map", "0:a:0", "-map_metadata", "-1", "-c:a", "libmp3lame", "-b:a", "192k", "-ar", "44100", "-ac", "2",
            "-id3v2_version", "0", "-write_id3v1", "0", "-write_xing", "0", "-f", "mp3", "pipe:1"]


# ---- lyrics -----------------------------------------------------------------------------------------------

def lines(lrc):
    out = []
    for row in lrc.splitlines():
        stamps = re.findall(r"\[(\d+):(\d+(?:\.\d+)?)\]", row)
        text = re.sub(r"<[\d:.]+>", "", re.sub(r"\[[^\]]*\]", "", row)).strip()
        out += [[int((int(m) * 60 + float(s)) * 1000), text] for m, s in stamps]
    return sorted(out)


def lyrics(title, artist, seconds):
    name, singer = tidy(title, artist)

    def make():
        asked = [{"track_name": name, "artist_name": singer.split(",")[0]}, {"q": f"{name} {singer.split(',')[0]}"}, {"q": name}]
        for q in asked:
            rows = json.loads(catalog.fetch(LYRICS + urllib.parse.urlencode(q)))
            near = [r for r in rows if fold(name) in fold(r.get("trackName")) or fold(r.get("trackName")) in fold(name)]
            near = [r for r in near if fold(r.get("trackName")) and r.get("syncedLyrics") and (not seconds or abs((r.get("duration") or 0) - seconds) <= 8)]
            if "artist_name" not in q and len(fold(name).split()) < 3 and singer:  # a short name alone says little
                near = [r for r in near if set(fold(r.get("artistName")).split()) & set(fold(singer).split())]
            if near:
                best = min(near, key=lambda r: abs((r.get("duration") or 0) - seconds))
                return {"title": best["trackName"], "artist": best["artistName"], "lines": lines(best["syncedLyrics"])}
        return {"title": name, "artist": singer, "lines": []}
    return catalog.cache.get(("lyrics", fold(name), fold(singer), seconds // 5), 86400, make)
