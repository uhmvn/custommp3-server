"""Lists for the device: SoundCloud, the "for you" feeds, and more radio stations and TV channels."""
import hashlib
import io
import ipaddress
import itertools
import json
import random
import re
import threading
import time
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from urllib.parse import urlsplit

import google
import media

API = "https://api-v2.soundcloud.com/"
RADIO = "https://all.api.radio-browser.info/json/stations/search?hidebroken=true&order=votes&reverse=true&limit="
TV = "https://iptv-org.github.io/iptv/countries/vn.m3u"
pool = ThreadPoolExecutor(6)


class Cache:
    """Keeps answers for a while. Two devices asking at once cause one question."""

    def __init__(self):
        self.lock, self.data, self.locks = threading.Lock(), {}, {}

    def get(self, key, seconds, make, fresh=False):
        with self.lock:
            lock = self.locks.setdefault(key, threading.Lock())
        with lock:
            t, v = self.data.get(key, (0, None))
            if v is None or fresh or time.time() - t > seconds:
                v = make()
                with self.lock:
                    self.data[key] = (time.time(), v)
                    if len(self.data) > 200:
                        for k in sorted(self.data, key=lambda k: self.data[k][0])[:50]:
                            self.data.pop(k)
                            self.locks.pop(k, None)
            return v


cache = Cache()


class Accounts:
    """What the owner pasted from their own browser: used for the feeds and their own lists only, never to play."""

    def __init__(self, folder):
        self.folder = folder
        self.cookies, self.token = self.read("youtube.txt"), self.read("soundcloud.txt").strip()

    def read(self, name):
        try:
            return (self.folder / name).read_text("utf-8")
        except OSError:
            return ""

    def write(self, name, text):
        f = self.folder / name
        if text:
            f.touch(0o600)
            f.write_text(text, "utf-8")
        else:
            f.unlink(missing_ok=True)

    def add(self, text):
        """Takes a cookies.txt file. Everything that is not needed is thrown away."""
        yt, token = [], ""
        for line in text.splitlines():
            p = line.removeprefix("#HttpOnly_").split("\t")
            if len(p) != 7:
                continue
            domain = p[0].lstrip(".")
            if domain == "youtube.com" or domain.endswith(".youtube.com"):
                yt.append("\t".join(p))
            elif (domain == "soundcloud.com" or domain.endswith(".soundcloud.com")) and p[5] == "oauth_token":
                token = p[6].strip()
        found = []
        if any(line.split("\t")[5] == "LOGIN_INFO" for line in yt):
            self.cookies = "# Netscape HTTP Cookie File\n" + "\n".join(yt) + "\n"
            self.write("youtube.txt", self.cookies)
            found.append("youtube")
        if token and re.fullmatch(r"[\w.-]{8,200}", token):
            self.token = token
            self.write("soundcloud.txt", token)
            found.append("soundcloud")
        if found:
            cache.data.clear()
        return found

    def remove(self, name):
        if name == "youtube":
            self.cookies = ""
        elif name == "soundcloud":
            self.token = ""
        else:
            raise ValueError("unknown account")
        self.write(name + ".txt", "")
        cache.data.clear()

    def report(self):
        return {"youtube": bool(self.cookies), "soundcloud": bool(self.token)}


class History:
    """The last songs played, newest first: the feeds start from them when nobody is signed in."""

    def __init__(self, folder):
        self.file, self.lock = folder / "history.json", threading.Lock()
        try:
            self.data = json.loads(self.file.read_text("utf-8"))
        except (OSError, ValueError):
            self.data = {}

    def add(self, kind, vid):
        with self.lock:
            old = self.data.get(kind, [])
            if old[:1] == [vid]:
                return
            self.data[kind] = [vid] + [x for x in old if x != vid][:29]
            self.file.write_text(json.dumps(self.data), "utf-8")

    def get(self, kind):
        with self.lock:
            return list(self.data.get(kind, []))


accounts = history = youtube = None


def setup(folder):
    global accounts, history, youtube
    accounts, history = Accounts(folder), History(folder)
    youtube = google.Google(folder, cache.data.clear)


# ---- SoundCloud -------------------------------------------------------------------------------------------

_ie, _ie_lock = None, threading.Lock()


def sc(path, me=False, **query):
    """SoundCloud's own catalogue, as its website uses it."""
    global _ie
    with _ie_lock:
        if not _ie:
            ie = media.ydl().get_info_extractor("Soundcloud")
            ie.initialize()
            _ie = ie
    headers = {"Authorization": "OAuth " + accounts.token} if me and accounts.token else {}
    return _ie._call_api(API + path, None, "catalogue", query={k: str(v) for k, v in query.items()}, headers=headers)


def art(url):
    return (url or "").replace("-large.", "-t300x300.")


def track(t):
    if not t or not t.get("title") or t.get("policy") == "BLOCK":
        return None
    u = t.get("user") or {}
    return {"id": str(t["id"]), "title": t["title"], "artist": (t.get("publisher_metadata") or {}).get("artist") or u.get("username") or "",
            "duration": int((t.get("duration") or 0) / 1000), "art": art(t.get("artwork_url") or u.get("avatar_url")), "list": False}


