"""Starts the server and plays the device's part, without the internet: python test/test_server.py"""
import json, os, subprocess, sys, tempfile, threading, time, urllib.error, urllib.parse, urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "app"))
import karaoke, link, songs

CODE, PORT = "0123456789", 18765
KEY = link.derive(CODE)
fails = []


def check(n, ok, i=""):
    print("PASS" if ok else "FAIL", n, i, flush=True)
    if not ok:
        fails.append(n)


def ask(path, body=None, headers=None):
    r = urllib.request.Request(f"http://127.0.0.1:{PORT}{path}", None if body is None else json.dumps(body).encode(), headers or {})
    try:
        with urllib.request.urlopen(r, timeout=20) as f:
            b = f.read()
            return f.status, json.loads(b) if "json" in f.headers["Content-Type"] else b, f.headers
    except urllib.error.HTTPError as e:
        return e.code, json.loads(e.read()), e.headers


class FakeGoogle(BaseHTTPRequestHandler):
    """Google's sign-in and YouTube's lists: approved at the third question."""
    asked, revoked = 0, False

    def log_message(self, *a): pass

    def answer(self, j, code=200):
        b = json.dumps(j).encode()
        self.send_response(code); self.send_header("Content-Length", str(len(b))); self.end_headers(); self.wfile.write(b)

    def do_POST(self):
        f = dict(urllib.parse.parse_qsl(self.rfile.read(int(self.headers["Content-Length"])).decode()))
        if self.path == "/device/code":
            return self.answer({"device_code": "dev", "user_code": "ABCD-EFGH", "verification_url": "https://www.google.com/device", "expires_in": 60, "interval": 1})
        if self.path == "/revoke":
            FakeGoogle.revoked = True
            return self.answer({})
        if f.get("refresh_token"):
            return self.answer({"access_token": "at", "expires_in": 3600})
        FakeGoogle.asked += 1
        self.answer({"error": "authorization_pending"}, 428) if FakeGoogle.asked < 3 else self.answer({"access_token": "at", "refresh_token": "google-secret", "expires_in": 3600})

    def do_GET(self):
        u = urllib.parse.urlsplit(self.path); q = dict(urllib.parse.parse_qsl(u.query))
        if self.headers["Authorization"] != "Bearer at":
            return self.answer({}, 401)
        video = lambda i, day, owner="Kênh": {"snippet": {"title": f"Video {i}", "publishedAt": f"2026-12-{day:02}T00:00:00Z", "resourceId": {"videoId": f"video{i:06}"}, **({"videoOwnerChannelTitle": owner} if owner else {})}}
        self.answer({"items": {"/channels": lambda: [{"snippet": {"title": "Kênh của tôi"}}],
                               "/playlists": lambda: [{"id": "PL123", "snippet": {"title": "Nhạc tối"}, "contentDetails": {"itemCount": 2}}],
                               "/subscriptions": lambda: [{"snippet": {"resourceId": {"channelId": "UCaaa"}}}, {"snippet": {"resourceId": {"channelId": "UCbbb"}}}],
                               "/playlistItems": lambda: {"UUaaa": [video(1, 5)], "UUbbb": [video(2, 9)]}.get(q["playlistId"], [video(3, 1), video(4, 1, ""), video(5, 1)]),
                               "/videos": lambda: [{"id": i, "contentDetails": {"duration": "PT1H2M3S"}} for i in q["id"].split(",")]}[u.path]()})


