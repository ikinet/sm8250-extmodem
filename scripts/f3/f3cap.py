#!/usr/bin/env python3
"""Capture the raw MHI DIAG stream from mhi_raw's debugfs ring.

usage: f3cap.py <seconds> <outfile> [chan]

The ring is a plain byte stream of HDLC frames; nothing is decoded here so the
capture stays faithful. Use f3-decode.py on the result.

Stops early once the stream has been silent for IDLE seconds.  That matters:
when the modem dies, the ring is torn down and the read starts returning kernel
memory at ~130 MB/s (m224: 5.8 GB, m226: 6.4 GB), which fills the disk and hides
the real end of the capture.  The last write timestamp in the .idx is the death
instant, and the "silent" marker records that we stopped because of it.

The silence check alone is not enough: while the ring is flooding there is never
a quiet second, so IDLE never fires and the capture keeps growing until /tmp
(tmpfs, i.e. RAM) is full.  c11 did exactly that -- 3.9 GB in one round, /tmp at
100 %, 4.6 GB of RAM in use.  So there is a rate guard too: a real stream peaks
at ~0.9 MB/s (s21), the flood is two orders of magnitude above it, so anything
over F3_MAXRATE in one second means the ring is gone and we stop.
"""
import os
import sys
import time

IDLE = float(os.environ.get("F3_IDLE", "3.0"))
MAXRATE = float(os.environ.get("F3_MAXRATE", "4e6"))   # bytes in one second

secs = float(sys.argv[1]) if len(sys.argv) > 1 else 15
out = sys.argv[2] if len(sys.argv) > 2 else "/tmp/f3.raw"
chan = sys.argv[3] if len(sys.argv) > 3 else "DIAG"

path = "/sys/kernel/debug/mhi_raw/%s_stream" % chan
# Open the output files first and leave a marker, so "capture produced nothing"
# can be told apart from "capture never started".  s41 produced a 0-byte file and
# no .idx at all, which read like an empty stream but was really f3-arm hanging
# on a stale debugfs node before it ever got here.
with open(out, "wb") as f0, open(out + ".idx", "w") as idx0:
    idx0.write("# start %s %.3f\n" % (path, time.time()))
    idx0.flush()
fd = os.open(path, os.O_RDONLY | os.O_NONBLOCK)
total = 0
t0 = time.time()
with open(out, "wb") as f, open(out + ".idx", "w") as idx:
    last = time.time()
    win_start = last
    win_bytes = 0
    synced = 0
    while time.time() - t0 < secs:
        try:
            d = os.read(fd, 65536)
        except OSError as e:
            if e.errno in (11, 5):  # EAGAIN / EIO
                time.sleep(0.02)
                continue
            raise
        if d:
            f.write(d)
            f.flush()
            idx.write("%.3f %d %d\n" % (time.time() - t0, total, len(d)))
            idx.flush()
            total += len(d)
            last = time.time()
            win_bytes += len(d)
            # flush() only reaches the page cache.  On the rootfs that is not
            # enough: the host can drop the PCIe link and reboot when the modem
            # asserts, and the page cache dies with it (s61 lost the tail of
            # /var/tmp/s61.kmsg that way).  fsync every 1 MB so at most the last
            # ~2 s of a ~0.5 MB/s stream is at risk.
            if total - synced >= 1048576:
                os.fsync(f.fileno())
                os.fsync(idx.fileno())
                synced = total
            now = time.time()
            # Check the rate after *every* read, not once a second.  The flood
            # hands us 64 KiB per read with no delay at all, so a 1 s window let
            # 132 MB of kernel memory reach the file before it fired (mc1: the
            # tail was full of udev paths and page-cache strings, which is also
            # why grepping the raw capture for modem strings gave false hits).
            # Stopping as soon as the window is over MAXRATE caps the overshoot
            # at ~4 MB.
            if win_bytes > MAXRATE:
                idx.write("# flood %.1f MB in %.2f s, ring is gone, stopping\n"
                          % (win_bytes / 1e6, now - win_start))
                idx.flush()
                break
            if now - win_start >= 1.0:
                win_start = now
                win_bytes = 0
        else:
            time.sleep(0.02)
        if time.time() - last > IDLE:
            idx.write("# silent %.3f s after last byte, stopping\n"
                      % (time.time() - last))
            idx.flush()
            break
os.close(fd)
print("captured %d bytes in %.1fs -> %s" % (total, time.time() - t0, out))