def playlist(p):
    if not p or not str(p.get("id")).isdigit():
        return None
    u, first = p.get("user") or {}, next((t for t in p.get("tracks") or [] if t.get("artwork_url")), {})
    return {"id": str(p["id"]), "title": p.get("title") or "", "artist": f"{u.get('username') or 'SoundCloud'}, {p.get('track_count') or 0} bài", "duration": 0,
            "art": art(p.get("artwork_url") or p.get("calculated_artwork_url") or first.get("artwork_url") or u.get("avatar_url")), "list": True}


def either(e):
    e = e.get("track") or e.get("playlist") or e
    return playlist(e) if "playlist" in str(e.get("kind")) or "tracks" in e else track(e)


def clean(items, full=False):
    """No gaps, no doubles; without 30 second previews unless the whole list was asked for."""
    seen, out = set(), []
    for raw in items:
        if not full and raw.get("policy") == "SNIP":
            continue
        i = either(raw)
        if i and (i["list"], i["id"]) not in seen:
            seen.add((i["list"], i["id"]))
            out.append(i)
    return out


def sc_search(q):
    return cache.get(("sc", q), 1800, lambda: clean(sc("search/tracks", q=q, limit=40)["collection"]))


def sc_tracks(ids):
    parts = [ids[i:i + 50] for i in range(0, len(ids), 50)]
    found = {t["id"]: t for part in pool.map(lambda p: sc("tracks", ids=",".join(map(str, p))), parts) for t in part}
    return [found[i] for i in ids if i in found]


def sc_playlist(pid):
    def make():
        return clean(sc_tracks([t["id"] for t in sc("playlists/" + pid, me=True, representation="full")["tracks"]][:300]), True)
    return cache.get(("list", pid), 1800, make)


def sc_open(url):
    r = sc("resolve", url=url)
    if r.get("kind") == "user":
        return clean(sc(f"users/{r['id']}/tracks", limit=50)["collection"], True)
    return sc_playlist(str(r["id"])) if r.get("kind") == "playlist" else clean([r], True)


def sc_user(name):
    """The account number out of 'name', a pasted profile address, or the signed-in account."""
    name = urlsplit(name).path if "//" in name else name
    name = name.strip("/ @").split("/")[0]
    if not name and accounts.token:
        return cache.get("me", 86400, lambda: sc("me", me=True)["id"])
    if not name or not name.replace("-", "").replace("_", "").isalnum():
        raise ValueError("Cần tên tài khoản SoundCloud")
    return cache.get(("user", name), 86400, lambda: sc("resolve", url="https://soundcloud.com/" + name)["id"])


def sc_likes(name):
    uid = sc_user(name)
    return cache.get(("likes", uid), 300, lambda: clean(sc(f"users/{uid}/track_likes", me=True, limit=200)["collection"], True))


def sc_sets(name):
    uid = sc_user(name)

    def make():
        own, liked = pool.map(lambda p: sc(f"users/{uid}/{p}", me=True, limit=50)["collection"], ("playlists_without_albums", "playlist_likes"))
        return clean(own + liked, True)
    return cache.get(("sets", uid), 300, make)


# ---- feeds ------------------------------------------------------------------------------------------------

def quietly(f, *a):
    try:
        return f(*a) or []
    except Exception as e:  # one missing source must not empty the feed
        print("feed:", str(e)[:160], flush=True)
        return []


def weave(lists):
    """One from each list in turn."""
    return [x for row in itertools.zip_longest(*lists) for x in row if x]


def unique(items, skip=()):
    seen, out = set(skip), []
    for i in items:
        if i["id"] not in seen:
            seen.add(i["id"])
            out.append(i)
    return out


def related(vid):
    return clean(sc(f"tracks/{vid}/related", limit=30)["collection"])


def picks():
    rows = sc("mixed-selections", me=True, limit=10)["collection"]
    return weave([clean(r["items"]["collection"]) for r in rows])


def sc_feed(name):
    own = quietly(lambda: clean([e for e in sc("stream", me=True, limit=50)["collection"]])) if accounts.token else []
    played = [i for i in history.get("soundcloud")][:4]
    likes = quietly(sc_likes, name) if name or accounts.token else []
    seeds = played + [i["id"] for i in random.sample(likes[:60], min(4, len(likes)))]
    more, lists = pool.submit(lambda: weave(list(map(lambda s: quietly(related, s), seeds)))), quietly(picks)
    songs = weave([own, more.result()])
    if len(songs) < 10:
        songs += quietly(lambda: clean([c["track"] for c in sc("charts", kind="trending", genre="soundcloud:genres:all-music", limit=50)["collection"]]))
    songs, out = unique(songs, played), []
    for n, s in enumerate(songs):  # a playlist after every fourth song
        out.append(s)
        if n % 4 == 3 and lists:
            out.append(lists.pop(0))
    return out


