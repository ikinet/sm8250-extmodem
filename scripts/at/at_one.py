#!/usr/bin/env python3
"""Send one AT command to the DUN port and print everything it answers.

usage: at_one.py <dev> "<cmd>" [reply_window]

Waits for AMSS's AT parser first: the node appears the instant the EE flips but
the parser only answers about 30 s later, and until then writes return b''.
"""
import os
import select
import sys
import time

dev = sys.argv[1] if len(sys.argv) > 1 else "/dev/wwan0at0"
cmd = sys.argv[2] if len(sys.argv) > 2 else "AT\r"
window = float(sys.argv[3]) if len(sys.argv) > 3 else 6.0
t0 = time.time()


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


fd = None
for n in range(150):
    if fd is None:
        try:
            fd = os.open(dev, os.O_RDWR | os.O_NONBLOCK)
            time.sleep(0.1)
            drain(fd, 0.1)
        except OSError:
            fd = None
            time.sleep(1)
            continue
    try:
        os.write(fd, b"AT\r")
    except OSError:
        try:
            os.close(fd)
        except OSError:
            pass
        fd = None
        time.sleep(1)
        continue
    if b"OK" in drain(fd, 0.8):
        print("t=%5.1f AT ready after %ds" % (time.time() - t0, n + 1))
        break
    time.sleep(0.2)
else:
    print("AT never answered")
    sys.exit(1)

if isinstance(cmd, str):
    # f3-run.sh passes the command through two levels of shell quoting, so what
    # arrives is the literal text "AT+CFUN=1\r"; turn the escapes back into the
    # bytes the modem expects (M215: a literal backslash-r is answered ERROR).
    if "\\" in cmd:
        cmd = cmd.encode().decode("unicode_escape")
    # "A|B" sends two commands in order with the same reply window each. M238
    # needs CFUN=1 followed by COPS=2 (radio on, no attach) and the modem only
    # accepts one command per write on this port.
    cmds = [c for c in (x.strip() for x in cmd.split("|")) if c]
else:
    cmds = [cmd]

for c in cmds:
    # "WAIT:n" is not a command, it is a gap: it lets one round say "RF on for n
    # seconds, then flight mode" without a second process racing for the AT port.
    # The port tolerates one writer only, and the sleep has to be measured from
    # the modem's own OK, not from some host-side timer that drifted.
    if isinstance(c, str) and c.upper().startswith("WAIT:"):
        try:
            gap = float(c.split(":", 1)[1])
        except ValueError:
            gap = 0.0
        print("t=%5.1f .. wait %.1fs" % (time.time() - t0, gap))
        sys.stdout.flush()
        time.sleep(gap)
        continue
    if isinstance(c, str) and not c.endswith("\r"):
        c += "\r"
    print("t=%5.1f > %r" % (time.time() - t0, c))
    try:
        os.write(fd, c.encode() if isinstance(c, str) else c)
    except OSError as e:
        print("write failed: %s" % e)
        sys.exit(1)
    d = drain(fd, window)
    print("t=%5.1f < %r" % (time.time() - t0, d))
    if len(cmds) > 1:
        time.sleep(2)
try:
    os.close(fd)
except OSError:
    pass
