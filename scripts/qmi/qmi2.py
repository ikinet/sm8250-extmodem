#!/usr/bin/env python3
"""Minimal QMI-over-QRTR client (corrected constants for this tree)."""
import argparse, random, select, socket, struct, sys, time

QRTR_PORT_CTRL = 0xfffffffe      # include/uapi/linux/qrtr.h
QRTR_NODE_BCAST = 0xFFFFFFFF
QRTR_TYPE_NEW_SERVER = 4      # HELLO=2 BYE=3 NEW_SERVER=4 DEL_SERVER=5
QRTR_TYPE_NEW_LOOKUP = 10        # enum starts at DATA=1

def mksock():
    return socket.socket(socket.AF_QIPCRTR, socket.SOCK_DGRAM)

def discover(node=1, wait=2.0):
    """List servers from qrtr-ns.

    Must bind first and use sendto(): an unbound connect()+send() gets no
    replies at all, which is why this returned an empty list for hours
    (qrtr-probe.py, which does bind, saw 22 services at the same moment).
    """
    s = mksock()
    try:
        s.bind((1, 0x100))
    except OSError:
        pass
    s.settimeout(0.3)
    # The name service is local: qrtr-probe.py sends to node 1 and gets the
    # whole table, while sending to the modem's node returns nothing.
    s.sendto(struct.pack("<5I", QRTR_TYPE_NEW_LOOKUP, 0, 0, 0, 0),
             (1, QRTR_PORT_CTRL))
    out, end = [], time.time() + wait
    while time.time() < end:
        try:
            d, _ = s.recvfrom(4096)
        except socket.timeout:
            continue
        if len(d) < 20:
            continue
        cmd, svc, inst, nd, port = struct.unpack("<IIIII", d[:20])
        if cmd == QRTR_TYPE_NEW_SERVER:
            out.append((svc, inst, nd, port))
    return out

def call(port, msg_id, tlvs, node=3, timeout=6.0, raw=False):
    s = mksock()
    s.connect((node, port))
    txn = random.randint(1, 0xfffe)
    body = b"".join(struct.pack("<BH", t, len(v)) + v for t, v in tlvs)
    pkt = struct.pack("<BHHH", 0x00, txn, msg_id, len(body)) + body
    if raw:
        print("TX", pkt.hex(), flush=True)
    s.send(pkt)
    end = time.time() + timeout
    while time.time() < end:
        r, _, _ = select.select([s], [], [], 0.3)
        if not r:
            continue
        d = s.recv(8192)
        if raw:
            print("RX", d.hex(), flush=True)
        if len(d) < 7:
            continue
        typ, rtxn, mid, tlen = struct.unpack("<BHHH", d[:7])
        if rtxn != txn:
            continue
        out, off = [], 7
        while off + 3 <= 7 + tlen:
            t = d[off]
            ln = struct.unpack("<H", d[off+1:off+3])[0]
            out.append((t, d[off+3:off+3+ln]))
            off += 3 + ln
        return typ, mid, out
    return None, None, None

def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("cmd", choices=["discover", "call"])
    ap.add_argument("port", nargs="?", type=lambda x: int(x, 0))
    ap.add_argument("msg_id", nargs="?", type=lambda x: int(x, 0))
    ap.add_argument("--tlv", action="append", default=[])
    ap.add_argument("--node", type=int, default=3)
    ap.add_argument("--timeout", type=float, default=6.0)
    ap.add_argument("--raw", action="store_true")
    a = ap.parse_args()

    if a.cmd == "discover":
        for svc, inst, nd, port in sorted(discover()):
            print("svc=%-4d inst=%-6d node=%-3d port=%-3d" % (svc, inst, nd, port))
        return 0

    tlvs = []
    for spec in a.tlv:
        t, _, h = spec.partition(":")
        tlvs.append((int(t, 0), bytes.fromhex(h)))
    typ, mid, rsp = call(a.port, a.msg_id, tlvs, a.node, a.timeout, a.raw)
    if rsp is None:
        print("  -> no response")
        return 1
    res = err = None
    for t, v in rsp:
        if t == 0x02 and len(v) >= 4:
            res, err = struct.unpack("<HH", v[:4])
        else:
            print("  TLV 0x%02x len=%d %s" % (t, len(v), v.hex()))
    print("  => result=%s error=%s" % (res, "0x%04x" % err if err is not None else "?"))
    return 0

if __name__ == "__main__":
    sys.exit(main())
