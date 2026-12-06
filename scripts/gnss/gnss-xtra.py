#!/usr/bin/env python3
"""Inject a gpsOneXTRA assistance file into the GNSS engine and show whether it
landed.

Why this matters: the engine only narrows its Doppler search for constellations
it has ephemeris for.  With none it searches blind, which costs ~10 dB and is
the difference between "17 satellites in view, 1 with signal" and a fix.

    gnss-xtra.py                       # fetch xtra2.bin and inject it
    gnss-xtra.py --download xtra3Mgrbeji.bin
    gnss-xtra.py /path/file.bin --check

The validity query (0x37) is the only hard evidence that the modem parsed what
we sent.  It answers with TLV 0x10:

    u64  unix time of the newest data accepted
    u16  days of validity left

v2 files (xtra2.bin) update it.  The v3 file the modem asks for
(xtra3Mgrbeji.bin, see the 0x36 indication) does NOT update it, yet BeiDou and
GLONASS entries start appearing in 0x25 after injecting it — so v3 is parsed
somewhere the validity counter does not cover.  Both are injected by default in
the service for that reason.

Message ids: 0x00A7 = Inject Xtra Data (the v2 entry point, accepts anything),
0x0035 = Inject Predicted Orbits, which this firmware rejects with 0x13/0x5e
whatever the framing, so it is only here for experiments.
"""

import argparse
import os
import struct
import sys
import time
import urllib.request

import gnsslib

BASE = "http://path3.xtracloud.net/"


def download(name):
    url = BASE + name
    with urllib.request.urlopen(url, timeout=20) as r:
        blob = r.read()
    print("downloaded %s: %d bytes" % (name, len(blob)))
    return blob


def validity(g, ch, sess):
    txn = sess.txn
    sess.txn += 1
    ch.send(g.qmux(g.LOC, sess.cid, txn, 0x0037))
    if ch.wait(txn, 4.0) is None:
        return None
    for ind, tlvs in gnsslib.drain(ch, g, 1.5):
        if ind != 0x0037:
            continue
        v = tlvs.get(0x10, b"")
        if len(v) >= 10:
            stamp, days = struct.unpack_from("<QH", v, 0)
            return (stamp, days)
    return None


def inject(g, ch, sess, blob, mid, part):
    total = len(blob)
    parts = (total + part - 1) // part
    bad = 0
    for n in range(parts):
        chunk = blob[n * part:(n + 1) * part]
        ok = sess.req("", g.LOC, mid,
                      g.tlv(0x01, struct.pack("<I", total)) +
                      g.tlv(0x02, struct.pack("<H", parts)) +
                      g.tlv(0x03, struct.pack("<H", n + 1)) +
                      g.tlv(0x04, struct.pack("<H", len(chunk)) + chunk))
        if not ok:
            bad += 1
    return parts, bad


def show(tag, v):
    if v is None:
        print("%-14s (no answer)" % tag)
        return
    stamp, days = v
    age = time.time() - stamp
    print("%-14s stamp=%d (%s) days=%d"
          % (tag, stamp, "now" if abs(age) < 120 else "%+.0f s" % age, days))


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("file", nargs="?", help="local file; omit to download")
    ap.add_argument("--download", default="xtra2.bin",
                    help="name on path3.xtracloud.net (default xtra2.bin)")
    ap.add_argument("--msg", default="0xa7", help="0xa7 (default) or 0x35")
    ap.add_argument("--part", type=int, default=1000, help="bytes per part")
    ap.add_argument("--check", action="store_true",
                    help="print validity before and after")
    args = ap.parse_args()

    blob = open(args.file, "rb").read() if args.file else download(args.download)
    mid = int(args.msg, 0)

    g = gnsslib.load()
    ch, sess = gnsslib.session(g, log=lambda line: print(line, flush=True),
                               setup=False, lock=1)

    if args.check:
        show("validity before", validity(g, ch, sess))
    parts, bad = inject(g, ch, sess, blob, mid, args.part)
    print("inject 0x%03x   %d parts, %d rejected" % (mid, parts, bad))
    if args.check:
        show("validity after", validity(g, ch, sess))


if __name__ == "__main__":
    sys.exit(main())
