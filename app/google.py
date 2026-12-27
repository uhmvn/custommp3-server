"""Signs in to YouTube with a code typed at google.com/device, and reads the owner's lists (read only)."""
import json
import os
import re
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from concurrent.futures import ThreadPoolExecutor

OAUTH = os.environ.get("GOOGLE_OAUTH", "https://oauth2.googleapis.com")
API = os.environ.get("GOOGLE_API", "https://www.googleapis.com/youtube/v3")
SCOPE = "https://www.googleapis.com/auth/youtube.readonly"
AGAIN = "Google đã hết phiên. Hãy đăng nhập YouTube lại."
pool = ThreadPoolExecutor(6)


def request(url, form=None, token=""):
    r = urllib.request.Request(url, urllib.parse.urlencode(form).encode() if form is not None else None)
    if token:
        r.add_header("Authorization", "Bearer " + token)
    try:
        with urllib.request.urlopen(r, timeout=15) as f:
            return f.status, json.loads(f.read() or b"{}")
    except urllib.error.HTTPError as e:
        try:
            j = json.loads(e.read())
        except ValueError:
            j = {}
        return e.code, j if isinstance(j, dict) else {}


class Google:
    def __init__(self, folder, changed):
        self.file, self.changed = folder / "google.json", changed
        self.lock = threading.RLock()
        self.token, self.until, self.wait, self.error = "", 0, None, ""
        try:
            self.data = json.loads(self.file.read_text("utf-8"))
        except (OSError, ValueError):
            self.data = {}

    def save(self):
        self.file.touch(0o600)
        self.file.write_text(json.dumps(self.data), "utf-8")
        self.changed()

    def signed_in(self):
        return bool(self.data.get("refresh"))

    def set_app(self, client, secret):
        if not re.fullmatch(r"[\w.-]{10,200}\.apps\.googleusercontent\.com", client) or not re.fullmatch(r"[\w-]{10,100}", secret):
            raise ValueError("bad keys")
        with self.lock:
            self.data, self.wait, self.token, self.error = {"id": client, "secret": secret}, None, "", ""
            self.save()

    def report(self):
        with self.lock:
            w = self.wait if self.wait and time.time() < self.wait["until"] else None
            r = {"state": "ok" if self.signed_in() else "wait" if w else "none" if self.data.get("id") else "keys", "name": self.data.get("name", ""), "error": self.error}
            return {**r, "code": w["code"], "url": w["url"]} if w else r

    def begin(self):
        with self.lock:
            r = self.report()
            if r["state"] != "none":
                return r
            st, j = request(OAUTH + "/device/code", {"client_id": self.data["id"], "scope": SCOPE})
            if st != 200:
                self.error = "Google không nhận mã ứng dụng. Kiểm tra Client ID và loại TVs and Limited Input devices."
                return self.report()
            self.error = ""
            self.wait = {"code": j["user_code"], "url": j.get("verification_url") or j["verification_uri"], "until": time.time() + int(j["expires_in"])}
            threading.Thread(target=self.poll, args=(self.wait, j["device_code"], int(j.get("interval", 5))), daemon=True).start()
            return self.report()

    def poll(self, mine, device_code, pause):
        while time.time() < mine["until"]:
            time.sleep(pause)
            if self.wait is not mine:
                return
            try:
                st, j = request(OAUTH + "/token", {"client_id": self.data["id"], "client_secret": self.data["secret"], "device_code": device_code,
                                                   "grant_type": "urn:ietf:params:oauth:grant-type:device_code"})
            except OSError:
                continue
            why = j.get("error")
            if why == "authorization_pending":
                continue
            if why == "slow_down":
                pause += 5
                continue
            with self.lock:
                if self.wait is not mine:
                    return
                self.wait = None
                if st != 200 or not j.get("refresh_token"):
                    self.error = "Bạn đã từ chối trên trang Google." if why == "access_denied" else "Google không cho đăng nhập. Kiểm tra Client Secret."
                    return
                self.token, self.until = j["access_token"], time.time() + j["expires_in"] - 60
                self.data["refresh"] = j["refresh_token"]
                self.data["name"] = "YouTube"
                self.save()
            try:
                self.data["name"] = self.api("channels", part="snippet", mine="true")["items"][0]["snippet"]["title"]
                self.save()
            except (OSError, ValueError, KeyError, IndexError):
                pass  # an account without a channel has no name here
            return
        with self.lock:
            if self.wait is mine:
                self.wait = None

    def logout(self):
        with self.lock:
            old = self.data.pop("refresh", "")
            self.data.pop("name", None)
            self.token, self.wait, self.error = "", None, ""
            self.save()
        if old:
            try:
                request(OAUTH + "/revoke", {"token": old})
            except OSError:
                pass  # forgotten here in any case

    def access(self, fresh=False):
        with self.lock:
            if self.token and time.time() < self.until and not fresh:
                return self.token
            if not self.signed_in():
                raise ValueError("Hãy đăng nhập YouTube trước")
            st, j = request(OAUTH + "/token", {"client_id": self.data["id"], "client_secret": self.data["secret"], "refresh_token": self.data["refresh"], "grant_type": "refresh_token"})
            if st in (400, 401):
                self.data.pop("refresh", None)
                self.error = AGAIN
                self.save()
                raise ValueError(AGAIN)
            if st != 200:
                raise OSError(f"Google token {st}")
            self.token, self.until = j["access_token"], time.time() + j["expires_in"] - 60
            return self.token

    def api(self, path, **q):
        url = f"{API}/{path}?" + urllib.parse.urlencode(q)
        st, j = request(url, token=self.access())
        if st == 401:
            st, j = request(url, token=self.access(True))
        if st != 200:
            why = str(((j.get("error") or {}).get("errors") or [{}])[0].get("reason"))
            if why == "quotaExceeded":
                raise ValueError("Đã hết lượt gọi YouTube của hôm nay")
            if why in ("accessNotConfigured", "SERVICE_DISABLED"):
                raise ValueError("Chưa bật YouTube Data API v3 trong Google Cloud")
            raise OSError(f"YouTube {st} {why}")
        return j

    def pages(self, path, most, **q):
        out, more = [], ""
        while len(out) < most:
            j = self.api(path, maxResults=50, **q, **({"pageToken": more} if more else {}))
            out += j.get("items", [])
            more = j.get("nextPageToken")
            if not more:
                break
        return out[:most]

    # ---- lists: the same shape as the other catalogues ----

    def songs(self, rows):
        """playlistItems, without deleted and private videos; the lengths come from a second question."""
        rows = [r["snippet"] for r in rows if r["snippet"].get("videoOwnerChannelTitle")]
        ids = [r["resourceId"]["videoId"] for r in rows]
        parts = [ids[i:i + 50] for i in range(0, len(ids), 50)]
        length = {v["id"]: seconds(v["contentDetails"].get("duration", "")) for part in pool.map(lambda p: self.api("videos", part="contentDetails", id=",".join(p), maxResults=50)["items"], parts) for v in part}
        return [{"id": i, "title": r["title"], "artist": r["videoOwnerChannelTitle"], "duration": length[i]} for i, r in zip(ids, rows) if i in length]

    def playlist(self, pid, most=300):
        return self.songs(self.pages("playlistItems", most, part="snippet", playlistId=pid))

    def playlists(self):
        return [{"id": p["id"], "title": p["snippet"]["title"], "artist": f"{p['contentDetails']['itemCount']} video", "duration": 0, "list": True}
                for p in self.pages("playlists", 100, part="snippet,contentDetails", mine="true")]

    def subscriptions(self):
        """The newest videos of the channels followed."""
        channels = [s["snippet"]["resourceId"]["channelId"] for s in self.pages("subscriptions", 50, part="snippet", mine="true", order="relevance")]

        def newest(c):
            try:
                return self.api("playlistItems", part="snippet", playlistId="UU" + c[2:], maxResults=5)["items"]
            except OSError:  # a channel without videos
                return []
        rows = [r for part in pool.map(newest, channels[:30]) for r in part]
        return self.songs(sorted(rows, key=lambda r: r["snippet"]["publishedAt"], reverse=True))


def seconds(iso):
    m = re.fullmatch(r"P(?:(\d+)D)?T?(?:(\d+)H)?(?:(\d+)M)?(?:(\d+)S)?", iso)
    d, h, mi, s = (int(x or 0) for x in m.groups()) if m else (0, 0, 0, 0)
    return d * 86400 + h * 3600 + mi * 60 + s
