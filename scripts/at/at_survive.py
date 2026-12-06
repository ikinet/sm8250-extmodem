#!/usr/bin/env python3
"""Measure how long the AMSS stays reachable after `AT+CFUN=1`.

M217 saw 5-30 s, M218 saw 2 min 03 s, and the first survive-ab batch saw the
wwan node vanish 5-6 s after CFUN=1 with EIO -> ENODEV in 4 of 6 rounds. That
last observation is the reason this script exists in this shape: on this modem
"the node went away" and "the modem died" are *not* the same event. Android's
own log shows the first AMSS boot asserting ~1.8 s after QMI comes up and then
recovering through a subsystem restart, so the node disappearing is expected
and the question is whether it comes back.

So the loop treats EIO as "port gone, start a stopwatch", keeps trying to
reopen for `--grace` seconds, and only calls it dead when the port does not
return. Everything is reported in one machine readable line:

    RESULT survived=61.0 polls=11 gaps=1 gap_at=5.6 back_after=9.3 dead=0

usage: at_survive.py [dev] [maxsecs] [interval] [--grace SECS]

`AT+CGACT?` / `AT+CGDCONT?` are never sent: the run that asked them lost the
port 1.5 s later (M217).
"""
import os
import select
import sys
import time

args = list(sys.argv[1:])
grace = 60.0
if "--grace" in args:
    i = args.index("--grace")
    grace = float(args[i + 1])
    del args[i:i + 2]
dev = args[0] if len(args) > 0 else "/dev/wwan0at0"
maxsecs = float(args[1]) if len(args) > 1 else 180.0
interval = float(args[2]) if len(args) > 2 else 5.0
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


def open_ready(deadline):
    """Return an fd whose AT parser answers, or None once `deadline` passes."""
    while time.time() < deadline:
        try:
            fd = os.open(dev, os.O_RDWR | os.O_NONBLOCK)
        except OSError:
            time.sleep(0.5)
            continue
        time.sleep(0.1)
        drain(fd, 0.1)
        try:
            os.write(fd, b"AT\r")
        except OSError:
            os.close(fd)
            time.sleep(0.5)
            continue
        if b"OK" in drain(fd, 0.8):
            return fd
        os.close(fd)
        time.sleep(0.5)
    return None


fd = open_ready(t0 + 150)
if fd is None:
    print("RESULT survived=0 polls=0 gaps=0 dead=1 note=no-at", flush=True)
    sys.exit(1)
say("AT ready")

os.write(fd, b"AT+CFUN=1\r")
r = drain(fd, 12.0)
say("CFUN=1 -> %r" % r)
if b"OK" not in r:
    print("RESULT survived=0 polls=0 gaps=0 dead=1 note=cfun-failed", flush=True)
    sys.exit(1)

t_up = time.time()
polls = 0
gaps = 0
gap_at = []
back_after = []
dead = 0
last = b""
queries = ["AT+CFUN?", "AT+CSQ", "AT+CREG?"]
while time.time() - t0 < maxsecs:
    q = queries[polls % len(queries)]
    try:
        os.write(fd, q.encode() + b"\r")
        r = drain(fd, 1.5)
    except OSError as e:
        r = ("<<%s>>" % e).encode()
    polls += 1
    if b"<<" in r:
        gaps += 1
        g = time.time() - t_up
        gap_at.append(round(g, 1))
        say("%-10s port gone at t=%.1f (%r)" % (q, g, r))
        try:
            os.close(fd)
        except OSError:
            pass
        fd = open_ready(time.time() + grace)
        if fd is None:
            say("port did not come back within %.0fs" % grace)
            dead = 1
            break
        b = time.time() - t_up
        back_after.append(round(b, 1))
        say("port back after %.1fs" % b)
        continue
    say("%-10s %r" % (q, r))
    last = r
    if b"OK" not in r and b"ERROR" not in r:
        say("no final response, treating as gone")
        gaps += 1
        gap_at.append(round(time.time() - t_up, 1))
        try:
            os.close(fd)
        except OSError:
            pass
        fd = open_ready(time.time() + grace)
        if fd is None:
            dead = 1
            break
        back_after.append(round(time.time() - t_up, 1))
        continue
    time.sleep(interval)

print("RESULT survived=%.1f polls=%d gaps=%d gap_at=%s back_after=%s dead=%d last=%r"
      % (time.time() - t_up, polls, gaps, gap_at, back_after, dead, last[-60:]),
      flush=True)
