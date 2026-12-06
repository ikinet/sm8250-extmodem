#!/usr/bin/env python3
"""Read back the GNSS engine's own view of its configuration.

The LOC service answers getters with a result code and (sometimes) an
indication carrying the payload, so this listens for the indication as well as
the response.  Useful when a session refuses to start or reports nothing: it
tells you which of lock / mode / assistance state is off.

Usage:

    gnss-probe.py                  # read the usual set
    gnss-probe.py --id 0x00bf      # send one message with no TLVs
    gnss-probe.py --scan 0xb0 0xc8 # probe a range, report what answers

Run it with lmi-gnss stopped; two LOC clients on the same channel is legal but
the session state gets confusing.

Exit status is 0 even when messages fail — a failure is data here.
"""

import argparse
import struct
import sys

import gnsslib

# (label, message id) — getters, plus two setters that echo their state back
READBACK = [
    ("engine lock", 0x003B),
    ("op mode", 0x004B),
    ("nmea types", 0x003F),
    ("constell control", 0x00BF),   # setter with no TLVs == "read it back"
    ("xtra validity", 0x0037),
    ("predicted orbit src", 0x0036),
]

ERRORS = {
    0x01: "malformed",
    0x11: "not provisioned",
    0x13: "invalid argument",
    0x2E: "general error (session already exists / not unlocked)",
    0x30: "missing required TLV",
    0x39: "message not supported",
    0x3A: "unknown TLV id",
    0x5E: "TLV length or value invalid",
}


def describe(g, ch, sess, mid, wait=3.0):
    txn = sess.txn
    sess.txn += 1
    ch.send(g.qmux(g.LOC, sess.cid, txn, mid))
    msg = ch.wait(txn, wait)
    if msg is None:
        print("  0x%04x  no response" % mid)
        return
    ok, err = gnsslib.result(msg)
    extra = {hex(k): v.hex() for k, v in msg["tlvs"].items() if k != 0x02}
    print("  0x%04x  %s%s" % (mid, "ok" if ok else "err=0x%02x %s"
                              % (err, ERRORS.get(err, "")), extra or ""))
    for ind, tlvs in gnsslib.drain(ch, g, 1.2):
        print("        ind 0x%02x %s" % (ind, {hex(k): v.hex() for k, v in tlvs.items()}))


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--id", type=lambda s: int(s, 0), help="send one message id, no TLVs")
    ap.add_argument("--scan", nargs=2, metavar=("LO", "HI"),
                    help="probe every id in the range, e.g. 0xb0 0xc8")
    ap.add_argument("--lock", type=int, default=None,
                    help="set engine lock before probing (usually 1)")
    args = ap.parse_args()

    g = gnsslib.load()
    ch, sess = gnsslib.session(g, log=lambda line: None, setup=False, lock=args.lock)
    print("cid=%d" % sess.cid)

    if args.id:
        describe(g, ch, sess, args.id)
    elif args.scan:
        lo, hi = (int(x, 0) for x in args.scan)
        for mid in range(lo, hi + 1):
            describe(g, ch, sess, mid, wait=2.0)
    else:
        for label, mid in READBACK:
            print("%s:" % label)
            describe(g, ch, sess, mid)


if __name__ == "__main__":
    sys.exit(main())