def yt_flat(url, n, cookies=False):
    o = {"extract_flat": True, "noplaylist": False, "playlistend": n}
    if cookies:
        o["cookiefile"] = io.StringIO(accounts.cookies)
    with media.ydl(**o) as y:
        r = y.extract_info(url, download=False)
        return [{"id": e["id"], "title": e.get("title") or "", "artist": e.get("uploader") or e.get("channel") or "", "duration": int(e.get("duration") or 0)}
                for e in r.get("entries") or [] if e and len(e.get("id") or "") == 11 and e.get("title")]


def yt_account():
    r = youtube.report()
    return {"state": "ok", "name": "Tài khoản từ cookies.txt", "error": ""} if r["state"] != "ok" and accounts.cookies else r


def yt_logout():
    youtube.logout()
    accounts.remove("youtube")


def yt_mine(what, pid=""):
    """likes, subs, playlists of the account, or one playlist."""
    def make():
        if youtube.signed_in():
            return {"likes": lambda: youtube.playlist("LL"), "subs": youtube.subscriptions, "playlists": youtube.playlists, "playlist": lambda: youtube.playlist(pid)}[what]()
        if not accounts.cookies and what != "playlist":
            raise ValueError("Hãy đăng nhập YouTube trước")
        if what == "playlists":
            with media.ydl(extract_flat=True, noplaylist=False, playlistend=100, cookiefile=io.StringIO(accounts.cookies)) as y:
                rows = y.extract_info("https://www.youtube.com/feed/playlists", download=False).get("entries") or []
                return [{"id": e["id"], "title": e.get("title") or "", "artist": "", "duration": 0, "list": True} for e in rows if e and e.get("id")]
        url = {"likes": "https://www.youtube.com/playlist?list=LL", "subs": ":ytsubs"}.get(what) or "https://www.youtube.com/playlist?list=" + pid
        return yt_flat(url, 300 if what != "subs" else 100, bool(accounts.cookies))
    return cache.get(("yt", what, pid), 600, make)


def yt_mix(vid):
    return quietly(yt_flat, f"https://www.youtube.com/watch?v={vid}&list=RD{vid}", 50)


def yt_feed():
    if accounts.cookies:
        own = quietly(yt_flat, ":ytrec", 100, True)
        if own:
            return unique(own)
    played = history.get("youtube")
    if youtube.signed_in():
        subs, likes = pool.map(lambda w: quietly(yt_mine, w), ("subs", "likes"))
        seeds = played[:2] + [i["id"] for i in random.sample(likes[:60], min(3, len(likes)))]
        items = unique(weave([subs, weave(list(map(yt_mix, seeds)))]), played[:10])
        if items:
            return items
    if played:
        mixes = pool.map(yt_mix, played[:4])
    else:
        year = time.strftime("%Y")
        mixes = pool.map(lambda q: quietly(media.yt_search, q, 30), ("nhạc trẻ hay nhất " + year, "official music video vpop " + year, "chương trình giải trí việt nam " + year))
    return unique(weave(list(mixes)), played[:10])


def feed(kind, name, page, fresh):
    items = cache.get(("feed", kind, name), 1200, yt_feed if kind == "youtube" else lambda: sc_feed(name), fresh)
    if not items:
        cache.data.pop(("feed", kind, name), None)
    return items[page * 20:page * 20 + 20]


# ---- more stations and channels ---------------------------------------------------------------------------

def fetch(url, limit=8 << 20):
    r = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0 custommp3-server"})
    with urllib.request.urlopen(r, timeout=15) as f:
        return f.read(limit)


def public(url):
    """An address on the internet, not one inside the home."""
    u = urlsplit(url)
    if u.scheme not in ("http", "https") or not u.hostname or "." not in u.hostname:
        return False
    try:
        return ipaddress.ip_address(u.hostname).is_global
    except ValueError:
        return not u.hostname.endswith((".local", ".lan", ".home", ".internal"))


def more_radio():
    def make():
        rows = [json.loads(fetch(RADIO + q)) for q in ("150&countrycode=VN", "80")]
        out, seen = [], set()
        for s in rows[0] + rows[1]:
            name, url = " ".join(s["name"].split())[:60], s.get("url_resolved") or s["url"]
            if name and url not in seen and s.get("codec") in ("MP3", "AAC", "AAC+") and public(url) and "|" not in name:
                seen.add(url)
                out.append({"id": url, "title": name, "artist": s.get("country") or "", "duration": 0, "url": url})
        return out
    return cache.get("radio", 86400, make)


def more_tv():
    def make():
        out, name = [], ""
        for line in fetch(TV).decode("utf-8", "replace").splitlines():
            line = line.strip()
            if line.startswith("#EXTINF"):
                name = line.rsplit(",", 1)[-1].strip()
            elif line and not line.startswith("#"):
                if name and "Geo-blocked" not in name and public(line):
                    out.append({"id": "m" + hashlib.sha1(line.encode()).hexdigest()[:12], "title": re.sub(r"\s*[\[(].*", "", name)[:60], "artist": "", "duration": 0, "url": line})
                name = ""
        return out
    return cache.get("tv", 86400, make)
