#!/usr/bin/env python3
"""Scan a QMI service's message-id space and report which ids exist.

The SDX55M answers an unknown command with error 0x0047 ("no such command"),
so any id that returns something else is implemented by the firmware.  That is
the only way to find WDS_Start_Network_Interface: libqmi does not know it and
there is no public spec for it.

Usage: qmi_scan.py PORT FIRST LAST [--timeout S]
"""
import argparse
import select
import socket
import struct
import sys
import time

QMI_ERR_NO_SUCH_COMMAND = 0x0047


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("port", type=int)
    ap.add_argument("first", type=lambda x: int(x, 0))
    ap.add_argument("last", type=lambda x: int(x, 0))
    ap.add_argument("--node", type=int, default=3)
    ap.add_argument("--timeout", type=float, default=0.35)
    ap.add_argument("--skip", action="append", default=[],
                    help="id to skip, e.g. 0x0000")
    args = ap.parse_args()
    skip = {int(x, 0) for x in args.skip}

    s = socket.socket(socket.AF_QIPCRTR, socket.SOCK_DGRAM)
    s.connect((args.node, args.port))

    found = []
    txn = 0
    t0 = time.time()
    for mid in range(args.first, args.last + 1):
        if mid in skip:
            continue
        txn = (txn + 1) & 0xFFFF or 1
        s.send(struct.pack("<BHHH", 0, txn, mid, 0))
        end = time.time() + args.timeout
        got = None
        while time.time() < end:
            r, _, _ = select.select([s], [], [], 0.05)
            if not r:
                continue
            d = s.recv(65536)
            if len(d) < 7:
                continue
            ty, tx, rmi, ln = struct.unpack_from("<BHHH", d, 0)
            if ty != 0x02 or tx != txn:
                continue                      # indication or stale
            got = d[7:7 + ln]
            break
        if got is None:
            found.append((mid, "TIMEOUT", b""))
            continue
        i, res, err = 0, None, None
        while i + 3 <= len(got):
            t, l = struct.unpack_from("<BH", got, i)
            i += 3
            if t == 0x02 and l >= 4:
                res, err = struct.unpack_from("<HH", got, i)
                break
            i += l
        if res is None:
            found.append((mid, "NO-RESULT", got))
        elif err != QMI_ERR_NO_SUCH_COMMAND:
            found.append((mid, "result=%d err=0x%04x" % (res, err), got))

    for mid, desc, blob in found:
        print("0x%04x  %-22s  %s" % (mid, desc, blob.hex()))
    print("-- %d ids scanned in %.1fs, %d non-0x47"
          % (args.last - args.first + 1 - len(skip), time.time() - t0, len(found)))
    s.close()


if __name__ == "__main__":
    sys.exit(main())
