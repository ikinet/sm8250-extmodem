#!/usr/bin/env python3
"""m302: IPA QMI (service 0x31) probe for the SDX55M.

The modem's IPA is a QMI peer on QRTR with two instances:

    0x31 / instance 1  = A5 side (the *host* is the server; the modem connects
                         to it and sends INIT_MODEM_DRIVER_CMPLT (0x0035),
                         MHI_ALLOC_CHANNEL (0x003D), CONFIG (0x0027), ...)
    0x31 / instance 2  = Q6 side (the *modem* is the server; the host is the
                         client and sends INIT_MODEM_DRIVER (0x0021))

Reference: kernel_lmi/drivers/platform/msm/ipa/ipa_v3/ipa_qmi_service.c
    #define IPA_A5_SERVICE_SVC_ID 0x31
    #define IPA_A5_SERVICE_INS_ID 1
    #define IPA_Q6_SERVICE_SVC_ID 0x31
    #define IPA_Q6_SERVICE_INS_ID 2
    #define IPA_A5_SVC_VERS 1

The point of this script is *listening*: register the A5 server first, then
optionally poke the Q6 client, and dump every packet in both directions.  The
modem will tell us which of the optional TLVs it actually wants instead of us
guessing the IPA SRAM partition offsets out of the downstream driver.

Modes:
    services                 dump the QRTR name table, flag 0x31
    serve                    register 0x31/1 and answer everything with success
    init [--tlv ...]         send 0x0021 INIT_MODEM_DRIVER to 0x31/2
    both                     serve in the background + init  (the useful one)

Every inbound request is logged with its TLVs decoded against the tables below.
"""
import argparse
import binascii
import random
import select
import socket
import struct
import sys
import time

QRTR_PORT_CTRL = 0xFFFFFFFE
QRTR_NODE_BCAST = 0xFFFFFFFF
QRTR_TYPE_NEW_SERVER = 4
QRTR_TYPE_NEW_LOOKUP = 10

IPA_SVC = 0x31
# qrtr announces a QMI service with instance = (instance_id << 8) | version.
# WDS shows up as 0x0001 (= instance 0, version 1); the two IPA roles are
# instance 1 (A5, host) and instance 2 (Q6, modem), both version 1.
IPA_A5_INST = 0x0101
IPA_Q6_INST = 0x0201

# Message IDs, from include/uapi/linux/ipa_qmi_service_v01.h
MSG_NAMES = {
    0x0020: "INDICATION_REGISTER",
    0x0021: "INIT_MODEM_DRIVER",
    0x0022: "INIT_MODEM_DRIVER_IND",
    0x0023: "DATA_USAGE_QUOTA_REACHED_IND",
    0x0024: "INSTALL_UL_FIREWALL_RULES_IND",
    0x0025: "REMOVE_UL_FIREWALL_RULES_IND",
    0x0026: "INSTALL_FILTER_RULE",
    0x0027: "CONFIG",
    0x0028: "CONFIG_IND",
    0x0029: "FILTER_INSTALLED_NOTIF",
    0x002A: "GET_PROFILE",
    0x002B: "SET_PROFILE",
    0x0034: "MHI_ALLOC_CHANNEL_IND",
    0x0035: "INIT_MODEM_DRIVER_CMPLT",
    0x0036: "MHI_RDY_IND",
    0x003B: "MHI_CLK_VOTE",
    0x003C: "MHI_CLK_VOTE_IND",
    0x003D: "MHI_ALLOC_CHANNEL",
    0x003E: "MHI_DEALLOC_CHANNEL",
}

# TLV numbers for INIT_MODEM_DRIVER_REQ (host -> modem, 0x0021), taken from
# ipa3_init_modem_driver_req_msg_data_v01_ei[] in ipa_qmi_service_v01.c.
INIT_DRIVER_TLV = {
    0x10: "platform_type",
    0x11: "hdr_tbl_info",
    0x12: "v4_route_tbl_info",
    0x13: "v6_route_tbl_info",
    0x14: "v4_filter_tbl_start_addr",
    0x15: "v6_filter_tbl_start_addr",
    0x16: "modem_mem_info",
    0x17: "ctrl_comm_dest_end_pt",
    0x18: "is_ssr_bootup",
    0x19: "hdr_proc_ctx_tbl_info",
    0x1A: "zip_tbl_info",
    0x1B: "v4_hash_route_tbl_info",
    0x1C: "v6_hash_route_tbl_info",
    0x1D: "v4_hash_filter_tbl_start_addr",
    0x1E: "v6_hash_filter_tbl_start_addr",
    0x1F: "hw_stats_quota_base_addr",
    0x20: "hw_stats_quota_size",
    0x21: "hw_drop_stats_base_addr",
    0x22: "hw_drop_stats_table_size",
}


def ts():
    return time.strftime("%H:%M:%S")


