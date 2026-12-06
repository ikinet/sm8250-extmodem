#!/usr/bin/env python3
"""Try to bring up the IMS PDN (apn=ims) on enuma, same path as wds-up.py.

Reuses the proven sequence:
    0x00A2 bind (TLV 0x10/0x11 + 0x13 tethered) -> 0x00AF -> 0x004D(04)
    -> 0x0020 (APN only) -> 0x002D (mask 0xffffffff)

The IMS PDN is a second call with a different mux id. Upstream mhi_net does
not add a QMAP header, so a second call on the same IP_HW0 cannot be
addressed separately -- this script only answers "does the modem grant an
IMS call at all", which is the prerequisite for any SIP work.

Usage:
    sudo python3 ims-pdn.py [--mux N] [--hold SECS]
"""
import argparse
import os
import select
import socket
import struct
import sys
import time

WDS_PORT = 50


def log(*a):
    print(time.strftime("%H:%M:%S"), *a, flush=True)


class Qmi:
    def __init__(self, node=3, port=WDS_PORT):
        self.s = socket.socket(socket.AF_QIPCRTR, socket.SOCK_DGRAM)
        self.s.connect((node, port))
        self.s.settimeout(1.0)
        self.txn = 0

    def call(self, msg_id, tlvs, timeout=10.0):
        self.txn = (self.txn + 1) & 0xFFFF or 1
        body = b"".join(struct.pack("<BH", t, len(v)) + v for t, v in tlvs)
        pkt = struct.pack("<BHHH", 0x00, self.txn, msg_id, len(body)) + body
        self.s.send(pkt)
        end = time.time() + timeout
        while time.time() < end:
            r, _, _ = select.select([self.s], [], [], 0.3)
            if not r:
                continue
            d = self.s.recv(8192)
            if len(d) < 7:
                continue
            typ, rtxn, mid, tlen = struct.unpack("<BHHH", d[:7])
            if rtxn != self.txn:
                continue
            out, off = [], 7
            while off + 3 <= 7 + tlen:
                t = d[off]
                ln = struct.unpack("<H", d[off + 1:off + 3])[0]
                out.append((t, d[off + 3:off + 3 + ln]))
                off += 3 + ln
            return out
        return None

    def step(self, msg_id, tlvs, tag, timeout=10.0):
        rsp = self.call(msg_id, tlvs, timeout)
        if rsp is None:
            log("%-10s 0x%04x NO RESPONSE" % (tag, msg_id))
            return None
        res = err = None
        for t, v in rsp:
            if t == 0x02 and len(v) >= 4:
                res, err = struct.unpack("<HH", v[:4])
        log("%-10s 0x%04x result=%s error=%s" % (tag, msg_id, res,
                                                 "0x%04x" % err if err else "-"))
        return rsp if res == 0 else None


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--mux", type=int, default=1, help="QMAP mux id for the IMS call")
    ap.add_argument("--apn", default="ims")
    ap.add_argument("--hold", type=float, default=0, help="seconds to hold the call")
    a = ap.parse_args()

    q = Qmi()

    # Bind with the IMS mux. Try a few endpoint/iface pairs: the SDX55 exposes
    # more than one MHI data interface and only some combinations are legal for
    # a second call.
    ep_if = [tuple(int(x) for x in s.split(","))
             for s in os.environ.get("SM_EPIF", "3,4;3,5;4,4;2,4").split(";")]
    bound = False
    for ep_type, ep_id in ep_if:
        bind = [
            (0x13, struct.pack("<I", 1)),
            (0x10, struct.pack("<II", ep_type, ep_id)),
            (0x11, bytes([a.mux & 0xFF])),
        ]
        log("bind ep=%d,%d mux=%d" % (ep_type, ep_id, a.mux))
        if q.step(0x00A2, bind, "bind") is not None:
            bound = True
            break
    if not bound:
        return 1
    q.step(0x00AF, [(0x01, struct.pack("<I", 1))], "00af")
    if q.step(0x004D, [(0x01, bytes([0x04]))], "fmt4") is None:
        return 1

    trials = [
        ("apn+v4v6", [(0x14, a.apn.encode()), (0x19, bytes([0x06]))]),
        ("apn+v6", [(0x14, a.apn.encode()), (0x19, bytes([0x05]))]),
        ("apn+v4v6+p2", [(0x14, a.apn.encode()), (0x19, bytes([0x06])),
                         (0x31, bytes([2]))]),
        ("apn+prof2", [(0x14, a.apn.encode()), (0x31, bytes([2]))]),
        ("apn+prof2+id", [(0x14, a.apn.encode()), (0x31, bytes([2])),
                          (0x3E, struct.pack("<Q", 2))]),
        ("prof2", [(0x31, bytes([2]))]),
        ("apn-only", [(0x14, a.apn.encode())]),
        ("apn+v4", [(0x14, a.apn.encode()), (0x19, bytes([0x04]))]),
        ("lmi-full", [(0x14, a.apn.encode()), (0x16, bytes([0])),
                      (0x19, bytes([0x04])), (0x35, bytes([1])),
                      (0x39, bytes([0])), (0x3D, bytes([1])),
                      (0x31, bytes([2])), (0x3E, struct.pack("<Q", 2))]),
    ]
    rsp = None
    for name, tl in trials:
        rsp = q.step(0x0020, tl, "start/" + name, timeout=25.0)
        if rsp is not None:
            log("succeeded with " + name)
            break
    if rsp is None:
        return 1

    handle = next((v for t, v in rsp if t == 0x01 and len(v) == 4), None)
    log("handle %s" % (handle.hex() if handle else None))
    if not handle:
        return 1

    rsp = q.step(0x002D, [(0x10, struct.pack("<I", 0xFFFFFFFF))], "rt", timeout=12.0)
    if rsp is None:
        return 1

    ip = mask = gw = mtu = None
    dns = []
    for t, v in rsp:
        if t == 0x02:
            continue
        log("   rt tlv 0x%02x len=%d %s" % (t, len(v), v.hex()))
        if t == 0x1E and len(v) == 4:
            ip = socket.inet_ntoa(v[::-1])
        elif t == 0x20 and len(v) == 4:
            gw = socket.inet_ntoa(v[::-1])
        elif t == 0x21 and len(v) == 4:
            mask = socket.inet_ntoa(v[::-1])
        elif t == 0x29 and len(v) >= 2:
            mtu = struct.unpack("<H", v[:2])[0]
        elif t in (0x15, 0x16) and len(v) == 4:
            dns.append(socket.inet_ntoa(v[::-1]))

    log("IMS CALL: ip=%s gw=%s mask=%s mtu=%s dns=%s" % (ip, gw, mask, mtu, dns))

    if a.hold:
        log("holding for %ss (mux %d)" % (a.hold, a.mux))
        end = time.time() + a.hold
        while time.time() < end:
            time.sleep(20)
            r = q.call(0x0022, [], 5.0)
            res = next((v[:2] for t, v in (r or []) if t == 0x02), None)
            log("0x0022 %s" % (res.hex() if res else "no reply"))
    return 0


if __name__ == "__main__":
    sys.exit(main())
