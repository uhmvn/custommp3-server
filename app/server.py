"""CustomMP3 server: gives the device YouTube, SoundCloud and TV, and shows what the device is doing.

Settings: PORT, DATA (folder with code, key, channels.json, settings.json, stats.json), HOST. Needs yt-dlp and imageio-ffmpeg.
From outside the home only the device's own requests are answered; the page and the 10 digit code work at home and over Tailscale.
"""
import collections
import hmac
import ipaddress
import itertools
import json
import re
import os
import secrets
import subprocess
import sys
import threading
import time
import urllib.parse
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import catalog
import karaoke
import link
import media
import songs
import web
import yt_dlp

VERSION = "1.5.0"
PORT = int(os.environ.get("PORT") or 8765)
HOST = os.environ.get("HOST", "0.0.0.0")
DATA = Path(os.environ.get("DATA", "/data"))
PAGE = (Path(__file__).parent / "page.html").read_bytes()
SESSION = 30 * 86400
KEY = b""  # made from the code
TAILSCALE = ipaddress.ip_network("100.64.0.0/10")
logins = book = None
slots = threading.BoundedSemaphore(3)  # conversions running at once
ahead_slots = threading.BoundedSemaphore(3)  # and those that are saved as files
pictures = catalog.Cache()


class Monitor:
    """What the page shows: the device, the traffic and the last events."""

    def __init__(self):
        self.lock = threading.Lock()
        self.started = time.time()
        self.device = {}      # what the device last said about itself
        self.ip = ""
        self.outside = False
        self.seen = 0.0
        self.active = {}      # running streams
        self.ids = itertools.count(1)
        self.events = collections.deque(maxlen=100)
        self.minutes = collections.deque(maxlen=60)  # [minute, to the device, from the device]
        self.days = {}        # day: [to the device, from the device]
        self.titles = collections.OrderedDict()
        try:
            self.days = json.loads((DATA / "stats.json").read_text("utf-8"))
        except (OSError, ValueError):
            pass

    def online(self):
        return time.time() - self.seen < 150

    def count(self, sent=0, got=0):
        m, d = int(time.time() // 60), time.strftime("%Y-%m-%d")
        with self.lock:
            if not self.minutes or self.minutes[-1][0] != m:
                self.minutes.append([m, 0, 0])
            day = self.days.setdefault(d, [0, 0])
            day[0] += sent
            day[1] += got
            self.minutes[-1][1] += sent
            self.minutes[-1][2] += got

    def event(self, text, ok=True):
        with self.lock:
            self.events.appendleft({"at": time.time(), "text": text, "ok": ok})
        print(text if ok else "error: " + text, flush=True)

    def remember(self, items):
        with self.lock:
            for i in items:
                self.titles[i["id"]] = i["title"]
            while len(self.titles) > 2000:
                self.titles.popitem(last=False)

    def heard(self, ip, state, outside):
        new = not self.online()
        with self.lock:
            new = new or outside != self.outside
            self.device, self.ip, self.seen, self.outside = state, ip, time.time(), outside
        if new:
            self.event(f"{state.get('name') or 'CustomMP3'} đã kết nối từ {'ngoài nhà, ' if outside else ''}{ip}")

    def report(self):
        with self.lock:
            now = time.time()
            return {"now": now, "started": self.started, "version": VERSION, "ytdlp": yt_dlp.version.__version__,
                    "device": self.device, "ip": self.ip, "seen": self.seen, "online": now - self.seen < 150, "outside": self.outside, "away": away.report(), "accounts": catalog.accounts.report(), "google": catalog.youtube.report(),
                    "active": [{k: v for k, v in a.items()} for a in self.active.values()], "events": list(self.events),
                    "minutes": list(self.minutes), "today": self.days.get(time.strftime("%Y-%m-%d"), [0, 0]),
                    "total": [sum(d[0] for d in self.days.values()), sum(d[1] for d in self.days.values())]}

    def keep(self):
        """Saves the counters, notices a lost device, and restarts once a day so that yt-dlp stays new."""
        was = False
        while True:
            time.sleep(20)
            on = self.online()
            away.refresh()
            if was and not on:
                self.event("Mất kết nối với máy", False)
            was = on
            with self.lock:
                text, idle = json.dumps(self.days), not self.active
            try:
                tmp = DATA / "stats.tmp"
                tmp.write_text(text, "utf-8")
                tmp.replace(DATA / "stats.json")
            except OSError as e:
                print("stats:", e, flush=True)
            playing = on and (self.device.get("now") or {}).get("kind")
            if os.environ.get("DAILY_RESTART", "1") == "1" and idle and not playing and time.time() - self.started > 86400:
                print("daily restart", flush=True)
                os._exit(0)


class Away:
    """The address that the device uses outside the home. Off until the owner chooses a way on the page."""

    def __init__(self):
        self.mode, self.url, self.port, self.ip, self.asked = "off", "", PORT, "", 0.0
        try:
            s = json.loads((DATA / "settings.json").read_text("utf-8"))
            self.mode, self.url, self.port = s["mode"], s["url"], s["port"]
        except (OSError, ValueError, KeyError):
            pass

    def address(self):
        if self.mode == "url":
            return self.url
        return f"http://{self.ip}:{self.port}" if self.mode == "forward" and self.ip else ""

    def report(self):
        return {"mode": self.mode, "url": self.url, "port": self.port, "inside": PORT, "address": self.address()}

    def set(self, mode, url, port):
        url, port = url.strip().rstrip("/"), int(port)
        if mode not in ("off", "forward", "url") or not 0 < port < 65536:
            raise ValueError("bad settings")
        if mode == "url":
            u = urllib.parse.urlsplit(url)
            if u.scheme not in ("http", "https") or not u.hostname or u.path or u.query or u.fragment or "@" in u.netloc or len(url) > 200 or not url.isascii():
                raise ValueError("bad address")
        self.mode, self.url, self.port, self.asked = mode, url, port, 0
        (DATA / "settings.json").write_text(json.dumps({"mode": mode, "url": url, "port": port}), "utf-8")
        logins.forget()
        self.refresh()

    def refresh(self):
        """Port forwarding needs the home's public address, and providers change it."""
        if self.mode != "forward" or time.time() - self.asked < 600:
            return
        self.asked = time.time()
        try:
            with urllib.request.urlopen("https://api.ipify.org", timeout=8) as f:
                ip = str(ipaddress.IPv4Address(f.read(64).decode().strip()))
        except (OSError, ValueError) as e:
            print("public address:", e, flush=True)
            return
        if ip != self.ip:
            self.ip = ip
            logins.forget()


class Guard:
    """Slows down guessing: ten wrong codes or keys from one address in ten minutes, then a pause."""

    def __init__(self):
        self.lock, self.wrong = threading.Lock(), {}

    def blocked(self, ip):
        with self.lock:
            t = [x for x in self.wrong.get(ip, []) if time.time() - x < 600]
            if t:
                self.wrong[ip] = t
            else:
                self.wrong.pop(ip, None)
            return len(t) >= 10

    def note(self, ip):
        with self.lock:
            self.wrong.setdefault(ip, []).append(time.time())


monitor, away, guard, sessions = None, None, Guard(), {}


class Handler(BaseHTTPRequestHandler):
    server_version = "CustomMP3"
    protocol_version = "HTTP/1.1"
    sys_version = ""
    timeout = 20

    def log_message(self, fmt, *args):
        pass

    def reply(self, obj, status=200, headers=(), mime="application/json; charset=utf-8", counted=True):
        b = obj if isinstance(obj, bytes) else json.dumps(obj, ensure_ascii=False).encode()
        self.send_response(status)
        self.send_header("Content-Type", mime)
        self.send_header("Content-Length", str(len(b)))
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Connection", "close")
        for k, v in headers:
            self.send_header(k, v)
        self.end_headers()
        self.wfile.write(b)
        if counted and self.from_device:
            monitor.count(sent=len(b))

    def body(self, most):
        n = int(self.headers.get("Content-Length") or 0)
        if not 0 <= n <= most:
            raise ValueError("body too large")
        return self.rfile.read(n)

    def signed_in(self):
        for part in (self.headers.get("Cookie") or "").split(";"):
            k, _, v = part.strip().partition("=")
            if k == "cm" and sessions.get(v, 0) > time.time():
                return True
        return False

    def where(self):
        """(address, from outside the home). Behind a proxy such as Tailscale Funnel the real address is in a header."""
        ip = ipaddress.ip_address(self.client_address[0])
        proxied = any(self.headers.get(h) for h in ("X-Forwarded-For", "Forwarded", "X-Real-IP", "CF-Connecting-IP", "Tailscale-Funnel-Request"))
        if ip in TAILSCALE:  # the same range is used by internet providers, so it must also arrive at a Tailscale address
            home = ipaddress.ip_address(self.connection.getsockname()[0]) in TAILSCALE
        else:
            home = ip.is_private
        if proxied and home:
            return (self.headers.get("X-Forwarded-For") or str(ip)).split(",")[-1].strip()[:45], True
        return str(ip), not home or os.environ.get("BEHIND_PROXY") == "1"

    def device_ok(self, body=b""):
        """Only a device that has logged in can sign its requests. Answers by itself when the signature is wrong."""
        if not logins.check(self.headers.get("X-CM", ""), self.command, self.path, body):
            self.reply({"error": "Cần đăng nhập lại"}, 401)
            return False
        self.from_device = True
        monitor.count(got=len(self.requestline) + len(bytes(self.headers)) + int(self.headers.get("Content-Length") or 0))
        return True

    def stream(self, args, mime, what, vid, ahead=False, head=b""):
        """args(fresh) looks the addresses up. ahead: the song is saved as a file, on its way to nobody's ears."""
        title, room = monitor.titles.get(vid) or vid, ahead_slots if ahead else slots
        if not room.acquire(blocking=False):
            if not ahead:
                monitor.event(f"{what}: {title}, server đang bận", False)
            return self.reply({"error": "Server đang bận"}, 503)
        p, n, began = None, next(monitor.ids), time.time()
        run = {"id": n, "what": what + (" (tải về)" if ahead else ""), "title": title, "since": began, "bytes": 0}
        with monitor.lock:
            monitor.active[n] = run
        try:
            for attempt in range(3):  # YouTube refuses about one address in eight; a new one works
                p = subprocess.Popen([media.FFMPEG, "-hide_banner", "-loglevel", "error", "-nostdin", *args(attempt > 0)], stdout=subprocess.PIPE)
                first = p.stdout.read(4096)
                if first:
                    break
                p.kill()
                p.wait()
            if not first:
                monitor.event(f"{what}: {title}, không chuyển đổi được", False)
                return self.reply({"error": "Không chuyển đổi được"}, 502)
            if not ahead:
                monitor.event(f"{what}: {title} (chờ {time.time() - began:.1f} giây)")
            chunked = self.request_version == "HTTP/1.1"
            self.send_response(200)
            self.send_header("Content-Type", mime)
            self.send_header("Connection", "close")
            if chunked:  # so that the device can tell the end of a song from a lost connection
                self.send_header("Transfer-Encoding", "chunked")
            self.end_headers()
            first = head + first
            self.connection.settimeout(900)  # a paused device reads nothing for a while
            while first:
                self.wfile.write(b"%x\r\n%b\r\n" % (len(first), first) if chunked else first)
                run["bytes"] += len(first)
                if self.from_device:
                    monitor.count(sent=len(first))
                first = p.stdout.read1(16384)
            if chunked and p.wait() == 0:
                self.wfile.write(b"0\r\n\r\n")
        except OSError:
            pass  # the device stopped listening
        finally:
            if p:
                p.kill()
                p.wait()
            with monitor.lock:
                monitor.active.pop(n, None)
            room.release()

    def picture(self, q):
        url, w, h = q.get("u", ""), int(q["w"]), int(q["h"])
        host = urllib.parse.urlsplit(url).hostname or ""
        known = url.startswith("https://") and host.endswith((".sndcdn.com", ".ytimg.com", ".scdn.co", ".spotifycdn.com"))
        if not (known or re.fullmatch(r"spotify:track:[A-Za-z0-9]+", url)) or not (16 <= w <= 480 and 16 <= h <= 480):
            return self.reply({"error": "Ảnh không đúng"}, 400)
        self.reply(picture(url, w, h), mime="image/jpeg")

    def items(self, items, what):
        monitor.remember(items)
        monitor.event(f"{what}, {len(items)} kết quả")
        self.reply({"items": items})

    def do_POST(self):
        self.close_connection, self.from_device = True, False
        path = urllib.parse.urlsplit(self.path).path
        try:
            ip, outside = self.where()
            if path == "/hello":
                if guard.blocked(ip):
                    return self.reply({"error": "Sai mã nhiều lần, thử lại sau 10 phút"}, 429)
                r = logins.hello(json.loads(self.body(512)), away.address(), outside)
                if not r:
                    guard.note(ip)
                    return self.reply({"error": "Mã không đúng"}, 403)
                monitor.event(f"Máy đăng nhập từ {'ngoài nhà, ' if outside else ''}{ip}")
                self.reply(r)
            elif path == "/device":
                body = self.body(8192)
                if self.device_ok(body):
                    state = json.loads(body)
                    if not isinstance(state, dict):
                        raise ValueError("not an object")
                    monitor.heard(ip, state, outside)
                    self.reply({"ok": True, "version": VERSION})
            elif outside:
                self.reply({"error": "Không có địa chỉ này"}, 404)
            elif path == "/settings":
                if not self.signed_in():
                    return self.reply({"error": "Chưa đăng nhập"}, 401)
                s = json.loads(self.body(1024))
                away.set(str(s.get("mode")), str(s.get("url", "")), s.get("port") or PORT)
                self.reply(away.report())
            elif path == "/accounts":
                if not self.signed_in():
                    return self.reply({"error": "Chưa đăng nhập"}, 401)
                s = json.loads(self.body(512 * 1024))
                if s.get("remove"):
                    catalog.accounts.remove(s["remove"])
                elif not catalog.accounts.add(str(s.get("cookies", ""))):
                    return self.reply({"error": "Không thấy tài khoản YouTube hay SoundCloud đã đăng nhập trong tệp này"}, 400)
                self.reply(catalog.accounts.report())
            elif path == "/google":
                if not self.signed_in():
                    return self.reply({"error": "Chưa đăng nhập"}, 401)
                s = json.loads(self.body(2048))
                if s.get("id"):
                    try:
                        catalog.youtube.set_app(str(s["id"]).strip(), str(s.get("secret", "")).strip())
                    except ValueError:
                        return self.reply({"error": "Client ID cần kết thúc bằng .apps.googleusercontent.com, Client Secret không được trống"}, 400)
                elif s.get("logout"):
                    catalog.youtube.logout()
                self.reply(catalog.youtube.report() if s.get("logout") else catalog.youtube.begin())
            elif path == "/karaoke":
                if not self.signed_in():
                    return self.reply({"error": "Chưa đăng nhập"}, 401)
                s = json.loads(self.body(128 * 1024))
                say = ""
                try:
                    if s.get("add"):
                        n, bad = book.add(str(s["add"]))
                        say = f"Đã thêm {n} bài." + (" Không mở được: " + ", ".join(bad) if bad else "")
                    elif s.get("remove"):
                        book.remove(str(s["remove"]))
                    elif s.get("id"):
                        book.words(str(s["id"]), str(s.get("words", "")))
                except ValueError as e:
                    return self.reply({"error": str(e)}, 400)
                self.reply({"items": book.list(), "say": say})
            elif path == "/login":
                if guard.blocked(ip):
                    return self.reply({"error": "Sai mã nhiều lần, thử lại sau 10 phút"}, 429)
                code = "".join(c for c in str(json.loads(self.body(256)).get("code", "")) if c in "0123456789")
                if len(code) != 10 or not hmac.compare_digest(link.derive(code), KEY):
                    guard.note(ip)
                    return self.reply({"error": "Mã không đúng"}, 403)
                for k in [k for k, v in list(sessions.items()) if v < time.time()]:
                    sessions.pop(k, None)
                token = secrets.token_urlsafe(24)
                sessions[token] = time.time() + SESSION
                self.reply({"ok": True}, headers=[("Set-Cookie", f"cm={token}; Max-Age={SESSION}; HttpOnly; SameSite=Strict; Path=/")])
            else:
                self.reply({"error": "Không có địa chỉ này"}, 404)
        except (ValueError, AttributeError, TypeError):
            self.reply({"error": "Dữ liệu không đúng"}, 400)
        except OSError:
            pass

    def do_GET(self):
        self.close_connection, self.from_device = True, False
        u = urllib.parse.urlsplit(self.path)
        q = {k: v[0] for k, v in urllib.parse.parse_qs(u.query).items()}
        try:
            if self.where()[1]:
                if self.device_ok():
                    self.device_get(u.path, q)
                return
            if u.path == "/":
                return self.reply(PAGE, mime="text/html; charset=utf-8", headers=[("Content-Security-Policy", "default-src 'self' 'unsafe-inline'; frame-ancestors 'none'")])
            if u.path == "/health":
                return self.reply({"name": "custommp3-server", "version": VERSION, "device": monitor.online()})
            if u.path == "/status":
                return self.reply(monitor.report() if self.signed_in() else {"error": "Chưa đăng nhập"}, 200 if self.signed_in() else 401)
            if u.path in ("/link", "/song", "/lyrics", "/art", "/karaoke") and self.signed_in():  # the page saves songs as files
                return self.device_get(u.path, q)
            if self.device_ok():
                self.device_get(u.path, q)
        except (OSError, yt_dlp.utils.YoutubeDLError, ValueError, KeyError, IndexError, TypeError, StopIteration, subprocess.TimeoutExpired) as e:
            if isinstance(e, (BrokenPipeError, ConnectionError)):
                return
            monitor.event(f"{u.path}: {str(e)[:200]}", False)
            try:
                self.reply({"error": str(e) if type(e) is ValueError else "Không tải được nội dung", "items": []}, 502)
            except OSError:
                pass

    def device_get(self, path, q):
        vid, t, ahead = q.get("id", ""), max(0, int(q.get("t", 0))), q.get("ahead") == "1"
        if path == "/art":
            return self.picture(q)
        if path == "/web":
            r = web.browser.act(q)
            if q.get("do") == "open":
                monitor.event("Trình duyệt: " + (r["title"] or r["url"])[:80])
            return self.reply(r)
        if path == "/web/shot":
            b = web.browser.shot(q.get("seen") == "1")
            return self.reply(b, 200 if b else 204, mime="image/jpeg")
        if path in ("/feed/youtube", "/feed/soundcloud"):
            kind, page = path.rsplit("/", 1)[1], max(0, int(q.get("page", 0)))
            items = catalog.feed(kind, q.get("user", "") if kind == "soundcloud" else "", page, q.get("fresh") == "1" and page == 0)
            if q.get("w") and q.get("h"):  # the device asks for these pictures next
                for i in items:
                    catalog.pool.submit(warm, i.get("art") or thumbnail(i["id"]), int(q["w"]), int(q["h"]))
            return self.items(items, "Bảng feed " + ("YouTube" if kind == "youtube" else "SoundCloud"))
        if path == "/yt/search":
            s = q.get("q", "")
            return self.items(catalog.cache.get(("yt", s), 1800, lambda: media.yt_search(s)), f"Tìm YouTube: {s}")
        if path in ("/yt/account", "/yt/login", "/yt/logout"):
            if path == "/yt/logout":
                catalog.yt_logout()
            r = catalog.yt_account()
            return self.reply(catalog.youtube.begin() if path == "/yt/login" and r["state"] == "none" else r)
        if path in ("/yt/likes", "/yt/subs", "/yt/playlists", "/yt/playlist"):
            what = path[4:]
            if what == "playlist" and not (2 <= len(vid) <= 64 and vid.isascii() and vid.replace("-", "").replace("_", "").isalnum()):
                return self.reply({"error": "Mã playlist không đúng"}, 400)
            return self.items(catalog.yt_mine(what, vid if what == "playlist" else ""), "YouTube " + {"likes": "đã thích", "subs": "kênh đăng ký", "playlists": "playlist", "playlist": "mở playlist"}[what])
        if path in ("/yt/audio", "/yt/video"):
            if not youtube_id(vid):
                return self.reply({"error": "Mã video không đúng"}, 400)
            page, sound = "https://www.youtube.com/watch?v=", path == "/yt/audio"
            fmt = "ba/b" if sound else media.SMALL
            if youtube_id(q.get("next", "")):
                catalog.pool.submit(catalog.quietly, media.media, page + q["next"], fmt)
            if not t and not ahead:
                catalog.history.add("youtube", vid)

            def args(fresh):
                parts, live = media.media(page + vid, fmt, fresh)
                return media.audio_args(parts, t) if sound else media.video_args(parts, 0 if live else t)
            return self.stream(args, "audio/mpeg" if sound else "video/x-msvideo", "Nhạc YouTube" if sound else "Video YouTube", vid, ahead)
        if path == "/sc/search":
            s = q.get("q", "")
            if s.startswith(("http://", "https://")):
                host = (urllib.parse.urlsplit(s).hostname or "").removeprefix("www.").removeprefix("m.")
                return self.items(catalog.sc_open(s) if host in ("soundcloud.com", "on.soundcloud.com") else [], "Mở SoundCloud")
            return self.items(catalog.sc_search(s), f"Tìm SoundCloud: {s}")
        if path == "/sc/likes":
            return self.items(catalog.sc_likes(q.get("user", "")), "SoundCloud đã thích")
        if path == "/sc/playlists":
            return self.items(catalog.sc_sets(q.get("user", "")), "SoundCloud playlist")
        if path in ("/sc/playlist", "/sc/audio"):
            if not vid.isascii() or not vid.isdigit():
                return self.reply({"error": "Mã bài không đúng"}, 400)
            if path == "/sc/playlist":
                return self.items(catalog.sc_playlist(vid), "Mở playlist SoundCloud")
            page, following = "https://api.soundcloud.com/tracks/", q.get("next", "")
            if following.isascii() and following.isdigit():
                catalog.pool.submit(catalog.quietly, media.media, page + following, "ba/b")
            if not t and not ahead:
                catalog.history.add("soundcloud", vid)
            return self.stream(lambda fresh: media.audio_args(media.media(page + vid, "ba/b", fresh)[0], t), "audio/mpeg", "SoundCloud", vid, ahead)
        if path == "/link":  # the songs behind a Spotify or SoundCloud address
            r = songs.opened(q.get("u", "").strip())
            monitor.remember(r["items"])
            monitor.event(f"Mở link {r['site']}: {r['title']}, {len(r['items'])} bài")
            return self.reply(r)
        if path == "/karaoke":
            if self.signed_in():
                return self.reply({"items": book.list()})
            say = {-1: "Đang tìm lời", 0: "Chưa có lời"}
            return self.items([{**i, "title": " - ".join(karaoke.names(i["title"])[:2]) or i["title"], "artist": say.get(i["count"], i["artist"])} for i in book.list()], "Danh sách karaoke")
        if path == "/karaoke/lyrics":
            if not youtube_id(vid):
                return self.reply({"error": "Mã video không đúng"}, 400)
            return self.reply(book.lyrics(vid, q.get("title", ""), int(q.get("d", 0))))
        if path == "/karaoke/keep":  # a song found on the device joins the list
            if not youtube_id(vid):
                return self.reply({"error": "Mã video không đúng"}, 400)
            book.put([{"id": vid, "title": q.get("title", "")[:200], "artist": q.get("artist", "")[:100], "duration": int(q.get("d", 0))}])
            return self.reply({"ok": True})
        if path == "/karaoke/shift":
            book.change(vid, shift=max(-60000, min(60000, int(q.get("ms", 0)))))
            return self.reply({"ok": True})
        if path == "/lyrics":
            return self.reply(songs.lyrics(q.get("title", ""), q.get("artist", ""), int(q.get("d", 0))))
        if path == "/related":
            kind = q.get("kind")
            if kind == "soundcloud" and vid.isascii() and vid.isdigit():
                return self.items(catalog.related(vid), "Bài tương tự")
            other = vid if kind == "youtube" and youtube_id(vid) else songs.match(q.get("title", ""), q.get("artist", ""), int(q.get("d", 0)))
            return self.items([{**i, "kind": "youtube"} for i in catalog.yt_mix(other)[1:]], "Bài tương tự")
        if path in ("/match/audio", "/song"):
            title, artist, seconds = q.get("title", ""), q.get("artist", ""), int(q.get("d", 0))
            kind = q.get("kind", "") if path == "/song" else "match"
            page, fmt = songs.source(kind, vid, title, artist, seconds)
            monitor.remember([{"id": vid, "title": title or vid}])
            if path == "/match/audio":
                return self.stream(lambda fresh: media.audio_args(media.media(page, fmt, fresh)[0], t), "audio/mpeg", "Nhạc", vid)
            cover = b""
            if q.get("art"):
                try:
                    cover = picture(q["art"], 256, 256)
                except Exception as e:  # the song matters more than its picture
                    print("cover:", str(e)[:120], flush=True)
            head = songs.tag(title, artist, q.get("album", ""), cover)
            return self.stream(lambda fresh: songs.file_args(media.media(page, fmt, fresh)[0]), "audio/mpeg", "Tải MP3", vid, True, head)
        if path == "/radio/more":
            return self.items(catalog.more_radio(), "Thêm đài radio")
        if path == "/tv/more":
            return self.items([{k: v for k, v in c.items() if k != "url"} for c in catalog.more_tv()], "Thêm kênh TV")
        if path in ("/tv/list", "/tv/play"):
            tv = json.loads((DATA / "channels.json").read_text("utf-8")).get("tv", [])
            if path == "/tv/list":
                return self.reply({"items": [{"id": str(i), "title": c["name"], "artist": "", "duration": 0} for i, c in enumerate(tv)]})
            if vid.startswith("m"):
                c = next(c for c in catalog.more_tv() if c["id"] == vid)
                return self.stream(lambda fresh: media.video_args([(c["url"], {})]), "video/x-msvideo", "TV", c["title"])
            c = tv[int(vid)]
            direct = urllib.parse.urlsplit(c["url"]).path.endswith((".m3u8", ".ts", ".mpd"))
            return self.stream(lambda fresh: media.video_args([(c["url"], {})] if direct else media.media(c["url"], media.SMALL, fresh)[0]), "video/x-msvideo", "TV", c["name"])
        self.reply({"error": "Không có địa chỉ này"}, 404)


def youtube_id(v):
    return len(v) == 11 and v.replace("-", "").replace("_", "").isalnum()


def thumbnail(vid):
    return f"https://i.ytimg.com/vi/{vid}/mqdefault.jpg"


def picture(url, w, h):
    """A JPEG of exactly this size, of the plain kind that the device can decode."""
    def make():
        p = subprocess.run([media.FFMPEG, "-hide_banner", "-loglevel", "error", *media.picture_args(w, h)], input=catalog.fetch(songs.spotify_art(url) if url.startswith("spotify:") else url), stdout=subprocess.PIPE, timeout=15)
        if not p.stdout:
            raise ValueError("no picture")
        return p.stdout
    return pictures.get((url, w, h), 86400, make)


def warm(url, w, h):
    try:
        picture(url, w, h)
    except Exception:  # the device's own request will report it
        pass


class Server(ThreadingHTTPServer):
    room = threading.BoundedSemaphore(48)  # connections at once

    def process_request(self, request, client_address):
        if not self.room.acquire(blocking=False):
            return self.shutdown_request(request)
        try:
            super().process_request(request, client_address)
        except RuntimeError:
            self.room.release()
            raise

    def process_request_thread(self, request, client_address):
        try:
            super().process_request_thread(request, client_address)
        finally:
            self.room.release()

    def handle_error(self, request, client_address):
        print("connection:", client_address[0], repr(sys.exc_info()[1])[:120], flush=True)


def long_key():
    f = DATA / "key"
    try:
        k = bytes.fromhex(f.read_text().strip())
        if len(k) == 32:
            return k
    except (OSError, ValueError):
        pass
    k = secrets.token_bytes(32)
    f.touch(0o600)
    f.write_text(k.hex())
    return k


def main():
    global KEY, monitor, away, logins, book
    code = (DATA / "code").read_text("utf-8").strip()
    if len(code) != 10 or not code.isascii() or not code.isdigit():
        sys.exit("The code must have 10 digits")
    KEY = link.derive(code)
    catalog.setup(DATA)
    book = karaoke.Book(DATA)
    logins = link.Logins(KEY, long_key())
    away = Away()
    monitor = Monitor()
    server = Server((HOST, PORT), Handler)
    if os.environ.get("FIND", "1") == "1":
        threading.Thread(target=link.serve, args=(KEY, PORT, HOST), daemon=True).start()
    threading.Thread(target=monitor.keep, daemon=True).start()
    print(f"CustomMP3 server {VERSION} on port {PORT}, yt-dlp {yt_dlp.version.__version__}", flush=True)
    server.serve_forever()


if __name__ == "__main__":
    main()
