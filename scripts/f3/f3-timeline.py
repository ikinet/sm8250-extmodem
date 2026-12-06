#!/usr/bin/env python3
"""Per-opcode timeline of a captured DIAG stream.

The interesting question for m226 was: does the plaintext F3 stream really stop
at the same instant the modem dies, or does it merely *look* that way because
everything afterwards arrives QSR4-compressed?  So print, per opcode, the time
range and a 2-second histogram.

usage: f3-timeline.py <f3.raw>
"""
import bisect
import sys
from collections import defaultdict


def frames(data):
    off = 0
    for part in data.split(b"\x7e"):
        start = off
        off += len(part) + 1
        if len(part) < 3:
            continue
        out = bytearray()
        i = 0
        while i < len(part):
            if part[i] == 0x7D and i + 1 < len(part):
                out.append(part[i + 1] ^ 0x20)
                i += 2
            else:
                out.append(part[i])
                i += 1
        if len(out) >= 3:
            yield start, bytes(out[:-2])


def main():
    path = sys.argv[1]
    idx = []
    for line in open(path + ".idx"):
        if line.startswith("#"):
            continue
        f = line.split()
        if len(f) != 3:
            continue
        t, o, n = f
        idx.append((int(o), float(t)))
    offs = [o for o, _ in idx]

    def stamp(off):
        i = bisect.bisect_right(offs, off) - 1
        return idx[max(i, 0)][1] if idx else 0.0

    per = defaultdict(list)
    for off, body in frames(open(path, "rb").read()):
        if not body:
            continue
        per[body[0]].append(stamp(off))

    print("%-6s %7s %8s %8s" % ("op", "count", "t_first", "t_last"))
    for op in sorted(per):
        v = per[op]
        print("0x%02x   %7d %8.1f %8.1f" % (op, len(v), v[0], v[-1]))

    tmax = max(v[-1] for v in per.values())
    bucket = 2.0
    n = int(tmax / bucket) + 1
    ops = sorted(per)
    print("\n%6s %s" % ("t", " ".join("%6s" % ("0x%02x" % o) for o in ops)))
    for b in range(n):
        lo, hi = b * bucket, (b + 1) * bucket
        row = []
        for o in ops:
            row.append(sum(1 for t in per[o] if lo <= t < hi))
        if not any(row):
            continue
        print("%6.1f %s" % (lo, " ".join("%6d" % c for c in row)))


main()
