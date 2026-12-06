#!/usr/bin/env python3
"""Structural decoder for the QSR4 (0x99) half of a DIAG F3 capture.

Why this exists: on SDX55M roughly half of the F3 stream is opcode 0x99
(DIAG_QSR4_EXT_MSG_TERSE_F).  Every previous attempt to name those messages
assumed the 16-bit field in the header is a hash of the format string and tried
to invert it.  It is not a hash:

  * only 134 of 256 possible high bytes ever appear (a 16-bit hash would use
    all of them), and the values form tight monotone runs
    (0x1460 0x1461 0x1463 0x1464 0x1469 0x146d 0x146e ...) - i.e. the
    "same file, clustered line numbers" shape, not a uniform hash;
  * a 1.26M-address sweep of qdsp6sw.mbn for the observed values as u16 (all
    four alignments), byte-swapped, inverted and +1 finds nothing, so the value
    is not a compile-time constant in the image either;
  * the payload is NOT compressed.  It is the raw argument bytes, little
    endian, packed without alignment: A=0x146d carries
    02 00 00 00 | 00 00 01 00 | f8 a6 2a c9 | b0 a6 2a c9 | 0a 00 00 00 |
    00 00 00 00 | 7f 15 2a 5a - two ints and two 0xc92aa6xx data pointers.

So the payload is readable as a sequence of 4-byte args (the trailing odd
lengths are the DB's own declared arg widths, e.g. a u8 last argument).  What
is missing is only the *name* of each message, which lives in a QSR4 database
the modem loads from EFS (see MODEM_BRINGUP.md M235/M236).

That is enough to answer questions that do not need the names: which message
identities appear, when, with what argument values, and - most usefully -
whether anything *new* appears just before the stream stops.

Frame layout, confirmed against 73753 frames of m234:

    off  size  0x79 (plaintext)          0x99 (QSR4)
    0    1     0x79                      0x99
    1    1     0x00                      0x02
    2    1     num_args                  0x21 + (len-20)/2  (not num_args)
    3    1     0x00                      0x00
    4    4     timestamp u32 LE          same
    8    2     u16, varies per boot      same  (m234 0x8b5e, m230 0x8b32)
    10   2     13 01 (constant)          same
    12   2     line u16                  A (message identity, see above)
    14   2     tag  u16                  B (small group id, 0..8)
    16   2     (part of argsz)           e2 31 (constant)
    18   ..    args, text, NUL, file     raw args

0x98 is a *generic* wrapper, not a QSR4 one: 8-byte prefix
(98 01 00 00 <u32 counter>) followed by a complete frame.  In m234, 4626 of
them carry 4385 plaintext 0x79 frames and only 204 carry a 0x99.  That means
any decoder that only looks at opcode 0x79 silently drops 4.4% of the
plaintext - f3-decode.py did exactly that before this wrapper was understood.
parse() unwraps recursively.

usage:
    f3-qsr4.py stats   <capture.f3.raw>
    f3-qsr4.py last    <capture.f3.raw> [secs]     # tail timeline, both halves
    f3-qsr4.py new     <capture.f3.raw> [secs]     # A first seen in last <secs>
    f3-qsr4.py args    <capture.f3.raw> [A ...]    # dump args of given A
    f3-qsr4.py stop    <capture.f3.raw> [minframes]  # who goes quiet before the end
    f3-qsr4.py trend   <capture.f3.raw> [minframes] [minspan]
                                                   # monotone arguments (leak scan)
"""
import bisect
import collections
import struct
import sys

ESC, TRAILER = 0x7D, 0x7E


def unescape(b):
    out = bytearray()
    i = 0
    while i < len(b):
        if b[i] == ESC and i + 1 < len(b):
            out.append(b[i + 1] ^ 0x20)
            i += 2
        else:
            out.append(b[i])
            i += 1
    return bytes(out)


def load_stamps(path):
    """Read the .idx written by f3cap.py: '<time> <offset> <length>' per line."""
    idx = []
    try:
        fh = open(path + ".idx")
    except FileNotFoundError:
        return None
    for line in fh:
        if line.startswith("#"):
            continue
        f = line.split()
        if len(f) == 3:
            idx.append((int(f[1]), float(f[0])))
    return idx


