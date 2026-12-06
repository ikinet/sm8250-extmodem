#!/usr/bin/env python3
"""Minimal QMI-over-QRTR client.

libqmi implements the CTL service locally and never asks the modem for a client
id, so a QMI client on QRTR is identified purely by its source QRTR port.  That
means we can skip QMUX/CTL entirely: open a socket, connect it to (node, port)
and speak the bare QMI framing

    u8 type | u16 txn | u16 msg_id | u16 tlv_len | TLVs

which is exactly what libqmi's qmi-endpoint-qrtr.c puts on the wire
("Build raw QRTR message without QMUX/QRTR header").

Usage:
    qmi_raw.py discover [--node N]
    qmi_raw.py call SERVICE MSG_ID [--tlv TYPE:HEX]... [--node N] [--timeout S]
"""
import argparse
import random
import select
import socket
import struct
import sys
import time

QRTR_NODE_BCAST = 0xFFFFFFFF
QRTR_PORT_CTRL = 0
QRTR_TYPE_NEW_SERVER = 3
QRTR_TYPE_DEL_SERVER = 4
QRTR_TYPE_NEW_LOOKUP = 9

QMI_TYPE_REQUEST = 0x00
QMI_TYPE_RESPONSE = 0x02
QMI_TYPE_INDICATION = 0x04

QMI_TLV_RESULT = 0x02

QMI_SERVICES = {
    0: "ctl", 1: "wds", 2: "dms", 3: "nas", 4: "qos", 5: "pds",
    6: "auth", 7: "voice", 8: "cat2", 9: "uim", 10: "pbm", 11: "wms",
    12: "loc", 13: "sar", 14: "ims", 15: "pdc", 16: "cat", 17: "rms",
    18: "omadm", 19: "audio", 20: "dsd", 21: "csd", 22: "efs",
    23: "tmd", 24: "wda", 25: "csvt", 26: "tftp", 27: "ts", 28: "tmd",
    29: "cat", 30: "rmtfs", 31: "pdc_active", 32: "loc", 33: "ims_dcm",
    34: "imsa", 35: "coex", 36: "pdc", 37: "limts", 38: "mcs",
    39: "imsvt", 40: "imsp", 41: "mcs", 42: "imsvt", 43: "mcs",
    44: "imsa", 45: "ims", 46: "dsd", 47: "ssc", 48: "sns",
    49: "qloopback", 50: "qtuner", 51: "qape", 52: "ip_multimedia",
    53: "pdc", 54: "wda", 55: "ts", 56: "fms", 57: "imsa", 58: "ims",
    59: "dms", 60: "wds", 61: "wms", 62: "pdc", 63: "rms",
    64: "csvt", 65: "cat", 66: "efs", 67: "loc", 68: "pbm",
    69: "qos", 70: "uim", 71: "pds", 72: "nas", 73: "voice",
    74: "auth", 75: "dsd", 76: "coex", 77: "ims", 78: "sar",
    79: "omadm", 80: "audio", 80: "audio", 81: "tftp", 82: "tmd",
    83: "ssc", 84: "sns", 85: "qloopback", 86: "qtuner",
}

