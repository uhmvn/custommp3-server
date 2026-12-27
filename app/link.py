"""What the CustomMP3 device and this server say to each other. The code and the keys never travel in the open.

1. Finding each other at home, with a key made from the 10 digit code:

Request  (UDP broadcast, port 8766):  "CM3?" nonce[16] mac[16]           mac = HMAC-SHA256(key, "find" nonce)
Answer:                               "CM3!" http-port[2] mac[16]         mac = HMAC-SHA256(key, "here" nonce http-port)
Nobody without the code gets an answer, and the device accepts no server without the code.

2. One login packet after each connection to the internet:  POST /hello {"with": "code" or "key", "nonce": n, "mac": MAC(K, "login" n)}
   K is the code's key (only accepted from inside the home) or the 32 byte key that the first login handed over.
   Answer: {"nonce": m, "sid": id, "away": address for outside the home, "key": x, "mac": MAC(S, "welcome" sid x away)}
   S = HMAC(K, "session" n m). With "code", x is the long key XOR HMAC(S, "key"); otherwise it is empty.

3. Every request after that carries one short header instead of a password:
   X-CM: sid.counter.MAC(S, method " " path "\n" counter "\n" body)      a counter works once
MAC is the first 16 bytes of HMAC-SHA256. Bytes are written as hex in JSON and headers.
"""
import hashlib
import hmac
import secrets
import socket
import threading
from collections import OrderedDict

UDP_PORT = 8766


def derive(code):
    return hashlib.pbkdf2_hmac("sha256", code.encode(), b"CustomMP3 server v1", 20000)


def mac(key, *parts):
    return hmac.new(key, b"".join(parts), hashlib.sha256).digest()[:16]


def answer(key, data, port):
    if len(data) != 36 or data[:4] != b"CM3?" or not hmac.compare_digest(data[20:], mac(key, b"find", data[4:20])):
        return None
    p = port.to_bytes(2, "big")
    return b"CM3!" + p + mac(key, b"here", data[4:20], p)


class Logins:
    """The server's side of steps 2 and 3."""

    def __init__(self, code_key, long_key):
        self.keys = {"code": code_key, "key": long_key}
        self.lock = threading.Lock()
        self.used = OrderedDict()      # nonces: a copied login packet is worth nothing
        self.sessions = OrderedDict()  # sid: [key, highest counter, counters seen]

    def hello(self, msg, away, outside):
        how, nonce = str(msg.get("with")), bytes.fromhex(str(msg.get("nonce")))
        key = self.keys.get(how)
        if not key or len(nonce) != 16 or (how == "code" and outside):
            return None
        if not hmac.compare_digest(bytes.fromhex(str(msg.get("mac"))), mac(key, b"login", nonce)):
            return None
        mine, sid = secrets.token_bytes(16), secrets.token_hex(4)
        s = hmac.new(key, b"session" + nonce + mine, hashlib.sha256).digest()
        with self.lock:
            if nonce in self.used:
                return None
            self.used[nonce] = self.sessions[sid] = [s, 0, set()]
            while len(self.used) > 5000:
                self.used.popitem(last=False)
            while len(self.sessions) > 32:
                self.sessions.popitem(last=False)
        x = xor(self.keys["key"], hmac.new(s, b"key", hashlib.sha256).digest()).hex() if how == "code" else ""
        return {"nonce": mine.hex(), "sid": sid, "away": away, "key": x, "mac": mac(s, b"welcome", (sid + x + away).encode()).hex()}

    def check(self, header, method, path, body=b""):
        try:
            sid, count, sign = header.split(".")
            n, sign = int(count), bytes.fromhex(sign)
        except ValueError:
            return False
        with self.lock:
            s = self.sessions.get(sid)
            if not s or not hmac.compare_digest(sign, request_mac(s[0], method, path, count, body)) or n <= s[1] - 200 or n in s[2]:
                return False
            s[1] = max(s[1], n)
            s[2] = {c for c in s[2] if c > s[1] - 200} | {n}
            return True

    def forget(self):
        """Makes the device log in again, which tells it the new address."""
        with self.lock:
            self.sessions.clear()


def xor(a, b):
    return bytes(x ^ y for x, y in zip(a, b))


def request_mac(s, method, path, count, body=b""):
    return mac(s, f"{method} {path}\n{count}\n".encode(), body)


class Client:
    """The device's side, for tests. send(path, body, headers) returns (status, JSON)."""

    def __init__(self, send, key, how="code"):
        self.send, self.key, self.how, self.count = send, key, how, 0

    def login(self, nonce=None):
        n = nonce or secrets.token_bytes(16)
        st, r = self.send("/hello", {"with": self.how, "nonce": n.hex(), "mac": mac(self.key, b"login", n).hex()}, {})
        if st == 200:
            s = hmac.new(self.key, b"session" + n + bytes.fromhex(r["nonce"]), hashlib.sha256).digest()
            assert r["mac"] == mac(s, b"welcome", (r["sid"] + r["key"] + r["away"]).encode()).hex()
            self.sid, self.s, self.away = r["sid"], s, r["away"]
            if r["key"]:
                self.long = xor(bytes.fromhex(r["key"]), hmac.new(s, b"key", hashlib.sha256).digest())
        return st

    def sign(self, method, path, body=b""):
        self.count += 1
        return {"X-CM": f"{self.sid}.{self.count}.{request_mac(self.s, method, path, self.count, body).hex()}"}


def serve(key, port, host="0.0.0.0"):
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
        s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        s.bind((host, UDP_PORT))
        while True:
            try:
                data, who = s.recvfrom(64)
                r = answer(key, data, port)
                if r:
                    s.sendto(r, who)
            except OSError:  # a longer packet, or a sender that has gone
                pass


def find(key, nonce, host="255.255.255.255", timeout=3):
    """The device's side, for tests: (address, http port) or None."""
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
        s.setsockopt(socket.SOL_SOCKET, socket.SO_BROADCAST, 1)
        s.settimeout(timeout)
        s.sendto(b"CM3?" + nonce + mac(key, b"find", nonce), (host, UDP_PORT))
        try:
            data, who = s.recvfrom(64)
        except OSError:
            return None
        if len(data) == 22 and data[:4] == b"CM3!" and hmac.compare_digest(data[6:], mac(key, b"here", nonce, data[4:6])):
            return who[0], int.from_bytes(data[4:6], "big")
