#!/usr/bin/env python3
"""WDA SET_DATA_FORMAT with UL and DL aggregation chosen independently.

wda-fmt.py always sets both to the same value; this one takes them as separate
arguments so the downlink can be left un-aggregated while the uplink stays
QMAPv5.

Usage: wda-fmt2.py <ul_agg> <dl_agg> [ep_type] [iface]
       9 = QMAPv5, 0 = none
"""
import struct
import sys

sys.path.insert(0, "/root")
import qmi2

ul = int(sys.argv[1], 0) if len(sys.argv) > 1 else 9
dl = int(sys.argv[2], 0) if len(sys.argv) > 2 else 0
ep_type = int(sys.argv[3], 0) if len(sys.argv) > 3 else 3
iface = int(sys.argv[4], 0) if len(sys.argv) > 4 else 4

port = None
for s, i, n, p in qmi2.discover():
    if s == 0x1A:
        port = p
if port is None:
    print("no WDA service")
    raise SystemExit(1)

tlvs = [
    (0x11, struct.pack("<I", 2)),
    (0x12, struct.pack("<I", ul)),
    (0x13, struct.pack("<I", dl)),
    (0x14, struct.pack("<I", 1)),
    (0x15, struct.pack("<I", 64512)),
    (0x16, struct.pack("<I", 0)),
    (0x17, struct.pack("<II", ep_type, iface)),
]

typ, mid, out = qmi2.call(port, 0x0020, tlvs, timeout=4.0)
print("type=%s mid=%s" % (typ, None if mid is None else hex(mid)))
for t, v in (out or []):
    if t == 0x02 and len(v) >= 4:
        res, err = struct.unpack("<HH", v[:4])
        print("  result=%d error=0x%04x" % (res, err))
    else:
        print("  tlv 0x%02x %s" % (t, v.hex()))
