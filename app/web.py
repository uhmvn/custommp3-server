"""The device's web browser: a real Chrome beside this server opens the page, the device gets pictures of it."""
import base64
import hashlib
import ipaddress
import json
import os
import re
import threading
import time
import urllib.parse
import urllib.request

import websocket

CHROME = os.environ.get("BROWSER", "http://127.0.0.1:9322")
SCALE = 0.8   # the page is laid out wider than the screen, so that phone pages fit
IDLE = 300    # seconds without the device until the page is closed
MISSING = "Server chưa có trình duyệt. Chạy lại lệnh cài trên server."
SAME_TAB = """(()=>{window.open=u=>{if(u)location.href=u;return null};
addEventListener('click',e=>{const a=e.target.closest&&e.target.closest('a[target]');if(a)a.removeAttribute('target')},true)})()"""
SCROLL = """((x,y,d)=>{let e=document.elementFromPoint(x,y);
for(;e&&e!==document.body&&e!==document.documentElement;e=e.parentElement){const o=getComputedStyle(e).overflowY,b=e.scrollTop;
if(o=='auto'||o=='scroll'){e.scrollBy({top:d,behavior:'instant'});if(e.scrollTop!=b)return}}
window.scrollBy({top:d,behavior:'instant'})})"""
FIELD = """(()=>{let e=document.activeElement;while(e&&e.shadowRoot&&e.shadowRoot.activeElement)e=e.shadowRoot.activeElement;
if(!e)return null;const t=(e.type||'').toLowerCase();
const ok=e.isContentEditable||e.tagName=='TEXTAREA'||e.tagName=='INPUT'&&!/^(button|submit|reset|checkbox|radio|file|image|range|color|hidden)$/.test(t);
return ok&&!e.readOnly?{secret:t=='password',value:t=='password'?'':String(e.value??e.innerText??'').slice(0,500)}:null})()"""


def address(s):
    """What was typed: an address, or words to search for."""
    s = s.strip()
    if re.match(r"https?://", s, re.I):
        return s
    if re.match(r"[a-z][a-z0-9+.-]*:(?!\d)", s, re.I):
        raise ValueError("Chỉ mở được địa chỉ http và https")
    host = re.split(r"[/:?#]", s)[0]
    if s and " " not in s and ("." in host or host == "localhost"):
        try:
            ipaddress.ip_address(host)
            return "http://" + s
        except ValueError:
            return ("http://" if host == "localhost" or host.endswith((".local", ".lan")) else "https://") + s
    if not s:
        raise ValueError("Chưa có địa chỉ")
    return "https://html.duckduckgo.com/html/?q=" + urllib.parse.quote(s)


