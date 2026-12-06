#!/usr/bin/env python3
"""Does LOC_START wipe the injected XTRA, and does post-START injection land?

Run with lmi-gnss stopped. Prints the 0x37 validity stamp after each step.
"""
import os
import struct
import sys
import time

sys.path.insert(0, "/root/gnss-stage")
import gnsslib

g = gnsslib.load()


def validity(ch, sess, tag):
    txn = sess.txn
    sess.txn += 1
    ch.send(g.qmux(g.LOC, sess.cid, txn, 0x0037))
    if ch.wait(txn, 4.0) is None:
        print("%-22s no answer" % tag)
        return
    for ind, tlvs in gnsslib.drain(ch, g, 1.5):
        if ind != 0x0037:
            continue
        v = tlvs.get(0x10, b"")
        if len(v) >= 10:
            stamp, days = struct.unpack_from("<QH", v, 0)
            print("%-22s stamp=%d days=%d" % (tag, stamp, days))
            return
    print("%-22s (no 0x10 tlv)" % tag)


def inject(ch, sess, blob):
    total = len(blob)
    part = 1000
    parts = (total + part - 1) // part
    bad = 0
    for n in range(parts):
        chunk = blob[n * part:(n + 1) * part]
        ok = sess.req("", g.LOC, g.LOC_INJECT_XTRA,
                      g.tlv(0x01, struct.pack("<I", total)) +
                      g.tlv(0x02, struct.pack("<H", parts)) +
                      g.tlv(0x03, struct.pack("<H", n + 1)) +
                      g.tlv(0x04, struct.pack("<H", len(chunk)) + chunk))
        if not ok:
            bad += 1
    print("%-22s %d parts, %d rejected" % ("inject", parts, bad))


ch, sess = gnsslib.session(g, log=print, setup=False, lock=1)
blob = open("/var/cache/lmi-gnss/xtra2.bin", "rb").read()

validity(ch, sess, "1 before")
inject(ch, sess, blob)
validity(ch, sess, "2 after inject")

ok = sess.req("start", g.LOC, g.LOC_START,
              g.tlv(0x01, bytes([0])) +
              g.tlv(0x10, struct.pack("<I", 1)) +
              g.tlv(0x12, struct.pack("<I", 1)) +
              g.tlv(0x13, struct.pack("<I", 1000)))
print("%-22s %s" % ("LOC_START", "ok" if ok else "FAILED"))
time.sleep(2)
validity(ch, sess, "3 after START")

inject(ch, sess, blob)
validity(ch, sess, "4 after re-inject")