def log(msg):
    print(f"[{ts()}] {msg}", flush=True)


def hexs(b):
    return binascii.hexlify(b, b" ").decode()


def mksock():
    return socket.socket(socket.AF_QIPCRTR, socket.SOCK_DGRAM)


def bind_any(s, ports=(0x200, 0x201, 0x202, 0x203, 0x204, 0)):
    for p in ports:
        try:
            s.bind((1, p))
            return s.getsockname()[1]
        except OSError:
            continue
    raise RuntimeError("no free QRTR port")


def parse_qmi(d):
    """-> (type, txn, msg_id, [(tlv, payload), ...]) or None."""
    if len(d) < 7:
        return None
    typ, txn, mid, tlen = struct.unpack("<BHHH", d[:7])
    out, off = [], 7
    end = 7 + tlen
    while off + 3 <= end and off + 3 <= len(d):
        t = d[off]
        ln = struct.unpack("<H", d[off + 1:off + 3])[0]
        out.append((t, d[off + 3:off + 3 + ln]))
        off += 3 + ln
    return typ, txn, mid, out


def describe(mid, tlvs, tlvmap=None):
    name = MSG_NAMES.get(mid, "?")
    parts = []
    for t, v in tlvs:
        label = (tlvmap or {}).get(t, "")
        parts.append(f"tlv 0x{t:02x}{'(' + label + ')' if label else ''} "
                     f"len {len(v)}: {hexs(v)}")
    return name, parts


def discover(wait=2.5):
    s = mksock()
    bind_any(s)
    s.settimeout(0.3)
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
        cmd, svc, inst, nd, port = struct.unpack("<5I", d[:20])
        if cmd == QRTR_TYPE_NEW_SERVER:
            out.append((svc, inst, nd, port))
    s.close()
    return sorted(out)


def find(service, instance, wait=3.0):
    """Targeted lookup; returns (node, port) or None."""
    s = mksock()
    bind_any(s)
    s.settimeout(0.3)
    s.sendto(struct.pack("<5I", QRTR_TYPE_NEW_LOOKUP, service, instance, 0, 0),
             (1, QRTR_PORT_CTRL))
    end, hit = time.time() + wait, None
    while time.time() < end:
        try:
            d, _ = s.recvfrom(4096)
        except socket.timeout:
            continue
        if len(d) < 20:
            continue
        cmd, svc, inst, nd, port = struct.unpack("<5I", d[:20])
        if cmd == QRTR_TYPE_NEW_SERVER and svc == service and inst == instance:
            hit = (nd, port)
            break
    s.close()
    return hit


def register_server(sock, port, service=IPA_SVC, instance=IPA_A5_INST):
    """Advertise service/instance on the local node via qrtr-ns.

    ctrl_cmd_new_server() ignores the node/port in the packet when the sender
    is the local node, so binding to (1, port) is all that is required.
    """
    pkt = struct.pack("<5I", QRTR_TYPE_NEW_SERVER, service, instance, 1, port)
    sock.sendto(pkt, (1, QRTR_PORT_CTRL))


def qmi_request(sock, dst, msg_id, tlvs, txn=None, timeout=5.0):
    txn = txn if txn is not None else random.randint(1, 0xFFFE)
    body = b"".join(struct.pack("<BH", t, len(v)) + v for t, v in tlvs)
    pkt = struct.pack("<BHHH", 0x00, txn, msg_id, len(body)) + body
    sock.sendto(pkt, dst)
    end = time.time() + timeout
    while time.time() < end:
        r, _, _ = select.select([sock], [], [], 0.3)
        if not r:
            continue
        d = sock.recv(8192)
        p = parse_qmi(d)
        if not p:
            continue
        typ, rtxn, mid, rt = p
        if rtxn != txn:
            log(f"  (stray txn {rtxn} mid 0x{mid:04x} type {typ})")
            continue
        return typ, mid, rt
    return None, None, None


def qmi_response(sock, dst, txn, msg_id, tlvs):
    body = b"".join(struct.pack("<BH", t, len(v)) + v for t, v in tlvs)
    pkt = struct.pack("<BHHH", 0x02, txn, msg_id, len(body)) + body
    sock.sendto(pkt, dst)


def cmd_services():
    rows = discover()
    log(f"{len(rows)} services")
    for svc, inst, nd, port in rows:
        mark = ""
        if svc == IPA_SVC:
            mark = "   <<< IPA"
        if nd == 3:
            mark += "  [modem]"
        print(f"  service=0x{svc:04x} instance=0x{inst:04x} node={nd} "
              f"port={port}{mark}")
    hit = find(IPA_SVC, IPA_Q6_INST)
    log(f"lookup 0x31/2 -> {hit}")
    hit = find(IPA_SVC, IPA_A5_INST)
    log(f"lookup 0x31/1 -> {hit}")