WDS_MESSAGES = {
    0x0000: "WDS_RESET",
    0x0001: "WDS_SET_EVENT_REPORT",
    0x0002: "WDS_EVENT_REPORT",
    0x0020: "WDS_START_NETWORK",
    0x0021: "WDS_START_NETWORK_INTERFACE",
    0x0022: "WDS_STOP_NETWORK",
    0x0023: "WDS_GET_PKT_SRVC_STATUS",
    0x0024: "WDS_PKT_SRVC_STATUS_IND",
    0x0025: "WDS_GET_CURRENT_CHANNEL_RATE",
    0x0026: "WDS_GET_PROFILE_LIST",
    0x0027: "WDS_GET_DEFAULT_PROFILE_NUMBER",
    0x0028: "WDS_SET_DEFAULT_PROFILE_NUMBER",
    0x0029: "WDS_GET_PROFILE_SETTINGS",
    0x002A: "WDS_SET_PROFILE_SETTINGS",
    0x002B: "WDS_GET_DEFAULT_SETTINGS",
    0x002C: "WDS_SET_DEFAULT_SETTINGS",
    0x002D: "WDS_GET_DATA_BEARER_TECHNOLOGY",
    0x002E: "WDS_MODIFY_PROFILE_SETTINGS",
    0x002F: "WDS_DELETE_PROFILE",
    0x0030: "WDS_GET_DATA_CALL_LIST",
    0x0031: "WDS_GET_RUNTIME_SETTINGS",
    0x0032: "WDS_GET_PDN_THROTTLE_INFO",
    0x0033: "WDS_SET_IP_FAMILY",
    0x0034: "WDS_SET_AUTOCONNECT_SETTINGS",
    0x0035: "WDS_GET_DNS_SETTINGS",
    0x0036: "WDS_SET_PRIMARY_DNS_PREFERENCE",
    0x0037: "WDS_SET_SECONDARY_DNS_PREFERENCE",
    0x0038: "WDS_SET_DATA_FORMAT",
    0x0039: "WDS_GET_DATA_FORMAT",
    0x003A: "WDS_GET_AUTOCONNECT_SETTINGS",
    0x003B: "WDS_SET_DATA_PROFILE_NUMBER",
    0x003C: "WDS_GET_DATA_PROFILE_NUMBER",
    0x003D: "WDS_SET_DATA_PROFILE_NUMBER",
    0x003E: "WDS_GET_LINK_LAYER_PROTOCOL",
    0x003F: "WDS_SET_LINK_LAYER_PROTOCOL",
    0x0040: "WDS_SET_LINK_LAYER_PROTOCOL_ETSI",
    0x0041: "WDS_GET_DATA_CALL_LIST_EX",
    0x0042: "WDS_GET_IP_FAMILY",
    0x0043: "WDS_SET_IP_FAMILY_PREFERENCE",
    0x0044: "WDS_GET_IP_FAMILY_PREFERENCE",
    0x0045: "WDS_SET_MIP_MODE",
    0x0046: "WDS_GET_MIP_MODE",
    0x0047: "WDS_GET_PDN_THROTTLE_INFO_EX",
    0x00A1: "WDS_BIND_MUX_DATA_PORT",
    0x00A2: "WDS_BIND_SUBSCRIPTION",
}

QMI_ERRORS = {
    0: "None", 1: "MalformedMsg", 2: "NoMemory", 3: "Internal",
    4: "Aborted", 5: "ClientIdsExhausted", 6: "NoSuchClient",
    7: "NoSuchService", 8: "NoSuchOperation", 9: "NoSuchCommand",
    10: "NoSuchParameter", 11: "NoSuchTlv", 12: "DeviceStorageFull",
    13: "DeviceNotReady", 14: "CallFailed", 15: "NetworkNotReady",
    16: "Housekeeping", 17: "MissingArgument", 18: "InvalidArgument",
    19: "ArgumentTooLong", 20: "NoSuchIndex", 21: "InvalidIndex",
    22: "NoSuchProfile", 23: "InvalidProfile", 24: "NetworkError",
    25: "InvalidHandle", 26: "DeviceInUse", 27: "InvalidOperation",
    28: "PolicyMismatch", 29: "InvalidPowerState", 30: "InvalidPointer",
    31: "InvalidTransport", 32: "OutOfMemory", 33: "NoSuchDevice",
    34: "NotSupported", 35: "MessageTooLong", 36: "InvalidData",
    37: "InvalidSubscription", 38: "AccessDenied",
}


def svc_name(svc):
    return QMI_SERVICES.get(svc, "svc%d" % svc)


def discover(node=0, timeout=2.0):
    """Ask the QRTR control port for every published service."""
    s = socket.socket(socket.AF_QIPCRTR, socket.SOCK_DGRAM)
    # 有些内核要求先 bind 才能收应答；lmi 上 bind((0,0)) 会 EINVAL，忽略即可。
    try:
        s.bind((0, 0))
    except OSError:
        pass
    pkt = struct.pack("<IIIII", QRTR_TYPE_NEW_LOOKUP,
                      0xFFFFFFFF, 0xFFFFFFFF, 0xFFFFFFFF, 0xFFFFFFFF)
    s.sendto(pkt, (QRTR_NODE_BCAST, QRTR_PORT_CTRL))
    found = []
    end = time.time() + timeout
    while time.time() < end:
        r, _, _ = select.select([s], [], [], 0.3)
        if not r:
            continue
        data, addr = s.recvfrom(8192)
        if len(data) < 20:
            continue
        cmd, a, b, c, d = struct.unpack_from("<IIIII", data, 0)
        if cmd == QRTR_TYPE_NEW_SERVER:
            found.append((a, b, c, d))
        elif cmd == QRTR_TYPE_DEL_SERVER:
            found = [f for f in found if f != (a, b, c, d)]
    s.close()
    return found


