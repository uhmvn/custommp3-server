"""Starts the server and plays the device's part, without the internet: python test/test_server.py"""
import json, os, subprocess, sys, tempfile, time, urllib.error, urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "app"))
import link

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


d = tempfile.TemporaryDirectory()
(Path(d.name) / "code").write_text(CODE)
(Path(d.name) / "channels.json").write_text((ROOT / "app/channels.json").read_text("utf-8"), "utf-8")
p = subprocess.Popen([sys.executable, "-X", "utf8", str(ROOT / "app/server.py")], env={**os.environ, "DATA": d.name, "PORT": str(PORT), "HOST": "127.0.0.1"})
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
    check("bad ids refused", call(dev, "/yt/audio?id=..")[0] == 400 and call(dev, "/sc/audio?id=a")[0] == 400 and call(dev, "/nothing")[0] == 404)
    for _ in range(12):
        s = ask("/login", {"code": "9999999999"})[0]
    check("guessing is stopped", s == 429)
finally:
    p.kill()
    p.wait()
print("FAILED: %s" % fails if fails else "ALL PASSED")
sys.exit(bool(fails))
