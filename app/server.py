"""CustomMP3 server: gives the device YouTube, SoundCloud and TV, and shows what the device is doing.

Settings: PORT, DATA (folder with code, key, channels.json, settings.json, stats.json), HOST. Needs yt-dlp and imageio-ffmpeg.
From outside the home only the device's own requests are answered; the page and the 10 digit code work at home and over Tailscale.
"""
import collections
import hmac
import ipaddress
import itertools
import json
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

import link
import media
import yt_dlp

VERSION = "1.0.0"
PORT = int(os.environ.get("PORT") or 8765)
HOST = os.environ.get("HOST", "0.0.0.0")
DATA = Path(os.environ.get("DATA", "/data"))
PAGE = (Path(__file__).parent / "page.html").read_bytes()
SESSION = 30 * 86400
KEY = b""  # made from the code
TAILSCALE = ipaddress.ip_network("100.64.0.0/10")
logins = None
slots = threading.BoundedSemaphore(3)  # conversions running at once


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
                    "device": self.device, "ip": self.ip, "seen": self.seen, "online": now - self.seen < 150, "outside": self.outside, "away": away.report(),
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

    def stream(self, args, mime, what, vid):  # args() looks the addresses up
        title = monitor.titles.get(vid) or vid
        if not slots.acquire(blocking=False):
            monitor.event(f"{what}: {title}, server đang bận", False)
            return self.reply({"error": "Server đang bận"}, 503)
        p, n, sent = None, next(monitor.ids), 0
        run = {"id": n, "what": what, "title": title, "since": time.time(), "bytes": 0}
        with monitor.lock:
            monitor.active[n] = run
        try:
            for _ in range(3):  # YouTube refuses about one address in eight; a new one works
                p = subprocess.Popen([media.FFMPEG, "-hide_banner", "-loglevel", "error", "-nostdin", *args()], stdout=subprocess.PIPE)
                first = p.stdout.read(8192)
                if first:
                    break
                p.kill()
                p.wait()
            if not first:
                monitor.event(f"{what}: {title}, không chuyển đổi được", False)
                return self.reply({"error": "Không chuyển đổi được"}, 502)
            monitor.event(f"{what}: {title}")
            self.send_response(200)
            self.send_header("Content-Type", mime)
            self.send_header("Connection", "close")
            self.end_headers()
            self.connection.settimeout(900)  # a paused device reads nothing for a while
            while first:
                self.wfile.write(first)
                run["bytes"] += len(first)
                monitor.count(sent=len(first))
                first = p.stdout.read(16384)
        except OSError:
            pass  # the device stopped listening
        finally:
            if p:
                p.kill()
                p.wait()
            with monitor.lock:
                monitor.active.pop(n, None)
            slots.release()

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
            if self.device_ok():
                self.device_get(u.path, q)
        except (OSError, yt_dlp.utils.YoutubeDLError, ValueError, KeyError, IndexError) as e:
            if isinstance(e, (BrokenPipeError, ConnectionError)):
                return
            monitor.event(f"{u.path}: {str(e)[:200]}", False)
            try:
                self.reply({"error": "Không tải được nội dung", "items": []}, 502)
            except OSError:
                pass

    def device_get(self, path, q):
        vid, t = q.get("id", ""), max(0, int(q.get("t", 0)))
        if path == "/yt/search":
            return self.items(media.yt_search(q.get("q", "")), f"Tìm YouTube: {q.get('q', '')}")
        if path in ("/yt/audio", "/yt/video"):
            if len(vid) != 11 or not vid.replace("-", "").replace("_", "").isalnum():
                return self.reply({"error": "Mã video không đúng"}, 400)
            page = "https://www.youtube.com/watch?v=" + vid
            if path == "/yt/audio":
                return self.stream(lambda: media.audio_args(media.media(page, "ba/b")[0], t), "audio/mpeg", "Nhạc YouTube", vid)

            def video():
                parts, live = media.media(page, media.SMALL)
                return media.video_args(parts, 0 if live else t)
            return self.stream(video, "video/x-msvideo", "Video YouTube", vid)
        if path == "/sc/search":
            s = q.get("q", "")
            if s.startswith(("http://", "https://")):
                host = (urllib.parse.urlsplit(s).hostname or "").removeprefix("www.").removeprefix("m.")
                return self.items(media.sc_items(s) if host == "soundcloud.com" else [], "Mở SoundCloud")
            return self.items(media.sc_items("scsearch20:" + s), f"Tìm SoundCloud: {s}")
        if path in ("/sc/likes", "/sc/playlists"):
            what = "likes" if path == "/sc/likes" else "sets"
            return self.items(media.sc_items(f"https://soundcloud.com/{media.sc_name(q.get('user', ''))}/{what}"), f"SoundCloud {what}")
        if path in ("/sc/playlist", "/sc/audio"):
            if not vid.isascii() or not vid.isdigit():
                return self.reply({"error": "Mã bài không đúng"}, 400)
            if path == "/sc/playlist":
                return self.items(media.sc_items("https://api.soundcloud.com/playlists/" + vid), "Mở playlist SoundCloud")
            return self.stream(lambda: media.audio_args(media.media("https://api.soundcloud.com/tracks/" + vid, "ba/b")[0], t), "audio/mpeg", "SoundCloud", vid)
        if path in ("/tv/list", "/tv/play"):
            tv = json.loads((DATA / "channels.json").read_text("utf-8")).get("tv", [])
            if path == "/tv/list":
                return self.reply({"items": [{"id": str(i), "title": c["name"], "artist": "", "duration": 0} for i, c in enumerate(tv)]})
            c = tv[int(vid)]
            direct = urllib.parse.urlsplit(c["url"]).path.endswith((".m3u8", ".ts", ".mpd"))
            return self.stream(lambda: media.video_args([(c["url"], {})] if direct else media.media(c["url"], media.SMALL)[0]), "video/x-msvideo", "TV", c["name"])
        self.reply({"error": "Không có địa chỉ này"}, 404)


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
    global KEY, monitor, away, logins
    code = (DATA / "code").read_text("utf-8").strip()
    if len(code) != 10 or not code.isascii() or not code.isdigit():
        sys.exit("The code must have 10 digits")
    KEY = link.derive(code)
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