def serve(srv, duration, answer=True, logfile=None):
    """Answer modem requests on the A5 server socket."""
    end = time.time() + duration
    srv.settimeout(0.5)
    while time.time() < end:
        try:
            d, src = srv.recvfrom(8192)
        except socket.timeout:
            continue
        p = parse_qmi(d)
        if not p:
            log(f"raw {len(d)}B from {src}: {hexs(d)}")
            continue
        typ, txn, mid, tlvs = p
        name, parts = describe(mid, tlvs)
        log(f"RX from {src} type 0x{typ:02x} mid 0x{mid:04x} ({name}) "
            f"txn {txn} {len(tlvs)} tlv(s)")
        for line in parts:
            print(f"      {line}")
        if logfile:
            with open(logfile, "a") as fh:
                fh.write(f"{ts()} RX mid=0x{mid:04x} raw={d.hex()}\n")
        if typ != 0x00:
            continue
        if answer:
            # Every IPA response starts with the standard result struct at
            # TLV 0x02 ({u16 result, u16 error}); success is all-zero.
            qmi_response(srv, src, txn, mid, [(0x02, struct.pack("<HH", 0, 0))])
            log(f"TX resp mid 0x{mid:04x} txn {txn} result=0")


def cmd_serve(args):
    srv = mksock()
    port = bind_any(srv)
    register_server(srv, port)
    log(f"registered service 0x31 instance 1 on port {port}")
    time.sleep(0.5)
    serve(srv, args.secs, answer=not args.no_answer, logfile=args.log)


def cmd_init(args):
    dst = find(IPA_SVC, IPA_Q6_INST)
    if not dst:
        log("service 0x31/2 not advertised by the modem - nothing to send to")
        return 1
    log(f"Q6 IPA service at node {dst[0]} port {dst[1]}")
    tlvs = [(0x10, struct.pack("<i", args.platform_type))]
    for spec in args.tlv:
        t, hx = spec.split("=", 1)
        tlvs.append((int(t, 0), binascii.unhexlify(hx)))
    name, parts = describe(0x0021, tlvs, INIT_DRIVER_TLV)
    log(f"TX 0x0021 ({name}) to {dst}:")
    for line in parts:
        print(f"      {line}")
    s = mksock()
    bind_any(s)
    typ, mid, rt = qmi_request(s, dst, 0x0021, tlvs, timeout=args.timeout)
    if typ is None:
        log("no response")
        return 1
    name, parts = describe(mid, rt)
    log(f"RX type 0x{typ:02x} mid 0x{mid:04x} ({name}) {len(rt)} tlv(s)")
    for line in parts:
        print(f"      {line}")
    return 0


def cmd_both(args):
    srv = mksock()
    port = bind_any(srv)
    register_server(srv, port)
    log(f"registered service 0x31 instance 1 on port {port}")
    time.sleep(0.5)

    dst = find(IPA_SVC, IPA_Q6_INST)
    if not dst:
        log("service 0x31/2 not advertised; serving only")
    else:
        log(f"Q6 IPA service at node {dst[0]} port {dst[1]}")
        tlvs = [(0x10, struct.pack("<i", args.platform_type))]
        for spec in args.tlv:
            t, hx = spec.split("=", 1)
            tlvs.append((int(t, 0), binascii.unhexlify(hx)))
        s = mksock()
        bind_any(s)
        name, parts = describe(0x0021, tlvs, INIT_DRIVER_TLV)
        log(f"TX 0x0021 ({name}):")
        for line in parts:
            print(f"      {line}")
        typ, mid, rt = qmi_request(s, dst, 0x0021, tlvs, timeout=args.timeout)
        if typ is None:
            log("no response to 0x0021")
        else:
            name, parts = describe(mid, rt)
            log(f"RX type 0x{typ:02x} mid 0x{mid:04x} ({name})")
            for line in parts:
                print(f"      {line}")
        s.close()

    serve(srv, args.secs, answer=not args.no_answer, logfile=args.log)
    return 0


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("mode", choices=["services", "serve", "init", "both"])
    ap.add_argument("--secs", type=int, default=60)
    ap.add_argument("--timeout", type=float, default=5.0)
    ap.add_argument("--platform-type", type=int, default=3,
                    help="3 = MSM_ANDROID, 2 = LE, 6 = LE_MHI")
    ap.add_argument("--tlv", action="append", default=[],
                    help="extra TLV as num=hex, e.g. 0x17=04000000")
    ap.add_argument("--no-answer", action="store_true")
    ap.add_argument("--log")
    a = ap.parse_args()
    if a.mode == "services":
        cmd_services()
    elif a.mode == "serve":
        cmd_serve(a)
    elif a.mode == "init":
        return cmd_init(a)
    else:
        return cmd_both(a)
    return 0


if __name__ == "__main__":
    sys.exit(main())
