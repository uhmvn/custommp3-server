"""The browser against a small website. Needs Chrome at BROWSER (http://127.0.0.1:9322), or CHROME=path starts one."""
import json, os, socket, struct, subprocess, sys, tempfile, threading, time, urllib.parse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "app"))
import web

fails, asked = [], []
SITE = os.environ.get("SITE", "127.0.0.1") + ":18770"
FIRST = """<!doctype html><meta name=viewport content="width=device-width"><title>Trang một</title><body style="margin:0;font:16px sans-serif">
<a href=/two target=_blank style="display:block;height:60px;background:#cde">Sang trang hai: Tiếng Việt có dấu ẦẨẪ</a>
<form action=/find><input name=q value=cũ style="display:block;height:50px;width:300px"></form>
<input type=password value=bimat style="display:block;height:50px"><button style="height:50px" onclick="alert('chào');document.title='Đã bấm'">Bấm</button>
<div style="height:3000px;background:linear-gradient(red,blue)"></div>"""


class Site(BaseHTTPRequestHandler):
    def log_message(self, *a): pass

    def do_GET(self):
        asked.append(self.path)
        b = (FIRST if self.path == "/" else f"<title>Trang {self.path[1:4]}</title><p>hai").encode()
        self.send_response(200); self.send_header("Content-Type", "text/html; charset=utf-8"); self.send_header("Content-Length", str(len(b))); self.end_headers(); self.wfile.write(b)


def check(n, ok, i=""):
    print("PASS" if ok else "FAIL", n, i, flush=True)
    if not ok:
        fails.append(n)


def size(jpeg):
    i = 2
    while jpeg[i + 1] not in (0xC0, 0xC2):
        i += 2 + struct.unpack(">H", jpeg[i + 2:i + 4])[0]
    return jpeg[i + 1] == 0xC0, *struct.unpack(">HH", jpeg[i + 5:i + 9])[::-1]


chrome = None
if os.environ.get("CHROME"):
    folder = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
    chrome = subprocess.Popen([os.environ["CHROME"], "--headless", "--remote-debugging-port=9322", "--user-data-dir=" + folder.name, "--no-first-run", "--mute-audio"], stderr=subprocess.DEVNULL)
threading.Thread(target=ThreadingHTTPServer(("", 18770), Site).serve_forever, daemon=True).start()
try:
    for _ in range(40):
        try:
            web.browser.http("/json/version")
            break
        except OSError:
            time.sleep(.5)
    b = web.browser
    act = lambda **q: b.act({"w": "320", "h": "196", **{k: str(v) for k, v in q.items()}})
    check("addresses", [web.address(x) for x in ("vnexpress.net", "192.168.1.9:8123/a", "http://a.b", "thời tiết")] == ["https://vnexpress.net", "http://192.168.1.9:8123/a", "http://a.b", "https://html.duckduckgo.com/html/?q=th%E1%BB%9Di%20ti%E1%BA%BFt"])
    for bad in ("file:///etc/passwd", "chrome://version", "javascript:alert(1)"):
        try:
            web.address(bad); check("refused " + bad, False)
        except ValueError:
            check("refused " + bad, True)
    t = time.time(); r = act(do="open", u=SITE); check("opens", r["title"] == "Trang một" and not r["back"] and not r["edit"], (r, round(time.time() - t, 1)))
    b.shot(False); time.sleep(1); one = b.shot(False); check("plain JPEG in the size of the screen", size(one) == (True, 320, 196), (size(one), len(one)))
    Path(__file__).with_name("browser.jpg").write_bytes(one)
    check("nothing new", b.shot(True) == b"")
    act(do="scroll", d=150); two = b.shot(True); check("scrolls", two and two != one); act(do="scroll", d=-400)
    r = act(do="tap", x=50, y=110); check("password is not sent", r["edit"] and r["secret"] and r["value"] == "", r)
    r = act(do="tap", x=15, y=155); check("button, and its message is closed", r["title"] == "Đã bấm" and not r["edit"], r)
    r = act(do="tap", x=50, y=70); check("text field", r["edit"] and r["value"] == "cũ", r)
    r = act(do="text", v="nhạc mới"); check("typed text is sent", "/find?q=" + urllib.parse.quote("nhạc mới").replace("%20", "+") in asked and r["back"], (r, asked[-1]))
    r = act(do="back"); check("back", r["url"].endswith(":18770/") and not r["back"], r)
    r = act(do="tap", x=50, y=20); check("new windows open in the same one", r["url"].endswith("/two") and r["back"], r)
    b.act({"do": "look", "w": "240", "h": "276"}); check("upright", size(b.shot(False)) == (True, 240, 276))
    b.close(); r = act(do="look"); check("comes back after a pause", r["url"].endswith("/two"), r)
    try:
        act(do="open", u="http://127.0.0.1:9"); check("a dead address", False)
    except ValueError as e:
        check("a dead address", "Không mở được" in str(e), e)
    b.close()
finally:
    if chrome:
        chrome.kill(); chrome.wait()
print("FAILED: %s" % fails if fails else "ALL PASSED")
sys.exit(bool(fails))