def encode_tlvs(tlvs):
    out = b""
    for t, v in tlvs:
        out += struct.pack("<BH", t, len(v)) + v
    return out


def parse_tlvs(blob):
    out = []
    i = 0
    while i + 3 <= len(blob):
        t, ln = struct.unpack_from("<BH", blob, i)
        i += 3
        out.append((t, blob[i:i + ln]))
        i += ln
    return out


def qmi(node, port, msg_id, tlvs, timeout=6.0, verbose=True):
    """Send one request and return (result, error, tlvs) of the response."""
    s = socket.socket(socket.AF_QIPCRTR, socket.SOCK_DGRAM)
    s.connect((node, port))
    txn = random.randint(1, 0xFFFE)
    body = encode_tlvs(tlvs)
    pkt = struct.pack("<BHHH", QMI_TYPE_REQUEST, txn, msg_id, len(body)) + body
    if verbose:
        print("  TX txn=%d msg=0x%04x len=%d  %s"
              % (txn, msg_id, len(body), pkt.hex()), flush=True)
    s.send(pkt)

    result = err = None
    rsp_tlvs = []
    end = time.time() + timeout
    while time.time() < end:
        r, _, _ = select.select([s], [], [], 0.3)
        if not r:
            continue
        data = s.recv(65536)
        if len(data) < 7:
            continue
        mtype, rtxn, rmsg, rlen = struct.unpack_from("<BHHH", data, 0)
        if verbose:
            print("  RX type=%d txn=%d msg=0x%04x len=%d  %s"
                  % (mtype, rtxn, rmsg, rlen, data[7:7 + rlen].hex()), flush=True)
        if mtype == QMI_TYPE_INDICATION:
            continue
        if mtype != QMI_TYPE_RESPONSE or rtxn != txn:
            continue
        rsp_tlvs = parse_tlvs(data[7:7 + rlen])
        for t, v in rsp_tlvs:
            if t == QMI_TLV_RESULT and len(v) >= 4:
                result, err = struct.unpack_from("<HH", v, 0)
        break
    s.close()
    return result, err, rsp_tlvs


def describe(msg_id, service):
    if service == 1:
        return WDS_MESSAGES.get(msg_id, "WDS_0x%04x" % msg_id)
    return "0x%04x" % msg_id


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("cmd", choices=["discover", "call"])
    ap.add_argument("service", nargs="?", type=int)
    ap.add_argument("msg_id", nargs="?", type=lambda x: int(x, 0))
    ap.add_argument("--tlv", action="append", default=[],
                    help="TYPE:HEX, e.g. 0x01:6e6574")
    ap.add_argument("--node", type=int, default=3)
    ap.add_argument("--timeout", type=float, default=6.0)
    ap.add_argument("--raw", action="store_true", help="print hex dumps too")
    args = ap.parse_args()

    if args.cmd == "discover":
        print("services on node %d:" % args.node)
        for svc, inst, node, port in sorted(discover()):
            print("  service=%-3d %-12s instance=%-3d node=%-3d port=%-3d"
                  % (svc, svc_name(svc), inst, node, port))
        return

    tlvs = []
    for spec in args.tlv:
        t, _, h = spec.partition(":")
        tlvs.append((int(t, 0), bytes.fromhex(h)))

    print("=== %s.%s on node %d, %d TLV(s)"
          % (svc_name(args.service), describe(args.msg_id, args.service),
             args.node, len(tlvs)), flush=True)
    result, err, rsp = qmi(args.node, args.service, args.msg_id, tlvs,
                           timeout=args.timeout, verbose=True)
    if result is None:
        print("  -> no response")
        return 1
    print("  => result=0x%04x (%s) error=0x%04x (%s)"
          % (result, "SUCCESS" if result == 0 else "FAILURE",
             err, QMI_ERRORS.get(err, "?")))
    for t, v in rsp:
        if t == QMI_TLV_RESULT:
            continue
        print("     TLV 0x%02x len=%d %s" % (t, len(v), v.hex()))
    return 0


if __name__ == "__main__":
    sys.exit(main())
