#!/usr/bin/env python3
"""QMI Peripheral Manager (service 0x35) server over QRTR.

Why this exists (MODEM_BRINGUP M222): on Android, killing `pm-service` makes the
modem reset within one second, and `pm-service` publishes **no** host service
except QMI 0x35. Reverse-engineering `/vendor/bin/pm-service` (crDroid lmi,
extracted from vendor.new.dat.br) gives the whole protocol:

  service object @ .data 0xe4e0
    +0x00 idl_version      = 6
    +0x08 service_id       = 0x35        <- QMI Peripheral Manager
    +0x0c max_service_len  = 7
    +0x10 u16 count[3]     = 3,3,3       (req/resp/ind)
    +0x18 ptr table[3]     = 0x4d98 / 0x4daa / 0x4dbc

  message tables (6-byte entries: msg_id u16, type u16, max_len u16)
    req : 0x20 type 0 | 0x21 type 3 | 0x22 type 6
    resp: 0x20 type 1 | 0x21 type 4 | 0x22 type 7
    ind : 0x20 type 2 | 0x21 type 5 | 0x22 type 8
    every entry max_len = 7  -> one TLV: 1+2+4

  pm-service handles them in qmiServerProcessRequest (0x7688):
    w2 (msg_id) == 0x22 -> 0x793c
                 == 0x21 -> "QMI service system restart request from %s"
                 == 0x20 -> "QMI service peripheral restart request"
    the request body's first u32 is an index into the peripheral name table at
    .data.rel.ro 0xc030 (stride 32): APPS, MPSS, WCNSS, ADSP, MDM, QSC
    index > 5 -> the name is logged as "unknown"

  peripheral names come from libperipheral_client's binder API, but pm-service
  itself only imports qmi_csi_* (server side) -- there is no qmi_cci client
  call in it. So the modem (MPSS) is a QMI *client* of the AP's PM service and
  can ask the AP to restart/shutdown a peripheral or the system.

  That is what makes `kill -9 pm-service` fatal for the modem: its PM client
  loses the server.

This script publishes 0x35 on node 1 and answers everything, logging every
packet, so the first thing we learn is whether MPSS ever looks it up at all.

usage: pm-qrtr.py [--service 0x35] [--instances 0,1,2,3] [--port 0x1210]
                  [--secs N] [--out FILE] [--quiet]

NOTE on instances: every instance needs its own QRTR port. Publishing several
instances from one socket (same port) leaves only the last one in the kernel
name service -- a scan then shows a single instance and a client asking for any
other instance gets nothing. That mistake made the first run of this experiment
inconclusive (M222), so each instance now gets port+index.
"""
import argparse
import os
import select
import socket
import struct
import sys
import time

AF_QIPCRTR = 42
QRTR_PORT_CTRL = 0xFFFFFFFE
LOCAL_NODE = 1
T_NEW_SERVER = 4
T_DEL_SERVER = 5

QMI_REQ, QMI_RESP, QMI_IND = 0x00, 0x02, 0x04

# QMI CTL messages that libqmi_csi answers internally; a hand-written server
# has to answer them itself or the client never gets a client id.
MSG_GET_CLIENT_ID = 0x0022
MSG_RELEASE_CLIENT_ID = 0x0023

PERIPHERALS = ["APPS", "MPSS", "WCNSS", "ADSP", "MDM", "QSC"]

_out = None
_quiet = False


def log(msg):
    if _quiet:
        return
    line = "[%s] %s" % (time.strftime("%H:%M:%S"), msg)
    print(line, flush=True)
    if _out:
        _out.write(line + "\n")
        _out.flush()


def hexdump(b, limit=64):
    s = b[:limit].hex()
    out = " ".join(s[i:i + 2] for i in range(0, len(s), 2))
    if len(b) > limit:
        out += " ...(%d bytes)" % len(b)
    return out


def parse_tlvs(buf):
    """[(type, value), ...]; stops quietly at a truncated tail."""
    out = []
    off = 0
    while off + 3 <= len(buf):
        t = buf[off]
        ln = struct.unpack_from("<H", buf, off + 1)[0]
        val = buf[off + 3:off + 3 + ln]
        if len(val) != ln:
            out.append((t, val))
            break
        out.append((t, val))
        off += 3 + ln
    return out


def tlv(t, val):
    return bytes([t]) + struct.pack("<H", len(val)) + val


def result_tlv(result=0, error=0):
    return tlv(0x02, struct.pack("<HH", result, error))


