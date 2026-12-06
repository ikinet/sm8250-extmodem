#!/usr/bin/env python3
"""手工跑一次 AT+CMGS，把每一步的原始字节和耗时都打出来。

用法: cmgs-probe.py <PDU_HEX> <TPDU_LEN> [等结果码的秒数]

存在的理由：lmi-sms 发出去只拿到 "\r\n> \r\n" 就超时了，没有 +CMGS 也没有
错误码。需要分清是「模组在等网络」还是「AT 解析器卡住」，所以每一步都单独
打印，最后再补一个裸 AT 看解析器还活着没有。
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
        try:
            d = os.read(fd, 4096)
        except OSError as e:
            return out + ("<<%s>>" % e).encode()
        if not d:
            break
        out += d
    return out


def step(fd, data, label, window=5.0):
    t0 = time.time()
    os.write(fd, data)
    r = drain(fd, window)
    print("t=%5.1f > %s" % (time.time() - t0, label), flush=True)
    print("t=%5.1f < %r" % (time.time() - t0, r), flush=True)
    return r


def main():
    pdu = sys.argv[1]
    tpdu_len = int(sys.argv[2])
    wait = float(sys.argv[3]) if len(sys.argv) > 3 else 120.0

    fd = os.open(DEV, os.O_RDWR | os.O_NONBLOCK)
    time.sleep(0.1)
    drain(fd, 0.1)

    step(fd, b"AT\r", "AT", 3)
    step(fd, b"AT+CMEE=2\r", "AT+CMEE=2 (详细错误)", 3)
    cscs = os.environ.get("PROBE_CSCS", "GSM")
    if cscs:
        step(fd, ('AT+CSCS="%s"\r' % cscs).encode(), "AT+CSCS=%s" % cscs, 3)
    csmp = os.environ.get("PROBE_CSMP", "17,167,0,0")
    if csmp:
        step(fd, ("AT+CSMP=%s\r" % csmp).encode(), "AT+CSMP=%s" % csmp, 3)
    step(fd, b"AT+CMGF=0\r", "AT+CMGF=0", 3)
    step(fd, b"AT+CSCA?\r", "AT+CSCA?", 3)
    step(fd, b"AT+CSMP?\r", "AT+CSMP?", 3)
    step(fd, ("AT+CMGS=%d\r" % tpdu_len).encode(), "AT+CMGS=%d" % tpdu_len, 5)
    step(fd, pdu.encode() + b"\x1a", "PDU+^Z (等 %ds)" % wait, wait)
    step(fd, b"AT\r", "AT (解析器还活着?)", 3)
    os.close(fd)


if __name__ == "__main__":
    main()
