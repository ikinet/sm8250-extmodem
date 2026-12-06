#!/usr/bin/env python3
"""Bring the modem online and submit an SMS before it drops back to SBL.

M217: after the TFTP fix the stack comes up for real:
    AT+CFUN=1 -> OK, AT+CFUN? -> +CFUN: 1, AT+CSQ -> 31,99, AT+CREG? -> 0,1
    AT+CSCA? -> "+8613800000000",145, AT+CPMS? -> "ME",0,11, AT+CMGF=1 -> OK
The AMSS then goes back to SBL 5-30 s later, so the send path is kept short:
CFUN=1, a short settle, CMGF=1, CMGS. `--fast` skips the diagnostic queries.

`AT+CGACT?` / `AT+CGDCONT?` are deliberately never sent: the run that asked them
lost the port 1.5 s later.

usage: at_sms.py [dev] [--to NUM] [--send TEXT] [--fast] [--diag]
"""
import os
import select
import sys
import time

args = list(sys.argv[1:])
dev = "/dev/wwan0at0"
if args and not args[0].startswith("--"):
    dev = args.pop(0)
to = text = None
fast = diag = False
i = 0
while i < len(args):
    if args[i] == "--to":
        to = args[i + 1]
        i += 2
    elif args[i] == "--send":
        text = args[i + 1]
        i += 2
    elif args[i] == "--fast":
        fast = True
        i += 1
    elif args[i] == "--diag":
        diag = True
        i += 1
    else:
        sys.exit("unknown argument %r" % args[i])

t0 = time.time()


def say(msg):
    print("t=%5.1f %s" % (time.time() - t0, msg), flush=True)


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


def cmd(fd, c, wait=1.5, label=None):
    try:
        os.write(fd, c.encode() + b"\r")
    except OSError as e:
        say("%-14s write failed: %s" % (label or c, e))
        return None
    r = drain(fd, wait)
    say("%-14s %r" % (label or c, r))
    return r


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
            say("AT ready after %ds" % (n + 1))
            return fd
        os.close(fd)
        time.sleep(1)
    return None


fd = open_ready()
if fd is None:
    sys.exit("AT never answered")

cmd(fd, "AT+CFUN=1", 12.0)
if fast:
    time.sleep(4.0)
else:
    cmd(fd, "AT+CFUN?")
    cmd(fd, "AT+CSQ")
    cmd(fd, "AT+CREG?")
if diag:
    cmd(fd, "AT+CNUM", 2.0)
    cmd(fd, "AT+CSCA?", 2.0)
    cmd(fd, "AT+CPMS?", 2.0)
cmd(fd, "AT+CMGF=1", 2.0)

if not (to and text):
    sys.exit(0)

for attempt in (1, 2, 3):
    say("submit attempt %d to %s" % (attempt, to))
    try:
        os.write(fd, ('AT+CMGS="%s"\r' % to).encode())
    except OSError as e:
        sys.exit("write failed: %s" % e)
    r = drain(fd, 3.0)
    say("%-14s %r" % ("prompt", r))
    if b">" not in r:
        if b"ERROR" in r and attempt < 3:
            time.sleep(2.0)
            continue
        sys.exit("no '>' prompt, not sending")
    try:
        os.write(fd, text.encode() + b"\x1a")
    except OSError as e:
        sys.exit("write failed: %s" % e)
    r = drain(fd, 25.0)
    say("%-14s %r" % ("+CMGS", r))
    if b"+CMGS:" in r:
        say("SMS submitted")
        break
    if attempt < 3:
        time.sleep(2.0)
