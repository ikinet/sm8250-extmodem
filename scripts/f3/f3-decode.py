#!/usr/bin/env python3
"""Decode a raw DIAG stream captured by f3cap.py (or dmesg text from mhi_raw).

Frames are 0x7e delimited, 0x7d escaped, with a reflected CRC-16 (X-25) in front
of the terminator.

Opcodes:
  0x79 DIAG_EXT_MSG_F              full-text F3 (file, line, format, args)
  0x92 DIAG_QSR_EXT_MSG_TERSE_F    QShrink-compressed F3
  0x99 DIAG_QSR4_EXT_MSG_TERSE_F   QShrink4-compressed F3
  0x98 generic wrapper: 8-byte prefix, then a whole frame (unwrapped here)
  0x13 DIAG_BAD_CMD_F
  0x7D DIAG_EXT_MSG_CONFIG_F
  0x73 DIAG_LOG_CONFIG_F
  0x00 DIAG_VERNO_F

usage: f3-decode.py <file> [--all] [--hex]
"""
import re
import sys

RX_RE = re.compile(r"RX #(\d+) (\d+) bytes: ((?:[0-9a-f]{2} ?)+)")


def unescape(b):
    out = bytearray()
    i = 0
    while i < len(b):
        if b[i] == 0x7d and i + 1 < len(b):
            out.append(b[i + 1] ^ 0x20)
            i += 2
        else:
            out.append(b[i])
            i += 1
    return out


def frames_from_stream(data):
    off = 0
    for part in data.split(b"\x7e"):
        start = off
        off += len(part) + 1
        if len(part) < 3:
            continue
        f = unescape(part)
        if len(f) < 3:
            continue
        yield start, f[:-2]


def frames_from_dmesg(text):
    for line in text.splitlines():
        m = RX_RE.search(line)
        if not m:
            continue
        raw = bytes.fromhex(m.group(3).replace(" ", ""))
        for _, f in frames_from_stream(raw):
            yield f


def unwrap(body, depth=0):
    """Yield (opcode, payload) for a frame, following the 0x98 wrapper.

    0x98 is not a message of its own: it is an 8-byte prefix
    (98 01 00 00 <u32 counter>) in front of a *complete* frame, and it is not
    rare -- m279 had 3956 of them among 379833 frames.  Decoding only the
    top-level opcode silently dropped every remotefs / memory_debug line in
    that capture, which is exactly the set we were looking for: the 40 MB
    capture looked like it contained no `memory_debug` at all until this was
    fixed.
    """
    if not body:
        return
    if body[0] == 0x98 and len(body) > 8 and depth < 4:
        yield from unwrap(body[8:], depth + 1)
        return
    yield body[0], body[1:]


def runs(b, minlen=4):
    res, cur = [], bytearray()
    for c in b:
        if 32 <= c < 127:
            cur.append(c)
        else:
            if len(cur) >= minlen:
                res.append(cur.decode("latin-1"))
            cur = bytearray()
    if len(cur) >= minlen:
        res.append(cur.decode("latin-1"))
    return res


def _hdr(p):
    """Decode the 19-byte F3 header that follows the opcode.

    Layout (payload coordinates, opcode already stripped by main()):
        [0]      0x00
        [1]      0x00 / 0x02 / 0x03 (unknown; NOT the arg count)
        [2:4]    0x00 0x00
        [4:8]    counter, u32 LE (ms-ish, monotonic within a capture)
        [8:11]   0x88 0x13 0x01, constant -- the byte at [8] is *not* part of it
                 (0x44 in the 2026-11-21 07:33 capture, 0x8a in the 23:14 one)
        [11:13]  line, u16 LE
        [13:15]  tag,  u16 LE
        [15:19]  arg bytes, u32 LE
        [19:]    text NUL filename NUL
    Returns (ts, line, tag, argsz) or None when the shape does not fit.
    """
    if len(p) < 19:
        return None
    ts = int.from_bytes(p[4:8], "little")
    line = int.from_bytes(p[11:13], "little")
    tag = int.from_bytes(p[13:15], "little")
    argsz = int.from_bytes(p[15:19], "little")
    if p[9:11] != b"\x13\x01" or argsz > 4096 or line == 0:
        return None
    return ts, line, tag, argsz


