#!/usr/bin/env python3
"""Decode a captured QMI stream into message ids and TLVs.

Accepts either format:

  * the LD_PRELOAD dump from qmi-dump.c (`S <fd> <len> <hex>` per buffer)
  * a strace log from `strace -f -e trace=sendto,sendmsg -x -s 8192`

Android frames are QMI over QRTR: {u8 type; u16 txn; u16 msg; u16 len} + TLVs.
type 0 = request, 2 = response, 4 = indication.

    decode-dump.py qmi.log                 # one line per message
    decode-dump.py qmi.log --type 0        # only requests
    decode-dump.py qmi.log --tlvs 0x0022   # full TLVs for one message
"""

import argparse
import re
import struct
import sys

HEX = re.compile(r"^(?P<tag>[SM]) (?P<fd>\d+) (?P<len>\d+) (?P<hex>[0-9a-f]+)$")
SENDTO = re.compile(r'sendto\(\d+, "(?P<s>(?:[^"\\]|\\.)*)", (?P<len>\d+)')
IOV = re.compile(r'iov_base="(?P<s>(?:[^"\\]|\\.)*)"')


def unescape(s):
    out = bytearray()
    i = 0
    while i < len(s):
        c = s[i]
        if c == "\\" and i + 1 < len(s):
            n = s[i + 1]
            if n == "x" and i + 3 < len(s):
                out.append(int(s[i + 2:i + 4], 16))
                i += 4
                continue
            table = {"n": 10, "t": 9, "r": 13, "\\": 92, '"': 34, "0": 0}
            out.append(table.get(n, ord(n)))
            i += 2
            continue
        out.append(ord(c))
        i += 1
    return bytes(out)


def buffers(path):
    for line in open(path, errors="replace"):
        line = line.strip()
        m = HEX.match(line)
        if m:
            yield bytes.fromhex(m.group("hex"))
            continue
        if "sendmsg(" in line:
            # The payload is in the iovec, not in the first quoted string.
            for m in IOV.finditer(line):
                yield unescape(m.group("s"))
            continue
        for m in SENDTO.finditer(line):
            yield unescape(m.group("s"))


def frames(path):
    for b in buffers(path):
        if len(b) < 7:
            continue
        typ, txn, mid, mlen = struct.unpack_from("<BHHH", b, 0)
        if typ not in (0, 2, 4):
            # Not a QMI-over-QRTR frame (a partial buffer, or a non-QMI socket).
            continue
        if mid > 0x2FF:
            # QMI message ids inside a service are well under 0x300; anything
            # larger is another socket's traffic that happened to look like a
            # header (logd, netlink).
            continue
        body = b[7:7 + mlen]
        tlvs = []
        p = 0
        while p + 3 <= len(body):
            tid = body[p]
            tlen = struct.unpack_from("<H", body, p + 1)[0]
            tlvs.append((tid, body[p + 3:p + 3 + tlen]))
            p += 3 + tlen
        yield typ, txn, mid, tlvs


NAMES = {0: "req", 2: "resp", 4: "ind"}


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("path")
    ap.add_argument("--type", type=int, help="0 request, 2 response, 4 indication")
    ap.add_argument("--tlvs", help="print full TLVs for this message id, e.g. 0x0022")
    ap.add_argument("--count", action="store_true", help="summarise instead of listing")
    args = ap.parse_args()

    want = int(args.tlvs, 0) if args.tlvs else None
    seen = {}
    order = []
    for typ, txn, mid, tlvs in frames(args.path):
        if args.type is not None and typ != args.type:
            continue
        if args.count:
            seen.setdefault((typ, mid), 0)
            seen[(typ, mid)] += 1
            if (typ, mid) not in order:
                order.append((typ, mid))
            continue
        if want is not None and mid != want:
            continue
        desc = " ".join("%02x:%s" % (t, v.hex() if len(v) <= 24 else "%dB" % len(v))
                        for t, v in tlvs)
        print("%-4s txn=%-5d 0x%04x  %s" % (NAMES.get(typ, str(typ)), txn, mid, desc))

    for key in order:
        print("%-4s 0x%04x  x%d" % (NAMES.get(key[0], str(key[0])), key[1], seen[key]))


if __name__ == "__main__":
    sys.exit(main())
