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


def ask(path, body=None, **headers):
    r = urllib.request.Request(f"http://127.0.0.1:{PORT}{path}", None if body is None else json.dumps(body).encode(), {k.replace("_", "-"): v for k, v in headers.items()})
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
    k = {"X_Bridge_Key": KEY.hex()}
    check("health", h[1]["name"] == "custommp3-server" and h[1]["device"] is False)
    n = os.urandom(16)
    check("found with the code", link.find(KEY, n, "127.0.0.1") == ("127.0.0.1", PORT))
    check("silent with another code", link.find(link.derive("1111111111"), n, "127.0.0.1", 1) is None)
    check("page", b"Server CustomMP3" in ask("/")[1])
    check("status needs a login", ask("/status")[0] == 401)
    check("device needs the key", ask("/device", {}, X_Bridge_Key="x")[0] == 403)
    check("device state", ask("/device", {"name": "Máy thử", "version": "1.5.0", "rssi": -50, "now": {"kind": "youtube", "title": "Bài thử", "artist": "Ca sĩ", "paused": False}}, **k)[1].get("ok"))
    check("device online", ask("/health")[1]["device"] is True)
    check("bad state refused", ask("/device", [1], **k)[0] == 400)
    check("wrong code", ask("/login", {"code": "9999999999"})[0] == 403)
    s, r, h = ask("/login", {"code": "0123 456 789"})
    check("right code", r.get("ok") and "HttpOnly" in h["Set-Cookie"])
    c = {"Cookie": h["Set-Cookie"].split(";")[0]}
    r = ask("/status", **c)[1]
    check("status", r["device"]["name"] == "Máy thử" and r["online"] and r["today"][1] > 100 and CODE not in json.dumps(r) and KEY.hex() not in json.dumps(r))
    check("TV list", len(ask("/tv/list", **k)[1]["items"]) == 3)
    check("bad ids refused", ask("/yt/audio?id=..", **k)[0] == 400 and ask("/sc/audio?id=a", **k)[0] == 400 and ask("/nothing", **k)[0] == 404)
    for _ in range(12):
        s = ask("/login", {"code": "9999999999"})[0]
    check("guessing is stopped", s == 429)
finally:
    p.kill()
    p.wait()
print("FAILED: %s" % fails if fails else "ALL PASSED")
sys.exit(bool(fails))