def decode_f3(p):
    h = _hdr(p)
    if h is None:
        return "bad-header %s" % p[:24].hex()
    ts, line, tag, argsz = h
    body = p[19:]
    # Some frames put a NUL (or a level byte) in front of the text: m279's
    # `memory_debug : start` and `mem_dbg_hello : start` frames both start with
    # 0x00, so partitioning at the first NUL returned an empty string and the
    # whole 40 MB capture looked as if memory_debug had never run.  Skip the
    # non-printable prefix first, the same way f3-qsr4.py does.
    j = 0
    while j < len(body) and not (32 <= body[j] < 127):
        j += 1
    txt, _, rest = body[j:].partition(b"\0")
    fn, _, _ = rest.partition(b"\0")
    return "ln=%-5d tg=%-5d args=%-4d t=%-9d | %s%s" % (
        line, tag, argsz, ts, txt.decode("latin-1"),
        "  [%s]" % fn.decode("latin-1") if fn else "")


def decode_qsr4(p):
    """0x99 DIAG_QSR4_EXT_MSG_TERSE_F: same header prefix, but line/tag are
    replaced by a 16-bit hash plus a 0..8 high word, and [15:17] is 0x31E2."""
    if len(p) < 17 or p[9:11] != b"\x13\x01" or p[15:17] != b"\xe2\x31":
        return "bad-header %s" % p[:24].hex()
    ts = int.from_bytes(p[4:8], "little")
    lo = int.from_bytes(p[11:13], "little")
    hi = int.from_bytes(p[13:15], "little")
    return "h=0x%06x t=%-9d args=%s" % ((hi << 16) | lo, ts, p[17:].hex())


def qsr4_hash(p):
    if len(p) < 17 or p[9:11] != b"\x13\x01" or p[15:17] != b"\xe2\x31":
        return -1
    return (int.from_bytes(p[13:15], "little") << 16) | int.from_bytes(p[11:13], "little")


def hash_of(p):
    return qsr4_hash(p)


def main():
    path = sys.argv[1]
    show_all = "--all" in sys.argv
    data = open(path, "rb").read()
    if data[:1] == b"[" or b"mhi_raw_probe" in data[:4096]:
        it = ((0, f) for f in frames_from_dmesg(data.decode("utf-8", "replace")))
        stamp = lambda off: ""
    else:
        it = frames_from_stream(data)
        # Optional sidecar written by f3cap.py: "<secs> <offset> <len>"
        idx = []
        try:
            for line in open(path + ".idx"):
                if line.startswith("#"):
                    continue
                f = line.split()
                if len(f) != 3:
                    continue
                t, o, n = f
                idx.append((int(o), float(t)))
        except OSError:
            pass
        import bisect
        offs = [o for o, _ in idx]

        def stamp(off, _offs=offs, _idx=idx):
            if not _idx:
                return ""
            i = bisect.bisect_right(_offs, off) - 1
            return "t=%6.1f " % _idx[max(i, 0)][1]

    counts = {}
    f3_text = []
    qsr4 = {}
    for off, body in it:
        for op, payload in unwrap(body):
            counts[op] = counts.get(op, 0) + 1
            if op == 0x79:
                s = decode_f3(payload)
                f3_text.append(s)
                print("%sF3   %s" % (stamp(off), s))
            elif op == 0x99:
                s = decode_qsr4(payload)
                qsr4[hash_of(payload)] = qsr4.get(hash_of(payload), 0) + 1
                if show_all:
                    print("%sQSR4 %s" % (stamp(off), s))
            elif show_all:
                if op == 0x92:
                    print("%sQSR  op=0x%02x len=%d %s" % (stamp(off), op, len(payload),
                                                        payload[:16].hex()))
                elif op == 0x00:
                    print("VERNO %s" % (runs(payload, 3)[:2],))
                elif op == 0x73:
                    print("LOG_CONFIG %s" % payload[:12].hex())
                elif op == 0x7D:
                    print("MSG_CFG %s" % payload[:8].hex())
                elif op == 0x13:
                    print("BAD_CMD %s" % payload[:12].hex())
                else:
                    print("op=0x%02x len=%d %s" % (op, len(payload), payload[:24].hex()))
    print("--- %d frames, ops=%s" % (sum(counts.values()),
                                     {hex(k): v for k, v in sorted(counts.items())}))
    print("--- %d full-text F3" % len(f3_text))
    if qsr4:
        top = sorted(qsr4.items(), key=lambda kv: -kv[1])[:10]
        print("--- %d QSR4 frames, %d distinct hashes; top: %s" % (
            sum(qsr4.values()), len(qsr4),
            " ".join("0x%06x=%d" % kv for kv in top)))


main()
