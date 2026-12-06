#!/usr/bin/env python3
"""Switch the SDX55M data endpoint to QMAPv5 and enable the DFC client.

Two WDA requests, both must happen while no PDP is active -- changing the
format on a live bearer makes the modem assert (ERRFATAL).

  0x2B SET_QMAP_SETTINGS   enable the DFC client for the endpoint
  0x20 SET_DATA_FORMAT     UL and DL aggregation = 9 (QMAPv5), ep 3/4
"""
import random
import select
import socket
import struct
import subprocess
import sys
import time

NODE = 3
WDA_SERVICE = 26


def wda_port():
    out = subprocess.run(["qrtr-lookup"], capture_output=True, text=True,
                         timeout=5).stdout
    for line in out.splitlines():
        f = line.split()
        if len(f) < 5:
            continue
        try:
            svc, _v, _i, nd, port = (int(x) for x in f[:5])
        except ValueError:
            continue
        if svc == WDA_SERVICE and nd == NODE:
            return port
    return 0


def call(port, msg, tlvs, timeout=8.0):
    s = socket.socket(socket.AF_QIPCRTR, socket.SOCK_DGRAM)
    try:
        s.connect((NODE, port))
        txn = random.randint(1, 0xFFFE)
        body = b"".join(struct.pack("<BH", t, len(v)) + v for t, v in tlvs)
        s.send(struct.pack("<BHHH", 0, txn, msg, len(body)) + body)
        end = time.time() + timeout
        while time.time() < end:
            r, _, _ = select.select([s], [], [], 0.3)
            if not r:
                continue
            d = s.recv(4096)
            if len(d) < 7:
                continue
            mtype, rtxn, _rm, rlen = struct.unpack_from("<BHHH", d, 0)
            if mtype != 2 or rtxn != txn:
                continue
            blob, i, out = d[7:7 + rlen], 0, []
            while i + 3 <= len(blob):
                t, ln = struct.unpack_from("<BH", blob, i)
                i += 3
                out.append((t, blob[i:i + ln]))
                i += ln
            return out
        return None
    finally:
        s.close()


def result(tlvs):
    for t, v in (tlvs or []):
        if t == 0x02 and len(v) >= 4:
            return struct.unpack("<HH", v[:4])
    return None


def main():
    ep_type = int(sys.argv[1]) if len(sys.argv) > 1 else 3
    iface = int(sys.argv[2]) if len(sys.argv) > 2 else 4
    agg = int(sys.argv[3]) if len(sys.argv) > 3 else 9

    port = wda_port()
    if not port:
        print("no WDA service on node %d" % NODE)
        return 1
    print("WDA port %d, endpoint %d/%d, aggregation %d" %
          (port, ep_type, iface, agg))

    # 1) DFC client on, for this endpoint
    r = call(port, 0x2B, [
        (0x10, b"\x00"),
        (0x11, struct.pack("<II", ep_type, iface)),
        (0x12, b"\x01"),
    ])
    print("SET_QMAP_SETTINGS ->", result(r))

    # 2) UL and DL both QMAPv5
    r = call(port, 0x20, [
        (0x11, struct.pack("<I", 2)),
        (0x12, struct.pack("<I", agg)),
        (0x13, struct.pack("<I", agg)),
        (0x14, struct.pack("<I", 1)),
        (0x15, struct.pack("<I", 64512)),
        (0x16, struct.pack("<I", 0)),
        (0x17, struct.pack("<II", ep_type, iface)),
    ])
    print("SET_DATA_FORMAT   ->", result(r))
    return 0


if __name__ == "__main__":
    sys.exit(main())
