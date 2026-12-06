#!/usr/bin/env python3
"""Decode the SV info indication (0x25): which satellites the engine actually
tracks, per constellation, with real C/N0.

This is the honest progress indicator.  NMEA's GSV only lists what is *in view*
and omits C/N0 for anything it has not locked, so a GSV line with empty C/N0
means "geometry known from ephemeris, signal not acquired" — not "satellite
tracked".  `0x25` is the engine's own tracking list.

Frame layout (confirmed against real frames, 2026-12-02):

    TLV 0x01            u8 number of "sets".  Always 0 on this firmware; it is
                        NOT the satellite count, so ignore it.
    TLV 0x10 .. 0x13    u8 count, then count * 28-byte entries:

        u32 [0]   constant 0xfb (role unknown — likely a signal-type mask)
        u32 [1]   constellation: 1 = GPS, 5 = GLONASS, 6 = BeiDou
        u32 [2]   low 16 bits = svId, high 16 = 2 or 3 (signal band, guess)
        u32 [3]   flags, 0x02000000 in every frame seen
        f32 [4]   elevation, degrees
        f32 [5]   azimuth, degrees
        f32 [6]   C/N0, dB-Hz.  0.0 means "geometry only, not acquired".

The four TLV slots are not one constellation each — the counts differ per slot
and the constellations inside a slot vary, so treat them as four independent
lists and merge them.

Stop lmi-gnss first: the debugfs stream is a single reader, so the service will
eat the frames this tool is waiting for.
"""

import argparse
import struct
import sys
import time

import gnsslib

CONSTELLATION = {1: "GPS", 2: "SBAS", 3: "GAL", 4: "QZSS", 5: "GLO", 6: "BDS"}
ENTRY = 28


def decode_block(payload):
    if not payload:
        return []
    n = payload[0]
    body = payload[1:]
    if n == 0 or len(body) < n * ENTRY:
        return []
    out = []
    for i in range(n):
        e = body[i * ENTRY:(i + 1) * ENTRY]
        u = struct.unpack("<7I", e)
        f = struct.unpack("<7f", e)
        out.append(dict(const=u[1], svid=u[2] & 0xFFFF, band=u[2] >> 16,
                        el=f[4], az=f[5], cno=f[6]))
    return out


def report(tlvs):
    rows = []
    for k in sorted(tlvs):
        if k < 0x10:
            continue
        rows.extend(decode_block(tlvs[k]))
    if not rows:
        print("no satellites tracked")
        return 0, 0
    rows.sort(key=lambda r: (r["const"], r["svid"]))
    locked = [r for r in rows if r["cno"] > 0]
    for r in rows:
        print("  %-3s sv%-3d band%d  el=%5.1f az=%5.1f  C/N0=%5.1f%s"
              % (CONSTELLATION.get(r["const"], "c%d" % r["const"]), r["svid"],
                 r["band"], r["el"], r["az"], r["cno"],
                 "" if r["cno"] > 0 else "   (not acquired)"))
    print("  total %d tracked, %d with signal" % (len(rows), len(locked)))
    return len(rows), len(locked)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--seconds", type=int, default=120)
    ap.add_argument("--raw", action="store_true", help="also dump the raw TLVs")
    args = ap.parse_args()

    g = gnsslib.load()
    ch, sess = gnsslib.session(g, log=lambda line: print(line, flush=True))
    print("listening %ds for 0x25 ..." % args.seconds, flush=True)

    end = time.time() + args.seconds
    last = 0.0
    best = 0
    while time.time() < end:
        frame = ch.recv(1.0)
        if not frame:
            continue
        msg = g.parse(frame)
        if not msg or msg["msg"] != g.IND_SV:
            continue
        # The engine repeats the same frame at 1 Hz; only print on change.
        now = time.time()
        total, locked = 0, 0
        for k in sorted(msg["tlvs"]):
            if k >= 0x10:
                total += len(decode_block(msg["tlvs"][k]))
        if total == best and now - last < 30.0:
            continue
        best = max(best, total)
        last = now
        print("--- %s" % time.strftime("%H:%M:%S"), flush=True)
        if args.raw:
            print("  raw %s" % {hex(k): v.hex() for k, v in msg["tlvs"].items()},
                  flush=True)
        report(msg["tlvs"])


if __name__ == "__main__":
    sys.exit(main())
