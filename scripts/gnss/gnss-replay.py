#!/usr/bin/env python3
"""Replay the QMI_LOC sequence Android's HAL actually sends.

Captured with strace on crDroid (`AF_QIPCRTR`), not reconstructed from headers.
It is the reference for "what does the working stack do differently", and the
answer turned out to be: a lot of configuration we never sent, mode 2 (MSB)
instead of 4, lock 3 instead of 1.

Replaying it verbatim does not produce a fix here — START is rejected with 0x2e
because lock 3 forbids starting a session, and MSB needs a SUPL server.  The
table is kept because it is the only complete ground truth we have; diff it
against `lmi-gnss.py` when something needs explaining.

Usage:

    gnss-replay.py                 # replay, then watch for 150 s
    gnss-replay.py --seconds 300 --xtra /tmp/xtra3Mgrbeji.bin

Compare with `gnss-xtra.py --check` and `gnss-sv.py` for what the engine made
of it.
"""

import argparse
import struct
import sys
import time

import gnsslib

U8 = lambda v: bytes([v])
U32 = lambda v: struct.pack("<I", v)
U64 = lambda v: struct.pack("<Q", v)

# (msg_id, [(tlv_id, value), ...]) in the order the HAL sent them.
# Skipped: 0x00BA / 0x001E (vendor magic, unknown), 0x007D (WiFi AP dump, 8 KB).
SEQ = [
    (0x0088, [(0x10, U64(0x3F)), (0x11, U64(0x00))]),      # constell report: all six
    (0x009D, [(0x01, U32(1))]),                            # query AON config
    (0x00A9, []),                                          # get supported feature
    (0x0048, [(0x01, U32(1))]),                            # notify wifi status: connected
    (0x0084, [(0x01, U32(0)), (0x02, U32(0))]),            # premium services
    (0x0084, [(0x01, U32(3)), (0x02, U32(0))]),
    (0x0084, [(0x01, U32(1)), (0x02, U32(2))]),
    (0x003A, [(0x01, U32(3)), (0x10, U32(3))]),            # engine lock = 3 (MT)
    (0x0054, [(0x18, U8(0))]),                             # protocol config, one TLV at a time
    (0x0054, [(0x12, U32(2))]),
    (0x0054, [(0x13, U32(3))]),
    (0x0054, [(0x14, U32(0x0F))]),                         # A_GLONASS pos protocol
    (0x0054, [(0x1B, U32(0))]),
    (0x0054, [(0x12, U32(2))]),
    (0x0054, [(0x14, U32(0))]),
    (0x0054, [(0x13, U32(2))]),
    (0x0054, [(0x18, U8(0))]),
    (0x0042, [(0x01, U32(3)), (0x12, b"")]),               # clear SUPL server
    (0x0042, [(0x01, U32(3)), (0x12, b"supl.google.com:7275")]),
    # blacklist: twelve u64 fields, alternating empty / all-ones
    (0x00B6, [(0x10 + i, U64(0 if i % 2 == 0 else 0xFFFFFFFFFFFFFFFF)) for i in range(12)]),
    (0x003E, [(0x01, U32(0x200))]),                        # NMEA types
    (0x005A, [(0x11, U32(0x00020005)), (0x12, U32(0x00020005)),
              (0x13, U32(0)), (0x14, U32(0x00040019)), (0x15, U32(0x00040019))]),
    (0x0045, [(0x01, U8(0x41))]),                          # XTRA-T session control, byte by byte
    (0x0045, [(0x01, U8(0x52))]),
    (0x0045, [(0x01, U8(0x54))]),
    (0x0045, [(0x01, U8(0x58))]),
    (0x0045, [(0x01, U8(0x00))]),
    (0x00CA, [(0x01, U8(0))]),                             # constrained TUNC mode
    (0x00CB, [(0x01, U8(0))]),                             # position assisted clock est
]

