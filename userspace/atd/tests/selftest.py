#!/usr/bin/env python3
"""Self-test for lmi-atd against a fake modem (no device needed).

    python3 tests/selftest.py

Creates a pty pair, lets lmi-atd open the slave as if it were /dev/wwan0at0,
and answers AT commands from the master side.  Covers: single command, batch
with the CMGS prompt, URC splitting, the pty front-end and timeout recovery.
"""

import json
import os
import pty
import socket
import subprocess
import sys
import tempfile
import threading
import time
import tty

HERE = os.path.dirname(os.path.abspath(__file__))
ATD = os.path.join(os.path.dirname(HERE), "lmi-atd")

fails = []


def check(name, cond, detail=""):
    print("%s %s%s" % ("ok  " if cond else "FAIL", name,
                       ("  " + detail) if detail and not cond else ""))
    if not cond:
        fails.append(name)


class FakeModem(threading.Thread):
    def __init__(self, master):
        super().__init__(daemon=True)
        self.m = master
        self.buf = b""
        self.body_mode = False
        self.body = b""
        self.seen = []
        self.inject_urc = None

    def send(self, s):
        os.write(self.m, s.encode())

    def run(self):
        while True:
            try:
                d = os.read(self.m, 4096)
            except OSError:
                return
            if not d:
                return
            self.buf += d
            while True:
                if self.body_mode:
                    i = self.buf.find(b"\x1a")
                    if i < 0:
                        break
                    body = self.buf[:i]
                    self.buf = self.buf[i + 1:]
                    self.body_mode = False
                    self.seen.append(("BODY", body.decode(errors="replace")))
                    self.send("\r\n+CMGS: 7\r\n\r\nOK\r\n")
                    continue
                j = self.buf.find(b"\r")
                if j < 0:
                    break
                line = self.buf[:j].decode(errors="replace")
                self.buf = self.buf[j + 1:]
                if not line:
                    continue
                self.seen.append(("CMD", line))
                self.answer(line)

    def answer(self, line):
        up = line.upper()
        if up == "AT":
            self.send("\r\nOK\r\n")
        elif up.startswith("AT+CSCS") or up.startswith("AT+CMGF") \
                or up.startswith("AT+CNMI") or up.startswith("AT+CSMP"):
            self.send("\r\nOK\r\n")
        elif up == "AT+CSQ":
            self.send("\r\n+CSQ: 24,99\r\n\r\nOK\r\n")
        elif up == "AT+CREG?":
            # The answer shares the +CREG: prefix with the URC of the same name.
            self.send('\r\n+CREG: 2,1,"410D","510B61F",7\r\n\r\nOK\r\n')
        elif up == "AT+CMGL=4":
            if self.inject_urc:
                self.send("\r\n%s\r\n" % self.inject_urc)
                self.inject_urc = None
            self.send("\r\nOK\r\n")
        elif up.startswith("AT+CMGS"):
            self.send("\r\n> ")
            self.body_mode = True
        elif up == "AT+SLOW":
            pass                     # never answers: exercises the timeout path
        else:
            self.send("\r\nERROR\r\n")


def rpc(sock, req, timeout=30):
    s = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    s.settimeout(timeout)
    s.connect(sock)
    s.sendall((json.dumps(req) + "\n").encode())
    buf = b""
    while not buf.endswith(b"\n"):
        d = s.recv(65536)
        if not d:
            break
        buf += d
    s.close()
    return json.loads(buf.decode())


