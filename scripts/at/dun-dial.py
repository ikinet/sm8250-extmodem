#!/usr/bin/env python3
"""Poke the DUN port with ATD*99***1# and report whether the modem enters data mode.

If the modem answers CONNECT the port is carrying PPP frames, so we send the
+++ escape sequence afterwards to put it back into command mode.  Without that
escape the next AT command would be swallowed as PPP payload.
"""
import os
import select
import sys
import time

PORT = sys.argv[1] if len(sys.argv) > 1 else "/dev/wwan0at0"
DIAL = sys.argv[2] if len(sys.argv) > 2 else "ATD*99***1#"


def drain(fd, secs):
    end = time.time() + secs
    out = b""
    while time.time() < end:
        r, _, _ = select.select([fd], [], [], 0.2)
        if r:
            try:
                chunk = os.read(fd, 4096)
            except OSError as exc:
                out += b"<read error %r>" % (exc,)
                break
            if not chunk:
                break
            out += chunk
    return out


fd = os.open(PORT, os.O_RDWR | os.O_NOCTTY)
print("opened %s" % PORT, flush=True)
os.write(fd, b"AT\r")
print("AT  -> %r" % drain(fd, 2), flush=True)

print("dial %r" % DIAL, flush=True)
os.write(fd, DIAL.encode() + b"\r")
reply = drain(fd, 10)
print("dial <- %r" % reply, flush=True)

if b"CONNECT" in reply:
    print("*** DATA MODE (CONNECT) ***", flush=True)
    time.sleep(1.2)                      # guard time before the escape
    os.write(fd, b"+++")
    print("esc -> %r" % drain(fd, 4), flush=True)
    os.write(fd, b"ATH\r")
    print("ath -> %r" % drain(fd, 3), flush=True)
else:
    print("no CONNECT", flush=True)
os.close(fd)
