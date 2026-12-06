#!/usr/bin/env python3
"""Test client for pdmapper.py: send SERVREG_LOC_GET_DOMAIN_LIST and decode it.

usage: servreg_test.py [name] [port]
"""
import socket
import struct
import sys

AF_QIPCRTR = 42
SERVREG_QMI_SERVICE = 64
GET_DOMAIN_LIST = 33

name = sys.argv[1] if len(sys.argv) > 1 else "tms/servreg"
port = int(sys.argv[2], 0) if len(sys.argv) > 2 else 0x1E40

s = socket.socket(AF_QIPCRTR, socket.SOCK_DGRAM)
s.bind((1, 0x2E40))
s.settimeout(3)

body = bytes([1]) + struct.pack("<H", len(name)) + name.encode()
pkt = struct.pack("<BHHH", 0, 7, GET_DOMAIN_LIST, len(body)) + body
s.sendto(pkt, (1, port))
print("sent GET_DOMAIN_LIST name=%r to port %d" % (name, port))

try:
    data, addr = s.recvfrom(4096)
except socket.timeout:
    print("no reply")
    sys.exit(1)

typ, txn, msg_id, mlen = struct.unpack_from("<BHHH", data, 0)
print("reply type=%d txn=%d msg=0x%02x len=%d" % (typ, txn, msg_id, mlen))
i, tlvs = 7, {}
while i + 3 <= len(data):
    t = data[i]
    ln = struct.unpack_from("<H", data, i + 1)[0]
    tlvs[t] = data[i + 3:i + 3 + ln]
    i += 3 + ln

if 2 in tlvs:
    print("  result=%d error=%d" % struct.unpack("<HH", tlvs[2][:4]))
if 16 in tlvs:
    print("  total_domains=%d" % struct.unpack("<H", tlvs[16][:2])[0])
if 17 in tlvs:
    print("  db_revision=%d" % struct.unpack("<H", tlvs[17][:2])[0])
if 18 in tlvs:
    v = tlvs[18]
    n = v[0]
    off = 1
    for k in range(n):
        sl = v[off]
        nm = v[off + 1:off + 1 + sl].decode()
        off += 1 + sl
        inst = struct.unpack_from("<I", v, off)[0]
        off += 4
        sdv = v[off]
        off += 1
        sd = struct.unpack_from("<I", v, off)[0]
        off += 4
        print("  [%d] domain=%s instance=%d sdv=%d sd=%d" % (k, nm, inst, sdv, sd))
