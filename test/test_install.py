"""Runs install.sh on a real Linux with Docker, typing the code at the terminal. Changes the machine: for test machines only."""
import os, pty, select, subprocess, sys, time, urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "app"))
import link

fails = []


def check(n, ok):
    print("PASS" if ok else "FAIL", n, flush=True)
    if not ok:
        fails.append(n)


def run(args="", typed=()):
    """The same way as curl ... | sudo sh, with a terminal for the question."""
    pid, fd = pty.fork()
    if pid == 0:
        os.execvp("bash", ["bash", "-c", f"cat {ROOT}/install.sh | sudo CM_SRC={ROOT} sh -s -- {args}"])
    out, typed, end = "", list(typed), time.time() + 240
    while time.time() < end:
        if select.select([fd], [], [], 1)[0]:
            try:
                b = os.read(fd, 4096)
            except OSError:
                break
            if not b:
                break
            out += b.decode("utf-8", "replace")
            if typed and out.count("Nhập mã 10 số: ") > run.asked:
                run.asked += 1
                os.write(fd, typed.pop(0).encode() + b"\n")
    run.asked = 0
    print(out, flush=True)
    return os.waitstatus_to_exitcode(os.waitpid(pid, 0)[1]), out


run.asked = 0
health = lambda: urllib.request.urlopen("http://127.0.0.1:8765/health", timeout=5).read()
sh = lambda c: subprocess.run(c, shell=True, capture_output=True, text=True).stdout.strip()
code, out = run(typed=["12345", "01234 56789"])
check("installs", code == 0 and b"custommp3-server" in health())
check("asks before the download", 0 < out.find("Nhập mã 10 số") < out.find("Đang tải chương trình"))
check("short code asked again", "thử lại" in out)
check("code is private", sh("sudo stat -c '%a %u' /DATA/AppData/custommp3-server/data/code") == "600 65534")
check("device finds it", link.find(link.derive("0123456789"), os.urandom(16), "127.0.0.1") == ("127.0.0.1", 8765))
check("starts with the machine", sh("docker inspect -f '{{.HostConfig.RestartPolicy.Name}}' custommp3-server") == "unless-stopped")
code, out = run()
check("update asks nothing", code == 0 and "Nhập mã" not in out)
check("browser", subprocess.run([sys.executable, str(ROOT / "test/test_web.py")], env={**os.environ, "SITE": "172.17.0.1"}).returncode == 0)
check("browser only for this machine", sh("docker port custommp3-browser") == "9222/tcp -> 127.0.0.1:9322")
code, out = run("code", ["9876543210"])
check("new code", code == 0 and link.find(link.derive("9876543210"), os.urandom(16), "127.0.0.1") is not None)
check("old code is out", link.find(link.derive("0123456789"), os.urandom(16), "127.0.0.1", 1) is None)
check("status", run("status")[0] == 0)
check("remove", run("remove")[0] == 0 and not sh("docker ps -aq --filter name=custommp3-") and not os.path.exists("/DATA/AppData/custommp3-server"))
print("FAILED: %s" % fails if fails else "ALL PASSED")
sys.exit(bool(fails))
