#!/usr/bin/env python3
"""同一会话里：CMGF=1 → CMGS="号码" → 文本 → ^Z，看每一步原始响应。

用法: text-sms.py <号码> <文本>
"""
import os
import select
import sys
import time

DEV = os.environ.get("LMI_SMS_AT", "/dev/wwan0at0")


def drain(fd, t):
    out = b""
    end = time.time() + t
    while time.time() < end:
        r, _, _ = select.select([fd], [], [], 0.1)
        if not r:
            continue
        d = os.read(fd, 4096)
        if d:
            out += d
    return out


def step(fd, data, label, window=4.0):
    t0 = time.time()
    os.write(fd, data)
    r = drain(fd, window)
    print("t=%5.1f > %-24s < %r" % (time.time() - t0, label, r), flush=True)
    return r


def main():
    to = sys.argv[1]
    text = sys.argv[2]
    fd = os.open(DEV, os.O_RDWR | os.O_NONBLOCK)
    time.sleep(0.1)
    drain(fd, 0.2)

    step(fd, b"AT\r", "AT", 3)
    step(fd, b"AT+CMEE=2\r", "CMEE=2", 3)
    # CSCS 必须是 GSM/IRA：复位后默认是 UCS2，模组会把 CMGS 的号码字符串
    # 当成 UCS2 十六进制解释，"13900139000" 奇数长度 → 直接 ERROR（M359）。
    step(fd, b'AT+CSCS="GSM"\r', "CSCS=GSM", 3)
    step(fd, b"AT+CMGF=1\r", "CMGF=1", 3)
    step(fd, b"AT+CMGF?\r", "CMGF?", 3)
    r = step(fd, ('AT+CMGS="%s"\r' % to).encode(), "CMGS=%s" % to, 5)
    if b">" not in r:
        os.close(fd)
        return
    step(fd, text.encode() + b"\x1a", "text+^Z", 60)
    step(fd, b"AT\r", "AT", 3)
    os.close(fd)


if __name__ == "__main__":
    main()