google = ThreadingHTTPServer(("127.0.0.1", PORT + 7), FakeGoogle)
threading.Thread(target=google.serve_forever, daemon=True).start()
d = tempfile.TemporaryDirectory()
(Path(d.name) / "code").write_text(CODE)
(Path(d.name) / "channels.json").write_text((ROOT / "app/channels.json").read_text("utf-8"), "utf-8")
p = subprocess.Popen([sys.executable, "-X", "utf8", str(ROOT / "app/server.py")], env={**os.environ, "DATA": d.name, "PORT": str(PORT), "HOST": "127.0.0.1", "BROWSER": "http://127.0.0.1:9", "GOOGLE_OAUTH": f"http://127.0.0.1:{PORT + 7}", "GOOGLE_API": f"http://127.0.0.1:{PORT + 7}"})
try:
    for _ in range(60):
        try:
            h = ask("/health")
            break
        except OSError:
            time.sleep(.5)
    check("health", h[1]["name"] == "custommp3-server" and h[1]["device"] is False)
    n = os.urandom(16)
    check("found with the code", link.find(KEY, n, "127.0.0.1") == ("127.0.0.1", PORT))
    check("silent with another code", link.find(link.derive("1111111111"), n, "127.0.0.1", 1) is None)
    check("page", b"Server CustomMP3" in ask("/")[1])
    check("status needs a login", ask("/status")[0] == 401)
    check("device needs a login", ask("/device", {})[0] == 401 and ask("/tv/list")[0] == 401)
    OUT = {"X-Forwarded-For": "203.0.113.9"}
    send = lambda p, b, h: ask(p, b, h)[:2]
    away = lambda p, b, h: ask(p, b, {**h, **OUT})[:2]
    dev = link.Client(send, KEY)
    nonce = os.urandom(16)
    check("login with the code", dev.login(nonce) == 200 and len(dev.long) == 32)
    check("copied login refused", link.Client(send, KEY).login(nonce) == 403)
    call = lambda c, p, body=None, extra=None: ask(p, body, {**c.sign("GET" if body is None else "POST", p, b"" if body is None else json.dumps(body).encode()), **(extra or {})})
    h = dev.sign("GET", "/tv/list")
    check("a signature works once", ask("/tv/list", None, h)[0] == 200 and ask("/tv/list", None, h)[0] == 401)
    check("a signature fits one request", ask("/yt/search?q=a", None, dev.sign("GET", "/tv/list"))[0] == 401)
    check("the code is refused from outside", link.Client(away, KEY).login() == 403)
    far = link.Client(away, dev.long, "key")
    check("login from outside with the long key", far.login() == 200 and call(far, "/tv/list", None, OUT)[0] == 200)
    check("nothing else is shown outside", all(ask(p, None, OUT)[0] == 401 for p in ("/", "/health", "/status")) and ask("/login", {"code": CODE}, OUT)[0] == 404 and ask("/settings", {}, OUT)[0] == 404)
    check("device state", call(dev, "/device", {"name": "Máy thử", "version": "1.5.0", "rssi": -50, "now": {"kind": "youtube", "title": "Bài thử", "artist": "Ca sĩ", "paused": False}})[1].get("ok"))
    check("device online", ask("/health")[1]["device"] is True)
    check("bad state refused", call(dev, "/device", [1])[0] == 400)
    check("wrong code", ask("/login", {"code": "9999999999"})[0] == 403)
    s, r, h = ask("/login", {"code": "0123 456 789"})
    check("right code", r.get("ok") and "HttpOnly" in h["Set-Cookie"])
    c = {"Cookie": h["Set-Cookie"].split(";")[0]}
    r = ask("/status", None, c)[1]
    check("status", r["device"]["name"] == "Máy thử" and r["online"] and r["today"][1] > 100 and CODE not in json.dumps(r) and KEY.hex() not in json.dumps(r) and dev.long.hex() not in json.dumps(r))
    check("settings need a login", ask("/settings", {"mode": "off"})[0] == 401)
    check("bad address refused", all(ask("/settings", {"mode": "url", "url": u}, c)[0] == 400 for u in ("ftp://a", "http://a/b", "http://u:p@a", "x")))
    check("outside address saved", ask("/settings", {"mode": "url", "url": "https://music.example.com/"}, c)[1]["address"] == "https://music.example.com")
    check("the device must ask again", call(dev, "/tv/list")[0] == 401 and dev.login() == 200 and dev.away == "https://music.example.com")
    check("TV list", len(call(dev, "/tv/list")[1]["items"]) == 3)
    check("pictures only from the music sites", call(dev, "/art?u=http%3A%2F%2F192.168.1.1%2Fa.jpg&w=88&h=88")[0] == 400 and call(dev, "/art?u=https%3A%2F%2Fexample.com%2Fa.jpg&w=88&h=88")[0] == 400)
    jar = "\n".join("\t".join(x) for x in ((".youtube.com", "TRUE", "/", "TRUE", "0", "LOGIN_INFO", "yt-secret"), (".soundcloud.com", "TRUE", "/", "TRUE", "0", "oauth_token", "2-111-222-secret"), (".bank.com", "TRUE", "/", "TRUE", "0", "sid", "bank-secret")))
    check("accounts need a login", ask("/accounts", {"cookies": jar})[0] == 401 and ask("/accounts", {"cookies": jar}, OUT)[0] == 404)
    check("accounts saved", ask("/accounts", {"cookies": jar}, c)[1] == {"youtube": True, "soundcloud": True})
    kept = "".join(f.read_text("utf-8") for f in Path(d.name).iterdir())
    check("only the needed cookies are kept", "yt-secret" in kept and "bank" not in kept and "secret" not in json.dumps(ask("/status", None, c)[1]))
    check("a file without an account", ask("/accounts", {"cookies": "x"}, c)[0] == 400)
    check("accounts removed", [ask("/accounts", {"remove": k}, c)[0] for k in ("youtube", "soundcloud")] == [200, 200] and not (Path(d.name) / "youtube.txt").exists())
    check("YouTube asks for the app keys", call(dev, "/yt/login")[1]["state"] == "keys" and call(dev, "/yt/likes")[0] == 502)
    keys = {"id": "1234567890-abc.apps.googleusercontent.com", "secret": "GOCSPX-abcdefghijk"}
    check("app keys need a login", ask("/google", keys)[0] == 401 and ask("/google", keys, OUT)[0] == 404)
    check("wrong app keys", ask("/google", {"id": "abc", "secret": "x"}, c)[0] == 400)
    check("app keys start the sign-in", ask("/google", keys, c)[1]["code"] == "ABCD-EFGH")
    r = call(dev, "/yt/login")[1]
    check("the device shows the same code", (r["state"], r["code"], r["url"]) == ("wait", "ABCD-EFGH", "https://www.google.com/device"), r)
    for _ in range(20):
        r = call(dev, "/yt/account")[1]
        if r["state"] == "ok" and r["name"] != "YouTube": break
        time.sleep(.5)
    check("signed in to YouTube", r["name"] == "Kênh của tôi", r)
    check("liked videos", [(i["id"], i["duration"]) for i in call(dev, "/yt/likes")[1]["items"]] == [("video000003", 3723), ("video000005", 3723)])
    check("newest videos of the channels", [i["id"] for i in call(dev, "/yt/subs")[1]["items"]] == ["video000002", "video000001"])
    check("own playlists", call(dev, "/yt/playlists")[1]["items"][0]["list"] and len(call(dev, "/yt/playlist?id=PL123")[1]["items"]) == 2 and call(dev, "/yt/playlist?id=..%2Fa")[0] == 400)
    check("no secret on the page", "google-secret" not in json.dumps(ask("/status", None, c)[1]) and "GOCSPX" not in json.dumps(ask("/status", None, c)[1]))
    check("signed out", call(dev, "/yt/logout")[1]["state"] == "none" and "google-secret" not in (Path(d.name) / "google.json").read_text() and FakeGoogle.revoked)
    check("no browser is said plainly", "trình duyệt" in call(dev, "/web?do=open&u=example.com")[1]["error"])
    check("a Spotify cover needs a real id", call(dev, "/art?u=spotify%3Atrack%3A..%2Fx&w=88&h=88")[0] == 400 and call(dev, "/art?u=https%3A%2F%2Fscdn.co.example.com%2Fa&w=88&h=88")[0] == 400)
    check("only links to music", all(call(dev, "/link?u=" + urllib.parse.quote(u, safe=""))[0] >= 400 for u in ("https://example.com/a", "http://127.0.0.1/", "file:///etc/passwd", "")))
    cookie = {"Cookie": ask("/login", {"code": CODE})[2]["Set-Cookie"].split(";")[0]}
    check("the page may open links after signing in", ask("/link?u=x")[0] == 401 and ask("/link?u=x", headers=cookie)[0] == 502)
    check("the page may not act as the device", ask("/yt/login", headers=cookie)[0] == 401)
    check("a song needs an id or a name", call(dev, "/song?kind=soundcloud&id=..")[0] >= 400 and call(dev, "/song?kind=match&id=x")[0] >= 400)
    check("titles are tidied", songs.tidy("Sơn Tùng M-TP - Lạc Trôi (Official MV) | HD", "Kênh") == ("Lạc Trôi", "Sơn Tùng M-TP"), songs.tidy("Sơn Tùng M-TP - Lạc Trôi (Official MV) | HD", "Kênh"))
    want = ("Lạc Trôi", "Sơn Tùng M-TP")
    pick = lambda t, d: songs.score(want, 233, {"title": t, "artist": "Sơn Tùng M-TP Official", "duration": d})
    check("the original beats remixes and long mixes", pick("LẠC TRÔI", 234) > max(pick("Lạc Trôi remix", 233), pick("Lạc Trôi 1 hour", 3600), pick("Nơi này có anh", 233)))
    check("karaoke names", karaoke.names("[KARAOKE] Lạc Trôi - Sơn Tùng M-TP | Tone Nam Dễ Hát") == ["Lạc Trôi", "Sơn Tùng M-TP"], karaoke.names("[KARAOKE] Lạc Trôi - Sơn Tùng M-TP | Tone Nam Dễ Hát"))
    row = lambda n, a, d: {"trackName": n, "artistName": a, "duration": d, "syncedLyrics": "[00:01.00]a"}
    rows = [row("Lạc", "Ai Đó", 232), row("Lac Troi", "Son Tung M-TP", 300), row("Lạc Trôi", "Sơn Tùng M-TP", 233), row("Bài Khác", "Sơn Tùng M-TP", 232)]
    check("karaoke picks by name and length", karaoke.pick(rows, "KARAOKE LẠC TRÔI - Sơn Tùng M-TP", 232) == (rows[2], 1) and karaoke.pick(rows, "Karaoke Nắng Ấm", 232) is None)
    with tempfile.TemporaryDirectory() as kd:
        k, karaoke.find = karaoke.Book(Path(kd)), lambda t, s: ([[1000, "một"]], "x", False)
        k.put([{"id": "a" * 11, "title": "A", "artist": "", "duration": 9}, {"id": "b" * 11, "title": "B", "artist": "", "duration": 9}])
        for _ in range(50):
            if all(i["count"] == 1 for i in k.list()): break
            time.sleep(.1)
        k.words("a" * 11, "[00:02.00]hai"); k.change("a" * 11, shift=500); k.remove("b" * 11)
        k = karaoke.Book(Path(kd)); r = k.lyrics("a" * 11, "", 0)
        check("karaoke list is kept", len(k.items) == 1 and r["lines"] == [[2000, "hai"]] and r["shift"] == 500, r)
        check("karaoke song added twice", k.put([{"id": "a" * 11, "title": "A", "artist": "", "duration": 9}]) == 0)
    check("karaoke needs the page's sign-in", ask("/karaoke", {"add": "x"})[0] == 401 and ask("/karaoke")[0] != 200)
    check("lyrics are put in order", songs.lines("[00:12.50]hai\n[ar:x]\n[00:01.00][00:20.00]một") == [[1000, "một"], [12500, "hai"], [20000, "một"]])
    t = songs.tag("Bài", "Ca sĩ", "Đĩa", b"\xff\xd8x")
    check("the tag knows its size", t[:3] == b"ID3" and (t[6] << 21 | t[7] << 14 | t[8] << 7 | t[9]) == len(t) - 10 and b"image/jpeg" in t)
    check("bad ids refused", call(dev, "/yt/audio?id=..")[0] == 400 and call(dev, "/sc/audio?id=a")[0] == 400 and call(dev, "/nothing")[0] == 404)
    for _ in range(12):
        s = ask("/login", {"code": "9999999999"})[0]
    check("guessing is stopped", s == 429)
finally:
    p.kill()
    p.wait()
print("FAILED: %s" % fails if fails else "ALL PASSED")
sys.exit(bool(fails))
