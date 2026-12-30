"""The owner's karaoke list: YouTube videos whose words are shown in time with the music on the device."""
import json
import re
import threading
import time
import urllib.error
import urllib.parse

import catalog
import media
import songs

MOST = 200
CUT = re.compile(r"karaoke|lyrics?\b|beat\b.*|instrumental.*|(?:hạ |tăng )?ton[eg]?\b.*|nhạc sống.*|original\b.*|version|full hd.*|\bhd\b|\b4k\b|official.*|có bè.*|dễ hát.*", re.I)


def youtube_id(v):
    return re.fullmatch(r"[\w-]{11}", v, re.A) is not None


def names(title):
    """'[KARAOKE] Song - Singer | Tone Nam' becomes [Song, Singer]: what is left without the usual words around it."""
    out = []
    for p in re.split(r"\s+[-–—]+\s+|[|()\[\]{}「」『』【】/:✘•~]", title):
        p = " ".join(CUT.sub(" ", p).split()).strip(" -–—_.,")
        if songs.fold(p) and songs.fold(p) not in map(songs.fold, out):
            out.append(p)
    return out


def pick(rows, title, seconds):
    """The words that belong to this video: the song's name stands in its title, the length is close."""
    whole, best = f" {songs.fold(title)} ", None
    for r in rows:
        name = songs.fold(re.split(r"[(\[]| - |feat", r.get("trackName") or "")[0])
        singer = set(songs.fold(r.get("artistName")).split())
        known = len(singer & set(whole.split())) / max(1, len(singer))
        if not name or not r.get("syncedLyrics") or f" {name} " not in whole or (len(name.split()) < 2 and known < .5):
            continue
        gap = abs((r.get("duration") or 0) - seconds) if seconds else 0
        s = 8 * len(name.split()) + 25 * known - min(40, gap)
        if best is None or s > best[0]:
            best = s, r, gap
    return best and (best[1], best[2])


_turn, _last = threading.Lock(), 0.0


def ask(q):
    """One question at a time with a pause between: the lyrics site is free and turns busy callers away."""
    global _last
    with _turn:
        for n in range(4):
            time.sleep(max(0, _last + 1.5 - time.monotonic()))
            try:
                return json.loads(catalog.fetch(songs.LYRICS + urllib.parse.urlencode({"q": q})))
            except urllib.error.HTTPError as e:
                if e.code != 429 or n == 3:
                    raise
                wait = e.headers.get("Retry-After") or ""
                time.sleep(min(60, int(wait)) if wait.isdigit() else 5 * (n + 1))
            finally:
                _last = time.monotonic()


def find(title, seconds):
    n = names(title)
    rows = []
    for q in dict.fromkeys([" ".join(n[:2]), *n[:2]]):
        if q:
            rows += ask(q)
            got = pick(rows, title, seconds)
            if got and got[1] <= 3:
                break
    got = pick(rows, title, seconds)
    if not got:
        return [], "", False
    r, gap = got
    return songs.lines(r["syncedLyrics"]), f"{r['trackName']} - {r['artistName']}", gap > 3


class Book:
    def __init__(self, folder):
        self.file, self.lock = folder / "karaoke.json", threading.RLock()
        try:
            self.items = json.loads(self.file.read_text("utf-8"))
        except (OSError, ValueError):
            self.items = []
        self.wake = threading.Event()
        threading.Thread(target=self.work, daemon=True).start()

    def work(self):
        """Looks for the words of new songs, one after the other."""
        while True:
            self.wake.clear()
            i = next((i for i in list(self.items) if i["lines"] is None), None)
            if not i:
                self.wake.wait()
                continue
            try:
                lines, source, rough = find(i["title"], i["duration"])
            except Exception as e:
                print("karaoke:", str(e)[:160], flush=True)
                self.wake.wait(120)  # the site or the internet is away: later again
                continue
            with self.lock:
                if i["lines"] is None:  # unless the owner has added some meanwhile
                    i.update(lines=lines, source=source, rough=rough)
                    self.save()

    def save(self):
        new = self.file.with_suffix(".new")
        new.write_text(json.dumps(self.items, ensure_ascii=False), "utf-8")
        new.replace(self.file)

    def get(self, vid):
        return next((i for i in self.items if i["id"] == vid), None)

    def add(self, text):
        """Addresses of videos or playlists. Songs that are there already stay as they are."""
        found, bad = [], []
        for url in re.findall(r"https?://[^\s,;]+", text)[:50]:
            u = urllib.parse.urlsplit(url)
            host, q = (u.hostname or "").removeprefix("www.").removeprefix("m.").removeprefix("music."), urllib.parse.parse_qs(u.query)
            pid = q.get("list", [""])[0]
            try:
                if host not in ("youtube.com", "youtu.be"):
                    raise ValueError
                if u.path == "/playlist" and re.fullmatch(r"[\w-]{2,64}", pid, re.A):
                    got = catalog.yt_flat("https://www.youtube.com/playlist?list=" + pid, 100)
                else:
                    vid = q.get("v", [""])[0] or u.path.rstrip("/").rsplit("/", 1)[-1]
                    got = media.yt_search("https://www.youtube.com/watch?v=" + vid) if youtube_id(vid) else []
                if not got:
                    raise ValueError
                found += got
            except Exception:  # said on the page; the other links still count
                bad.append(url[:200])
        return self.put(found), bad

    def put(self, found):
        with self.lock:
            new = catalog.unique(found, [i["id"] for i in self.items])[:max(0, MOST - len(self.items))]
            self.items = [{**i, "lines": None, "source": "", "rough": False, "shift": 0} for i in new] + self.items
            self.save()
        self.wake.set()
        return len(new)

    def change(self, vid, **what):
        with self.lock:
            i = self.get(vid)
            if not i:
                raise ValueError("Bài này không có trong danh sách")
            i.update(what)
            self.save()

    def remove(self, vid):
        with self.lock:
            self.items = [i for i in self.items if i["id"] != vid]
            self.save()

    def words(self, vid, text):
        """The owner's own words for a song: an .lrc text, or 'song - singer' to look for."""
        lines = songs.lines(text)
        if lines:
            return self.change(vid, lines=lines, source="Lời tự thêm", rough=False, shift=0)
        i = self.get(vid)
        if not i or "\n" in text.strip():
            raise ValueError("Lời cần có giờ, dạng [00:12.50]câu hát")
        lines, source, rough = find(text.strip()[:120], i["duration"])
        if not lines:
            raise ValueError("Không tìm được lời có giờ cho tên này")
        self.change(vid, lines=lines, source=source, rough=rough, shift=0)

    def list(self):
        with self.lock:
            return [{**{k: i[k] for k in ("id", "title", "artist", "duration", "source", "rough", "shift")}, "count": -1 if i["lines"] is None else len(i["lines"])} for i in self.items]

    def lyrics(self, vid, title, seconds):
        """For the device. A song that was only searched for gets its words here too, without being kept."""
        i = self.get(vid)
        if i:
            return {"title": i["title"], "artist": i["artist"], "lines": i["lines"] or [], "shift": i["shift"], "pending": i["lines"] is None}
        lines, _, _ = catalog.cache.get(("karaoke", vid), 86400, lambda: find(title, seconds))
        return {"title": title, "artist": "", "lines": lines, "shift": 0}