def check_backoff():
    """退避只能靠「模组回答」清零，不能靠「端口打开」清零。

    回归点（2026-12-06）：serve() 曾在 open_port() 成功后把 reopen_fails 清 0，
    于是「端口开得起来、模组不应答」这种故障每轮都是 fail #1（10 s），指数退避
    永远升不上去 —— 而这恰好是把 PCIe 链路打塌的那种故障形状（实测 75 s 内重开
    5 次，全部 fail #1）。这里用 FIFO 当设备：open 永远成功，读永远没有数据。
    """
    import importlib.machinery
    import importlib.util
    import types

    tmp = tempfile.mkdtemp(prefix="lmi-atd-backoff-")
    dev = os.path.join(tmp, "wwan0at0")
    os.mkfifo(dev)

    # 文件名没有 .py，必须显式给 loader，否则 spec 是 None。
    loader = importlib.machinery.SourceFileLoader("lmi_atd", ATD)
    spec = importlib.util.spec_from_loader("lmi_atd", loader)
    mod = importlib.util.module_from_spec(spec)
    loader.exec_module(mod)
    mod.CONF["dev"] = dev
    mod.INIT = []                       # 不让 init 命令自己制造超时

    b = mod.Broker()
    try:
        check("backoff: starts at 0", b.reopen_fails == 0)

        # 让真实的主循环自己去开端口：只有经过 serve() 才能覆盖「开成功后清零」
        # 这个回归点。把退避缩短到 0.1 s 起步，测试才跑得动。
        mod.REOPEN_BASE, mod.REOPEN_MAX = 0.1, 0.4
        mod.CONF["pty"] = os.path.join(tmp, "lmi-at")
        threading.Thread(target=b.serve, daemon=True).start()

        def wait_open(timeout=3.0):
            end = time.time() + timeout
            while time.time() < end:
                if b.fd is not None:
                    return True
                time.sleep(0.02)
            return False

        check("backoff: port opens", wait_open())

        b.close_port("t1")
        check("backoff: first failure = 1", b.reopen_fails == 1, str(b.reopen_fails))
        check("backoff: serve reopens", wait_open())
        check("backoff: open does not clear", b.reopen_fails == 1, str(b.reopen_fails))

        b.close_port("t2")
        check("backoff: serve reopens again", wait_open())
        check("backoff: second failure = 2", b.reopen_fails == 2, str(b.reopen_fails))

        # 序列本身（恢复默认量级，只算不睡）
        mod.REOPEN_BASE, mod.REOPEN_MAX = 10.0, 300.0
        b.reopen_fails = 0
        delays = []
        for _ in range(7):
            before = time.time()
            b._backoff()
            delays.append(int(round(b.next_open - before)))
        check("backoff: 10/20/40/80/160/300/300",
              delays == [10, 20, 40, 80, 160, 300, 300], str(delays))

        t = types.SimpleNamespace(i=0, steps=[{"cmd": "AT"}], lines=[],
                                  results=[], event=threading.Event(),
                                  ok=None, code=None, error=None)
        b._finish(t, True, "OK", None)
        check("backoff: real answer clears", b.reopen_fails == 0, str(b.reopen_fails))

        b.close_port("t4")              # 运行中：照常排下一次重开
        check("backoff: close while running schedules", b.reopen_fails == 1,
              str(b.reopen_fails))
        b.running = False
        b.close_port("shutdown")        # 退出时不再排
        check("backoff: shutdown does not schedule", b.reopen_fails == 1,
              str(b.reopen_fails))
    finally:
        b.running = False