def frames(path):
    """Yield (offset, body) for every HDLC frame; CRC already stripped."""
    data = open(path, "rb").read()
    idx = load_stamps(path)
    if idx:
        offs = [o for o, _ in idx]

        def stamp(off):
            i = bisect.bisect_right(offs, off) - 1
            return idx[max(i, 0)][1]
    else:
        # no .idx: fall back to the modem's own timestamp, in seconds
        def stamp(off):
            return None
    off = 0
    for part in data.split(b"\x7e"):
        start = off
        off += len(part) + 1
        if len(part) < 3:
            continue
        body = unescape(part)[:-2]
        # 18, not 20: a 0x99 frame with zero argument bytes is exactly 18 bytes
        # long, and m279 had 7655 of those plus 22302 of length 19.  The old
        # guard silently dropped 29957 frames (36 % of the QSR4 half), which is
        # the shape of a "state changed, no payload" notification -- the very
        # messages a "who goes quiet before the end" question depends on.  The
        # real validation is the header check in _decode().
        if len(body) >= 18:
            yield start, stamp(start), body


def _decode(f, t, out, wrapped=False):
    op = f[0]
    if op == 0x98 and len(f) > 8:
        # generic wrapper: 98 01 00 00 <u32 counter> then a whole frame
        _decode(f[8:], t, out, wrapped=True)
        return
    # [8:10] is a per-boot value (0x8b5e in m234, 0x8b32 in m230), so only
    # anchor on the invariant half of the header.
    if op == 0x79 and f[10:12] == b"\x13\x01":
        line = struct.unpack_from("<H", f, 12)[0]
        tag = struct.unpack_from("<H", f, 14)[0]
        txt = f[20:]
        j = 0
        while j < len(txt) and not (32 <= txt[j] < 127):
            j += 1
        out.append(dict(t=t, op="P", w=wrapped, line=line, tag=tag,
                        text=txt[j:].split(b"\x00")[0].decode("latin-1", "replace")))
    elif op == 0x99 and f[16:18] == b"\xe2\x31" and f[10:12] == b"\x13\x01":
        out.append(dict(t=t, op="Q", w=wrapped,
                        A=struct.unpack_from("<H", f, 12)[0],
                        B=struct.unpack_from("<H", f, 14)[0],
                        args=f[18:]))


def parse(path):
    """Return a list of events, 0x98 wrappers already unwrapped.

    Each event is a dict with:
      t     wall clock from .idx (or None)
      op    'P' plaintext 0x79 / 'Q' QSR4 0x99
      w     True if it arrived inside a 0x98 wrapper
      A, B, args   QSR4 only: message identity, group id, raw argument bytes
      text, line, tag   plaintext only
    """
    out = []
    for off, t, f in frames(path):
        _decode(f, t, out)
    return out


def as_args(raw):
    """Best-effort 4-byte little-endian view of a payload."""
    n = len(raw) // 4
    return ["%#010x" % v for v in struct.unpack_from("<%dI" % n, raw)] + \
           (["|" + raw[n * 4:].hex(" ")] if len(raw) % 4 else [])


def cmd_stats(path):
    ev = parse(path)
    q = [e for e in ev if e["op"] == "Q"]
    p = [e for e in ev if e["op"] == "P"]
    print("frames: plain %d (%d in a 0x98 wrapper)  qsr4 %d (%d wrapped)" %
          (len(p), sum(1 for e in p if e["w"]),
           len(q), sum(1 for e in q if e["w"])))
    if not q:
        return
    A = collections.Counter(e["A"] for e in q)
    B = collections.Counter(e["B"] for e in q)
    print("distinct A %d (max %#06x)   distinct B %d: %s" %
          (len(A), max(A), len(B), sorted(B.items())))
    print("distinct A high byte: %d of 256 (a 16-bit hash would use all)" %
          len(set(a >> 8 for a in A)))
    al = collections.defaultdict(set)
    for e in q:
        al[e["A"]].add(len(e["args"]))
    print("A values with more than one payload length: %d" %
          sum(1 for a in al if len(al[a]) > 1))
    print("\ntop 25 A by frame count:")
    for a, n in A.most_common(25):
        ex = next(e["args"] for e in q if e["A"] == a)
        print("  A=%#06x n=%-6d B=%-2d len=%-3d %s" %
              (a, n, next(e["B"] for e in q if e["A"] == a), len(ex),
               ex[:24].hex(" ")))


