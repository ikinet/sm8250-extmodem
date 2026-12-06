#!/usr/bin/env python3
"""Find the "endpoint info" TLV that WDS_Start_Network needs on this firmware.

WDS_Start_Network (0x0020) fails with InvalidOperation (0x46) on the SDX55M even
with a valid APN and profile, which reads as "no data path bound".  Qualcomm's
newer WDS_Start_Network_Interface is the same message plus an endpoint-info TLV
(the CSDN capture shows it reusing the identical TLV space 0x10-0x19 / 0x30-0x3x),
so brute-force the TLV type space and watch for the error to change.

Unknown TLVs are supposed to be ignored, so a change in the result is a hit.
"""
import select
import socket
import struct
import sys
import time

PORT = 52
NODE = 3
BASE = [(0x30, bytes([1])),                 # Technology Preference = 3GPP
        (0x19, bytes([1])),                 # IP Family Preference = IPv4
        (0x14, b"3GNET")]                   # APN

# ep_type=PCIE(3), iface/mux ids
EP12 = struct.pack("<III", 3, 1, 1)
EP8 = struct.pack("<II", 3, 1)


def tlvs(pairs):
    out = b""
    for t, v in pairs:
        out += struct.pack("<BH", t, len(v)) + v
    return out


def call(s, mid, body, timeout=1.5):
    s.send(struct.pack("<BHHH", 0, txn[0], mid, len(body)) + body)
    txn[0] = (txn[0] + 1) & 0xFFFF or 1
    end = time.time() + timeout
    while time.time() < end:
        r, _, _ = select.select([s], [], [], 0.05)
        if not r:
            continue
        d = s.recv(65536)
        if len(d) < 7:
            continue
        ty, tx, rmi, ln = struct.unpack_from("<BHHH", d, 0)
        if ty != 0x02:
            continue
        blob = d[7:7 + ln]
        i = 0
        while i + 3 <= len(blob):
            t, l = struct.unpack_from("<BH", blob, i)
            i += 3
            if t == 0x02 and l >= 4:
                res, err = struct.unpack_from("<HH", blob, i)
                return res, err, blob
            i += l
        return None, None, blob
    return "TIMEOUT", None, b""


txn = [0x1000]
s = socket.socket(socket.AF_QIPCRTR, socket.SOCK_DGRAM)
s.connect((NODE, PORT))

res, err, blob = call(s, 0x0020, tlvs(BASE))
print("baseline 0x0020 with APN+profile only: result=%s err=%s" % (res, hex(err) if err else err))
print("        %s" % blob.hex())

cands = list(range(0x1A, 0x30)) + list(range(0x34, 0x50))
for t in cands:
    for tag, ep in (("12B", EP12), ("8B", EP8)):
        res, err, blob = call(s, 0x0020, tlvs(BASE + [(t, ep)]))
        if err not in (0x0046, 0x0047):
            print("HIT tlv 0x%02x %s -> result=%s err=%s %s"
                  % (t, tag, res, hex(err) if err else err, blob.hex()), flush=True)
        elif res == 0:
            print("HIT tlv 0x%02x %s -> SUCCESS %s" % (t, tag, blob.hex()), flush=True)
print("sweep done")
s.close()