def main():
    tmp = tempfile.mkdtemp(prefix="lmi-atd-test-")
    master, slave = pty.openpty()
    tty.setraw(slave)
    dev = os.ttyname(slave)
    sock = os.path.join(tmp, "at.sock")
    pty_link = os.path.join(tmp, "lmi-at")
    conf = os.path.join(tmp, "atd.conf")
    with open(conf, "w") as f:
        f.write("dev=%s\nsock=%s\npty=%s\n" % (dev, sock, pty_link))

    modem = FakeModem(master)
    modem.start()

    env = dict(os.environ, LMI_ATD_CONF=conf)
    proc = subprocess.Popen([sys.executable, ATD], env=env,
                            stderr=subprocess.PIPE)
    try:
        for _ in range(50):
            if os.path.exists(sock):
                break
            time.sleep(0.1)

        # 1. single command
        r = rpc(sock, {"op": "at", "cmd": "AT+CSQ", "timeout": 3})
        check("at: ok", r.get("ok") and r.get("code") == "OK", str(r))
        check("at: payload", "+CSQ: 24,99" in (r.get("lines") or []), str(r))

        # 2. batch with the CMGS prompt
        r = rpc(sock, {"op": "batch", "steps": [
            {"cmd": 'AT+CSCS="GSM"', "timeout": 3},
            {"cmd": "AT+CMGF=1", "timeout": 3},
            {"cmd": 'AT+CMGS="13800138000"', "body": "hello\x1a", "timeout": 10},
        ], "restore": [{"cmd": "AT+CMGF=0"}]})
        check("batch: ok", r.get("ok"), str(r))
        check("batch: cmgs ref",
              any("+CMGS: 7" in (x.get("lines") or []) for x in r.get("results", [])),
              str(r))
        check("batch: body delivered", ("BODY", "hello") in modem.seen,
              str(modem.seen[-4:]))

        # 3. URC splitting: the modem mixes +CMTI into the CMGL response
        sub = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        sub.settimeout(10)
        sub.connect(sock)
        sub.sendall(b'{"op":"subscribe"}\n')
        hello = sub.recv(4096)
        check("subscribe: ack", b"subscribed" in hello, hello[:80].decode(errors="replace"))

        modem.inject_urc = '+CMTI: "ME",3'
        r = rpc(sock, {"op": "at", "cmd": "AT+CMGL=4", "timeout": 5})
        lines = r.get("lines") or []
        check("urc: not in response", all("+CMTI" not in ln for ln in lines), str(lines))
        got = b""
        end = time.time() + 5
        while time.time() < end and b"+CMTI" not in got:
            got += sub.recv(4096)
        urcs = []
        for ln in got.decode(errors="replace").splitlines():
            try:
                m = json.loads(ln)
            except ValueError:
                continue
            if "urc" in m:
                urcs.append(m["urc"])
        check("urc: broadcast", '+CMTI: "ME",3' in urcs, str(urcs))

        # 3b. A query whose answer shares the URC prefix must reach the caller.
        # M413: +CREG: was always classified as a URC, so AT+CREG? came back as
        # a bare OK and ModemManager never saw a registration answer.
        r = rpc(sock, {"op": "at", "cmd": "AT+CREG?", "timeout": 5})
        lines = r.get("lines") or []
        check("reg: answer kept", any("+CREG: 2,1" in ln for ln in lines), str(lines))
        got = b""
        sub.settimeout(1.5)
        try:
            while True:
                d = sub.recv(4096)
                if not d:
                    break
                got += d
        except socket.timeout:
            pass
        check("reg: not broadcast", b"+CREG" not in got, got[:120].decode(errors="replace"))
        sub.close()

        # 4. pty front-end
        fd = os.open(pty_link, os.O_RDWR | os.O_NOCTTY | os.O_NONBLOCK)
        time.sleep(0.2)
        os.write(fd, b"AT+CSQ\r")
        out = b""
        end = time.time() + 5
        while time.time() < end and b"OK" not in out:
            try:
                out += os.read(fd, 4096)
            except OSError:
                time.sleep(0.05)
        check("pty: response", b"+CSQ: 24,99" in out and b"OK" in out,
              out[:120].decode(errors="replace"))
        os.close(fd)

        # 5. timeout -> AT probe -> still alive
        r = rpc(sock, {"op": "at", "cmd": "AT+SLOW", "timeout": 1})
        check("timeout: reported", (not r.get("ok")) and r.get("error") == "timeout", str(r))
        time.sleep(0.5)
        r = rpc(sock, {"op": "status"})
        check("timeout: port still alive", r.get("alive"), str(r))
        r = rpc(sock, {"op": "at", "cmd": "AT+CSQ", "timeout": 3})
        check("timeout: recovers", r.get("ok"), str(r))

        # 6. deny list
        r = rpc(sock, {"op": "at", "cmd": "ATD*99#", "timeout": 3})
        check("deny: refused", (not r.get("ok")) and r.get("code") == "ERROR", str(r))
        check("deny: not sent", ("CMD", "ATD*99#") not in modem.seen)
    finally:
        proc.terminate()
        try:
            proc.wait(5)
        except subprocess.TimeoutExpired:
            proc.kill()
        err = proc.stderr.read().decode(errors="replace") if proc.stderr else ""
        if fails:
            print("\n--- lmi-atd log ---\n" + err[-3000:])

    # 7. reopen backoff（不依赖子进程，直接对 Broker 断言）
    check_backoff()

    print("\n%d failure(s)" % len(fails))
    return 1 if fails else 0


if __name__ == "__main__":
    sys.exit(main())