def cmd_new(path, secs):
    ev, _ = clip_junk(parse(path))
    ev = [e for e in ev if e["t"] is not None]
    q = [e for e in ev if e["op"] == "Q"]
    if not q:
        print("no qsr4 frames")
        return
    T = ev[-1]["t"]
    first = {}
    for e in q:
        first.setdefault(e["A"], e)
    late = sorted((a for a, e in first.items() if e["t"] >= T - secs))
    print("last event t=%.2f, %d qsr4 frames" % (T, len(q)))
    print("A first seen in the last %.1f s: %d" % (secs, len(late)))
    for a in late:
        e = first[a]
        print("  A=%#06x B=%d t=%.2f len=%d %s" %
              (a, e["B"], e["t"], len(e["args"]), e["args"][:24].hex(" ")))
    # plaintext too: a *new* source line near the end is a new code path with a
    # readable name, which is exactly what the compressed half cannot give us.
    pl = [e for e in ev if e["op"] == "P"]
    pfirst = {}
    for e in pl:
        pfirst.setdefault(e["line"], e)
    plate = sorted((ln for ln, e in pfirst.items() if e["t"] >= T - secs))
    print("plaintext line first seen in the last %.1f s: %d" % (secs, len(plate)))
    for ln in plate:
        e = pfirst[ln]
        print("  line=%#06x t=%.2f  %s" % (ln, e["t"], e["text"][:120]))


def cmd_last(path, secs):
    ev, gap = clip_junk(parse(path))
    ev = [e for e in ev if e["t"] is not None]
    T = ev[-1]["t"]
    print("# clipped at %.2f s (dropped %.1f s gap of ring junk)" % (T, gap))
    for e in ev:
        if e["t"] < T - secs:
            continue
        if e["op"] == "P":
            print("%7.3f  P            %s" % (e["t"], e["text"][:100]))
        else:
            print("%7.3f  %s A=%#06x  %s" %
                  (e["t"], e["op"], e["A"], e["args"].hex(" ")))


def clip_junk(ev):
    """Drop the ring-junk tail.

    When the modem dies, mhi_raw keeps reading the ring and re-emits whatever
    stale bytes are left in it (M251 section 4).  Those arrive in a burst with a
    big time gap before them, so cut at the largest gap.
    """
    best, cut = 0.0, None
    prev = None
    for i, e in enumerate(ev):
        if e["t"] is None:
            continue
        if prev is not None and e["t"] - prev > best:
            best, cut = e["t"] - prev, i
        prev = e["t"]
    if best > 5.0 and cut is not None:
        return ev[:cut], best
    return ev, 0.0


def cmd_stop(path, minframes=20):
    """Which message identities stop *before* the stream does?

    A watchdog kill is preceded by some subsystem going quiet.  If one group of
    messages stops seconds before the rest, that group is where the modem
    actually died; the rest is just the other tasks still running.
    """
    ev, gap = clip_junk(parse(path))
    ev = [e for e in ev if e["t"] is not None]
    if not ev:
        return
    T = ev[-1]["t"]
    print("clipped %d events, dropped a %.1f s gap of ring junk; T=%.2f"
          % (len(ev), gap, T))
    q = [e for e in ev if e["op"] == "Q"]
    p = [e for e in ev if e["op"] == "P"]

    def report(title, keyf, items):
        byk = collections.defaultdict(list)
        for e in items:
            byk[keyf(e)].append(e["t"])
        rows = []
        for k, ts in byk.items():
            if len(ts) < minframes:
                continue
            per = (ts[-1] - ts[0]) / (len(ts) - 1) if len(ts) > 1 else 0
            rows.append((ts[-1], k, len(ts), per, ts[0]))
        rows.sort()
        # Only the interesting shape: a message that ran for a long time and
        # then stopped well before the stream did.
        long_running = [r for r in rows
                        if r[0] - r[4] > 20.0 and r[2] >= 100 and r[0] < T - 1.0]
        print("\n%s: %d keys >= %d frames; %d ran >20 s and stopped early"
              % (title, len(rows), minframes, len(long_running)))
        print("  %-10s %6s %6s %8s %8s" % ("key", "n", "per", "first", "last"))
        for last, k, n, per, first in long_running[-14:]:
            print("  %-10s %6d %6.2f %8.2f %8.2f  (quiet %.1f s)"
                  % (k, n, per, first, last, T - last))

    report("plaintext by line", lambda e: "%#06x" % e["line"], p)
    report("qsr4 by A", lambda e: "%#06x" % e["A"], q)

    byb = collections.defaultdict(list)
    for e in q:
        byb[e["B"]].append(e["t"])
    print("\nqsr4 by B (group):")
    for b in sorted(byb):
        ts = byb[b]
        print("  B=%d n=%-6d first %7.2f last %7.2f  quiet %.1f s"
              % (b, len(ts), ts[0], ts[-1], T - ts[-1]))


