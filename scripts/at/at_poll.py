#!/usr/bin/env python3
"""Bring the modem online with AT+CFUN=1 and sample what the stack reports.

M217: after the TFTP fix `AT+CFUN=1` answers OK and the AMSS starts the whole
protocol stack (WMS, policyman, LTE RRC, L1, IPA, IPv6 SM). About 33 s later the
F3 stream stops and the modem drops back to SBL. This script keeps the DUN port
open and asks the cheap questions every couple of seconds so the state at the
moment of death is on record.

usage: at_poll.py [dev] [secs]
"""
import os
import select
import sys
import time

dev = sys.argv[1] if len(sys.argv) > 1 else "/dev/wwan0at0"
secs = float(sys.argv[2]) if len(sys.argv) > 2 else 60.0
t0 = time.time()

QUERIES = [
    ("AT+CFUN?", 1.2),
    ("AT+CSQ", 1.2),
    ("AT+CREG?", 1.2),
    ("AT+CGREG?", 1.2),
    ("AT+CGACT?", 1.2),
    ("AT+CGDCONT?", 1.2),
]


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


def open_ready():
    for n in range(150):
        try:
            fd = os.open(dev, os.O_RDWR | os.O_NONBLOCK)
        except OSError:
            time.sleep(1)
            continue
        time.sleep(0.1)
        drain(fd, 0.1)
        try:
            os.write(fd, b"AT\r")
        except OSError:
            os.close(fd)
            time.sleep(1)
            continue
        if b"OK" in drain(fd, 0.8):
            print("t=%5.1f AT ready after %ds" % (time.time() - t0, n + 1),
                  flush=True)
            return fd
        os.close(fd)
        time.sleep(1)
    return None


def say(msg):
    print("t=%5.1f %s" % (time.time() - t0, msg), flush=True)


fd = open_ready()
if fd is None:
    sys.exit("AT never answered")

os.write(fd, b"AT+CFUN=1\r")
say("> AT+CFUN=1")
say("< %r" % drain(fd, 10.0))

while time.time() - t0 < secs:
    for cmd, wait in QUERIES:
        try:
            os.write(fd, cmd.encode() + b"\r")
        except OSError as e:
            say("%-12s write failed: %s" % (cmd, e))
            sys.exit(0)
        r = drain(fd, wait)
        say("%-12s %r" % (cmd, r))
        if b"<<" in r:
            say("port died")
            sys.exit(0)
    time.sleep(2)