class Browser:
    def __init__(self):
        self.lock = threading.RLock()
        self.ws, self.tab, self.n, self.url, self.sent, self.used = None, "", 0, "", "", 0
        self.w, self.h = 320, 196

    # ---- the connection to Chrome ----

    def http(self, path, method="GET"):
        with urllib.request.urlopen(urllib.request.Request(CHROME + path, method=method), timeout=5) as f:
            return f.read()

    def connect(self):
        if self.ws:
            return
        try:
            tab = json.loads(self.http("/json/new?about:blank", "PUT"))
            self.ws = websocket.create_connection(tab["webSocketDebuggerUrl"], timeout=15, suppress_origin=True)
        except (OSError, ValueError, KeyError, websocket.WebSocketException):
            raise ValueError(MISSING) from None
        self.tab = tab["id"]
        self.call("Page.enable")
        self.call("Page.addScriptToEvaluateOnNewDocument", source=SAME_TAB)
        agent = self.call("Browser.getVersion")["userAgent"]
        self.call("Emulation.setUserAgentOverride", userAgent=re.sub(r"\([^)]*\)", "(Linux; Android 13; CustomMP3)", agent, count=1).replace(" Safari/", " Mobile Safari/"), acceptLanguage="vi,en")
        self.quiet("Browser.setDownloadBehavior", behavior="deny")
        self.size()
        threading.Thread(target=self.watch, daemon=True).start()

    def size(self):
        self.call("Emulation.setDeviceMetricsOverride", width=round(self.w / SCALE), height=round(self.h / SCALE), deviceScaleFactor=SCALE, mobile=True)

    def call(self, method, **params):
        self.n += 1
        me = self.n
        self.ws.send(json.dumps({"id": me, "method": method, "params": params}))
        while True:
            m = json.loads(self.ws.recv())
            if m.get("method") == "Page.javascriptDialogOpening":  # nobody could answer it
                self.n += 1
                self.ws.send(json.dumps({"id": self.n, "method": "Page.handleJavaScriptDialog", "params": {"accept": m["params"]["type"] in ("alert", "beforeunload")}}))
            if m.get("id") == me:
                if "error" in m:
                    raise RuntimeError(m["error"].get("message", ""))
                return m["result"]

    def quiet(self, method, **params):
        try:
            return self.call(method, **params)
        except RuntimeError:
            return {}

    def js(self, code):
        return self.quiet("Runtime.evaluate", expression=code, returnByValue=True).get("result", {}).get("value")

    def close(self):
        with self.lock:
            if not self.ws:
                return
            try:
                self.ws.close()
                self.http("/json/close/" + self.tab)
            except (OSError, websocket.WebSocketException):
                pass
            self.ws = None

    def watch(self):
        mine = self.tab
        while self.tab == mine and self.ws:
            time.sleep(20)
            if time.time() - self.used > IDLE and self.tab == mine:
                self.close()

    # ---- what the device asks for ----

    def settle(self, most):
        """Waits until the page has loaded, but not for ever."""
        end = time.time() + most
        time.sleep(.3)
        while time.time() < end and self.js("document.readyState") != "complete":
            time.sleep(.2)
        time.sleep(.2)

    def run(self, job):
        with self.lock:
            self.used = time.time()
            for again in (True, False):
                lost = self.ws is None
                try:
                    self.connect()
                    if lost and self.url:
                        self.quiet("Page.navigate", url=self.url)
                        self.settle(5)
                    return job()
                except (OSError, websocket.WebSocketException):  # Chrome was started again
                    self.close()
                    if not again:
                        raise ValueError(MISSING) from None
                except RuntimeError as e:
                    raise ValueError(f"Trang này không trả lời ({str(e)[:80]})") from None

    def act(self, q):
        what, w, h = q.get("do", "look"), int(q.get("w", 320)), int(q.get("h", 196))
        if not (100 <= w <= 480 and 100 <= h <= 480):
            raise ValueError("Cỡ màn hình không đúng")
        url = address(q.get("u", "")) if what == "open" else ""
        with self.lock:
            if url:
                self.url = ""  # nothing to restore: another page is wanted

        def job():
            if (w, h) != (self.w, self.h):
                self.w, self.h = w, h
                self.size()
            field = None
            if what == "open":
                why = self.call("Page.navigate", url=url).get("errorText")
                if why and why != "net::ERR_ABORTED":
                    raise ValueError("Không mở được trang này (" + why.removeprefix("net::") + ")")
                self.settle(7)
            elif what == "tap":
                at = {"x": int(q["x"]) / SCALE, "y": int(q["y"]) / SCALE, "button": "left", "clickCount": 1}
                self.js("document.activeElement&&document.activeElement.blur()")
                for kind in ("mousePressed", "mouseReleased"):
                    self.call("Input.dispatchMouseEvent", type=kind, **at)
                self.settle(6)
                field = self.js(FIELD)
            elif what == "scroll":
                self.js(f"{SCROLL}({int(q.get('x', w // 2)) / SCALE},{int(q.get('y', h // 2)) / SCALE},{int(q['d']) / SCALE})")
                time.sleep(.15)
            elif what == "text":
                self.js("(()=>{const e=document.activeElement;if(e&&e.select)e.select();else document.execCommand('selectAll')})()")
                self.call("Input.insertText", text=q.get("v", "")[:2000])
                for kind in ("keyDown", "keyUp"):
                    self.call("Input.dispatchKeyEvent", type=kind, key="Enter", code="Enter", windowsVirtualKeyCode=13, **({"text": "\r"} if kind == "keyDown" else {}))
                self.settle(6)
            elif what == "reload":
                self.call("Page.reload")
                self.settle(7)
            past = self.call("Page.getNavigationHistory")
            i, all_ = past["currentIndex"], past["entries"]
            if what == "back" and self.before(all_, i):
                self.call("Page.navigateToHistoryEntry", entryId=all_[i - 1]["id"])
                self.settle(6)
                past = self.call("Page.getNavigationHistory")
                i, all_ = past["currentIndex"], past["entries"]
            now = all_[i]
            self.url = now["url"] if now["url"].startswith("http") else ""
            return {"title": self.js("document.title") or now["title"], "url": self.url, "back": self.before(all_, i), "edit": bool(field), **(field or {})}
        return self.run(job)

    @staticmethod
    def before(entries, i):
        return i > 0 and entries[i - 1]["url"].startswith("http")

    def shot(self, seen):
        """A JPEG in the size of the device's screen, or nothing when it is the one it has."""
        def job():
            b = base64.b64decode(self.call("Page.captureScreenshot", format="jpeg", quality=75)["data"])
            key = hashlib.sha1(b).hexdigest()
            if seen and key == self.sent:
                return b""
            self.sent = key
            return b
        return self.run(job)


browser = Browser()