def main():
    global _out, _quiet
    ap = argparse.ArgumentParser()
    ap.add_argument("--service", type=lambda s: int(s, 0), default=0x35)
    ap.add_argument("--instances", default="0,1,2,3")
    ap.add_argument("--port", type=lambda s: int(s, 0), default=0x1210)
    ap.add_argument("--secs", type=int, default=0)
    ap.add_argument("--out", default=None)
    ap.add_argument("--quiet", action="store_true")
    args = ap.parse_args()

    _quiet = args.quiet
    if args.out:
        _out = open(args.out, "a")

    instances = [int(x, 0) for x in args.instances.split(",") if x.strip()]

    # One socket (and therefore one port) per instance: see the note at the top.
    socks = {}
    for inst in instances:
        port = args.port + inst
        sk = socket.socket(AF_QIPCRTR, socket.SOCK_DGRAM)
        sk.bind((LOCAL_NODE, port))
        sk.sendto(struct.pack("<5I", T_NEW_SERVER, args.service, inst,
                              LOCAL_NODE, port),
                  (LOCAL_NODE, QRTR_PORT_CTRL))
        socks[sk] = (inst, port)
    log("published QMI service 0x%x instances %s on node %d ports 0x%x..0x%x"
        % (args.service, instances, LOCAL_NODE, args.port,
           args.port + max(instances)))

    clients = {}
    next_cid = 1
    pkts = 0
    t0 = time.time()
    print("READY", flush=True)

    while True:
        if args.secs and time.time() - t0 >= args.secs:
            log("timeout after %ds, %d packet(s)" % (args.secs, pkts))
            break
        ready, _, _ = select.select(list(socks), [], [], 1.0)
        for sk in ready:
            inst, port = socks[sk]
            try:
                data, addr = sk.recvfrom(8192)
            except OSError as exc:
                log("recv error: %s" % exc)
                continue

            pkts += 1
            node, peer = addr
            if len(data) < 7:
                log("short packet (%d B) on inst %d from %d:%d %s"
                    % (len(data), inst, node, peer, hexdump(data)))
                continue

            mtype, txn, msg_id, mlen = struct.unpack_from("<BHHH", data, 0)
            body = data[7:7 + mlen]
            tlvs = parse_tlvs(body)
            tdesc = " ".join("t%02x/%d=%s" % (t, len(v), v.hex())
                             for t, v in tlvs)

            if mtype != QMI_REQ:
                log("rx inst %d type=0x%02x (not a request) msg=0x%04x "
                    "from %d:%d  %s"
                    % (inst, mtype, msg_id, node, peer, tdesc))
                continue

            if msg_id == MSG_GET_CLIENT_ID:
                svc = tlvs[0][1][0] if tlvs and tlvs[0][1] else args.service
                cid = clients.get((node, peer))
                if cid is None:
                    cid = next_cid
                    next_cid = (next_cid % 254) + 1
                    clients[(node, peer)] = cid
                resp = result_tlv() + tlv(0x01, bytes([cid]))
                log("GET_CLIENT_ID on inst %d from %d:%d svc=0x%02x -> "
                    "client_id=%d" % (inst, node, peer, svc, cid))
            elif msg_id == MSG_RELEASE_CLIENT_ID:
                clients.pop((node, peer), None)
                resp = result_tlv()
                log("RELEASE_CLIENT_ID on inst %d from %d:%d" % (inst, node, peer))
            elif msg_id in (0x20, 0x21, 0x22):
                # 4-byte TLV 0x01 = index into APPS/MPSS/WCNSS/ADSP/MDM/QSC
                idx = struct.unpack_from("<I", tlvs[0][1], 0)[0] if tlvs and len(tlvs[0][1]) >= 4 else None
                name = PERIPHERALS[idx] if idx is not None and idx < len(PERIPHERALS) else "?"
                log("PM msg 0x%02x (%s) on inst %d from %d:%d idx=%s -> %s"
                    % (msg_id, {0x20: "peripheral restart",
                                0x21: "system restart",
                                0x22: "system shutdown"}[msg_id],
                       inst, node, peer, idx, name))
                resp = result_tlv()
            else:
                log("unknown msg 0x%04x on inst %d from %d:%d  %s"
                    % (msg_id, inst, node, peer, tdesc))
                resp = result_tlv(0x0001, 0x0011)   # failure / invalid message

            pkt = struct.pack("<BHHH", QMI_RESP, txn, msg_id, len(resp)) + resp
            sk.sendto(pkt, (node, peer))

    for sk, (inst, port) in socks.items():
        sk.sendto(struct.pack("<5I", T_DEL_SERVER, args.service, inst,
                              LOCAL_NODE, port),
                  (LOCAL_NODE, QRTR_PORT_CTRL))
    log("done: %d packet(s)" % pkts)
    return 0


if __name__ == "__main__":
    sys.exit(main())
