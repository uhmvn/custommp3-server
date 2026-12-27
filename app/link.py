"""What the CustomMP3 device and this server share: a key made from the 10 digit code, and the way they find each other.

Request  (UDP broadcast, port 8766):  "CM3?" nonce[16] mac[16]           mac = HMAC-SHA256(key, "find" nonce)
Answer:                               "CM3!" http-port[2] mac[16]         mac = HMAC-SHA256(key, "here" nonce http-port)
Nobody without the code gets an answer, and the device accepts no server without the code.
"""
import hashlib
import hmac
import socket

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