def cmd_trend(path, minframes=40, minspan=20.0):
    """Find QSR4 messages whose argument contains a steadily drifting number.

    The names are unknown, but the values are not: if something leaks while the
    radio is up (M255: the modem dies after ~95 s of *cumulative* RF-on time and
    CFUN=4 only pauses the budget), the leaking quantity has to be visible as an
    argument that walks in one direction and never comes back.  So scan every
    A, every byte offset, both directions, and rank by monotonicity.
    """
    ev = parse(path)
    q = [e for e in ev if e["op"] == "Q" and e["t"] is not None]
    if not q:
        print("no qsr4 frames with timestamps")
        return
    groups = collections.defaultdict(list)
    for e in q:
        groups[(e["A"], len(e["args"]))].append(e)
    print("%d qsr4 frames, %d (A,len) groups, span %.2f..%.2f s"
          % (len(q), len(groups), q[0]["t"], q[-1]["t"]))

    cands = []
    for (a, ln), lst in groups.items():
        if len(lst) < minframes or ln < 2:
            continue
        ts = [e["t"] for e in lst]
        span = ts[-1] - ts[0]
        if span < minspan:
            continue
        for off in range(0, ln - 3):
            vals = [struct.unpack_from("<I", e["args"], off)[0] for e in lst]
            if len(set(vals)) < 6:
                continue
            up = sum(1 for i in range(len(vals) - 1) if vals[i + 1] >= vals[i])
            dn = sum(1 for i in range(len(vals) - 1) if vals[i + 1] <= vals[i])
            n = len(vals) - 1
            frac = max(up, dn) / n
            if frac < 0.90:
                continue
            d = vals[-1] - vals[0]
            if d == 0:
                continue
            # a value that only ever sits at 0 and then jumps once is not a trend
            body = [v for v in vals if v != 0]
            if len(body) < 6:
                continue
            cands.append(dict(a=a, ln=ln, off=off, n=len(vals), span=span,
                              first=vals[0], last=vals[-1], delta=d,
                              frac=frac, dir="up" if d > 0 else "down",
                              distinct=len(set(vals)),
                              rate=abs(d) / span))
    if not cands:
        print("no monotone argument found")
        return
    # rank: monotone first, then a big *relative* move, then a fast rate
    def score(c):
        rel = abs(c["delta"]) / (abs(c["first"]) + 1.0)
        return c["frac"] * 3 + min(rel, 10) + min(c["rate"] / 100.0, 10)
    cands.sort(key=score, reverse=True)
    print("\n%-8s %-3s %-4s %6s %7s %12s %12s %9s %5s %6s"
          % ("A", "B?", "off", "n", "span", "first", "last", "delta", "mono", "dist"))
    shown = 0
    seen = set()
    for c in cands:
        key = (c["a"], c["off"])
        if key in seen:
            continue
        seen.add(key)
        b = next(e["B"] for e in groups[(c["a"], c["ln"])])
        print("%#08x %-3d %-4d %6d %7.1f %12d %12d %9d %5.2f %6d"
              % (c["a"], b, c["off"], c["n"], c["span"],
                 c["first"], c["last"], c["delta"], c["frac"], c["distinct"]))
        shown += 1
        if shown >= 40:
            break


def cmd_args(path, want):
    ev = parse(path)
    want = set(int(w, 0) for w in want)
    for e in ev:
        if e["op"] == "Q" and e["A"] in want:
            print("%7.3f  A=%#06x B=%d  %s" % (e["t"], e["A"], e["B"], e["args"].hex(" ")))


def main():
    if len(sys.argv) < 3:
        print(__doc__)
        return 1
    mode, path = sys.argv[1], sys.argv[2]
    rest = sys.argv[3:]
    if mode == "stats":
        cmd_stats(path)
    elif mode == "new":
        cmd_new(path, float(rest[0]) if rest else 4.0)
    elif mode == "last":
        cmd_last(path, float(rest[0]) if rest else 1.5)
    elif mode == "args":
        cmd_args(path, rest)
    elif mode == "stop":
        cmd_stop(path, int(rest[0]) if rest else 20)
    elif mode == "trend":
        cmd_trend(path, int(rest[0]) if rest else 40,
                  float(rest[1]) if len(rest) > 1 else 20.0)
    else:
        print(__doc__)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
