#!/usr/bin/env python3
"""Correlate a /dev/kmsg capture with an f3cap .idx timeline.

usage: kmsg-timeline.py <kmsg-file> [chan]

The MHI host driver in this tree prints every event ring entry as
`mhi mhi0: MISSION data erN event: type 0x22 chan 5 code 0x2 len 8000 ...`,
so a /dev/kmsg reader sees the complete DIAG delivery history even though the
dmesg ring only keeps a few seconds of it.  That is how we tell "the modem
stopped sending" apart from "the host stopped draining".
"""
import re
import sys
from collections import Counter

RE_K = re.compile(r"^(\d+),(\d+),(\d+),[^;]*;(.*)$")
RE_EV = re.compile(r"data er(\d+) event: type 0x([0-9a-f]+) chan (\d+) code 0x([0-9a-f]+) len (\d+)")
RE_DRAIN = re.compile(r"MISSION er\d+ drained (\d+) event")


def main():
    path = sys.argv[1]
    want = sys.argv[2] if len(sys.argv) > 2 else None

    events = []          # (usec, chan, code, len, er)
    drains = []          # (usec, n)
    others = []          # (usec, msg) interesting non-event lines
    seqs = []            # record sequence numbers, to prove the capture is whole
    t0 = None
    for line in open(path, errors="replace"):
        m = RE_K.match(line.rstrip("\n"))
        if not m:
            continue
        seqs.append(int(m.group(2)))
        usec = int(m.group(3))
        msg = m.group(4)
        if t0 is None:
            t0 = usec
        e = RE_EV.search(msg)
        if e:
            events.append((usec, int(e.group(3)), int(e.group(4), 16), int(e.group(5)), int(e.group(1))))
            continue
        d = RE_DRAIN.search(msg)
        if d:
            drains.append((usec, int(d.group(1))))
            continue
        if re.search(r"mhi_raw|RX #|qcom-pcie|AER|CmpltTO|SYS_ERR|MHI state|EE:|reset", msg):
            others.append((usec, msg))

    # A /dev/kmsg reader silently stops delivering if it falls behind, so the
    # seq range has to be checked before the timeline is believed: r1.kmsg ended
    # 17649 records before r4's reader started, and its death was inside that
    # hole (M242).
    gaps = [b - a - 1 for a, b in zip(seqs, seqs[1:]) if b - a > 1]
    print("records %d  seq %d..%d  gaps=%d  missing=%d  max_gap=%d"
          % (len(seqs), seqs[0] if seqs else 0, seqs[-1] if seqs else 0,
             len(gaps), sum(gaps), max(gaps) if gaps else 0))
    print("kmsg span %.1f .. %.1f s  (%d events, %d drains, %d other)"
          % (0.0, (events[-1][0] - t0) / 1e6 if events else 0, len(events), len(drains), len(others)))
    if not events:
        return

    chans = Counter(c for _, c, _, _, _ in events)
    print("channels:", dict(chans))
    target = int(want) if want is not None else chans.most_common(1)[0][0]
    sel = [e for e in events if e[1] == target]
    print("chan %d: %d events, first %.2f s last %.2f s, bytes %d"
          % (target, len(sel), (sel[0][0] - t0) / 1e6, (sel[-1][0] - t0) / 1e6,
             sum(e[3] for e in sel)))

    # per-second histogram of the selected channel
    base = sel[0][0]
    per = Counter(int((u - base) / 1e6) for u, _, _, _, _ in sel)
    print("per-second events (chan %d):" % target)
    for s in range(max(per) + 1):
        n = per.get(s, 0)
        print("  %3d s %5d %s" % (s, n, "#" * min(60, n // 10)))

    print("last 5 events of chan %d:" % target)
    for u, c, code, ln, er in sel[-5:]:
        print("  %.3f s chan %d code 0x%x len %d er%d" % ((u - base) / 1e6, c, code, ln, er))

    if others:
        print("notable lines (%d):" % len(others))
        for u, msg in others[:40]:
            print("  %8.2f %s" % ((u - t0) / 1e6, msg[:150]))
        if len(others) > 40:
            print("  ...")
            for u, msg in others[-10:]:
                print("  %8.2f %s" % ((u - t0) / 1e6, msg[:150]))


if __name__ == "__main__":
    main()