# START as the HAL sent it.  This firmware answers 0x2e to 0x11/0x15/0x16/0x1a;
# lmi-gnss.py sends only 0x01/0x10/0x12/0x13, which it accepts.
START = [(0x01, U8(1)), (0x10, U32(1)), (0x11, U32(3)), (0x13, U32(1000)),
         (0x15, U32(2)), (0x16, U32(1000)), (0x1A, U32(2) + U32(1000))]


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--seconds", type=int, default=150)
    ap.add_argument("--xtra", default="/tmp/xtra3Mgrbeji.bin")
    ap.add_argument("--lat", type=float, default=31.29527)
    ap.add_argument("--lon", type=float, default=120.57314)
    ap.add_argument("--start-variant", choices=("android", "ours"), default="ours")
    ap.add_argument("--mode", type=lambda x: int(x, 0), default=2,
                    help="operation mode; Android asks for 2 (MSB)")
    ap.add_argument("--lock", type=lambda x: int(x, 0), default=1,
                    help="override the engine lock (Android uses 3/4, which this "
                         "firmware answers with 0x2e on START)")
    args = ap.parse_args()

    g = gnsslib.load()
    ch, sess = gnsslib.session(g, log=lambda line: print(line, flush=True),
                               setup=False)

    for mid, tlvs in SEQ:
        if mid == 0x003A:            # lock is overridable, everything else verbatim
            tlvs = [(0x01, U32(args.lock)), (0x10, U32(3))]
        sess.req("0x%03x" % mid, g.LOC, mid,
                 b"".join(g.tlv(t, v) for t, v in tlvs))

    try:
        blob = open(args.xtra, "rb").read()
    except OSError:
        blob = b""
    if blob:
        part = 1000
        parts = (len(blob) + part - 1) // part
        bad = 0
        for n in range(parts):
            chunk = blob[n * part:(n + 1) * part]
            if not sess.req("", g.LOC, 0x00A7,
                            g.tlv(0x01, U32(len(blob))) +
                            g.tlv(0x02, struct.pack("<H", parts)) +
                            g.tlv(0x03, struct.pack("<H", n + 1)) +
                            g.tlv(0x04, struct.pack("<H", len(chunk)) + chunk)):
                bad += 1
        print("xtra: %d parts, %d rejected" % (parts, bad), flush=True)

    gps_ms = int(time.time() * 1000) - g.GPS_EPOCH_OFFSET_MS
    sess.req("inject time", g.LOC, g.LOC_INJECT_UTC_TIME,
             g.tlv(0x01, struct.pack("<Q", gps_ms)) + g.tlv(0x02, U32(50)) +
             g.tlv(0x10, struct.pack("<i", 1)))
    sess.req("inject position", g.LOC, g.LOC_INJECT_POSITION,
             g.tlv(0x10, struct.pack("<d", args.lat)) +
             g.tlv(0x11, struct.pack("<d", args.lon)) +
             g.tlv(0x12, struct.pack("<f", 300.0)) + g.tlv(0x13, U8(90)) +
             g.tlv(0x14, U32(3)) + g.tlv(0x1D, U32(3)))
    sess.req("nmea types", g.LOC, g.LOC_SET_NMEA_TYPES, g.tlv(0x01, U32(g.NMEA_TYPES)))
    sess.req("mode %d" % args.mode, g.LOC, g.LOC_SET_OPERATION_MODE,
             g.tlv(0x01, U32(args.mode)))
    sess.req("register", g.LOC, g.LOC_REGISTER_EVENTS, g.tlv(0x01, U64(0xFFFFFFFFFFFFFFFF)))
    start = START if args.start_variant == "android" else [
        (0x01, U8(0)), (0x10, U32(1)), (0x12, U32(1)), (0x13, U32(1000))]
    sess.req("start", g.LOC, g.LOC_START, b"".join(g.tlv(t, v) for t, v in start))

    talkers = {}
    best = 0
    fixes = 0
    t0 = time.time()
    last = 0.0
    while time.time() - t0 < args.seconds:
        if time.time() - last > 15:
            sess.req("time", g.LOC, g.LOC_INJECT_UTC_TIME,
                     g.tlv(0x01, struct.pack("<Q", int(time.time() * 1000)
                                            - g.GPS_EPOCH_OFFSET_MS)) +
                     g.tlv(0x02, U32(50)) + g.tlv(0x10, struct.pack("<i", 1)))
            last = time.time()
        frame = ch.recv(1.0)
        if not frame:
            continue
        msg = g.parse(frame)
        if not msg or msg["msg"] != g.IND_NMEA:
            continue
        # TLV 0x01 is the bare sentence: no length prefix, it starts with '$'.
        line = msg["tlvs"].get(0x01, b"").decode("ascii", "replace").strip()
        if "GSV" in line:
            talkers[line[:6]] = talkers.get(line[:6], 0) + 1
            f = line.split(",")
            n = int(f[2] or 0) if len(f) > 2 else 0
            if n > best:
                best = n
                print("  best %d: %s" % (n, line), flush=True)
        elif "GGA" in line and line.split(",")[2:3] != [""]:
            fixes += 1
            if fixes <= 3:
                print("  FIX %s" % line, flush=True)
    print("talkers=%s best=%d fixes=%d" % (talkers, best, fixes), flush=True)


if __name__ == "__main__":
    sys.exit(main())
