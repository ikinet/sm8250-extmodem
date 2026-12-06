#!/usr/bin/env python3
"""Enumerate which QRTR services the modem actually announces.

qmi-probe.py --list only prints its own message table. This asks the QRTR bus:
send QRTR_TYPE_NEW_LOOKUP for every service id and collect the NEW_LOOKUP
answers. Anything that answers is a service the modem has announced and is
willing to talk to.

Why it matters here: DMS reports an EMPTY radio interface list, which is what a
modem with no RF configuration looks like. On this platform the modem has no
flash of its own - its EFS lives on the AP and is served over the mhi0_EFS
channel / RMTFS. If nothing on the AP serves it, the modem boots with default
NV, reports no radio interfaces and refuses to go online. So the presence (or
absence) of EFS/RMTFS/RFS services is the next thing to look at.
"""
import socket
import struct
import sys
import time

AF_QIPCRTR = 42
QRTR_PORT_CTRL = 0xFFFFFFFE
QRTR_TYPE_NEW_SERVER = 4
QRTR_TYPE_NEW_LOOKUP = 10
QRTR_TYPE_DEL_SERVER = 5

SERVICES = {
    0x00: "CTL", 0x01: "WDS", 0x02: "DMS", 0x03: "NAS", 0x04: "QOS",
    0x05: "WMS", 0x06: "PDS", 0x07: "AUTH", 0x08: "SAR", 0x09: "IMS",
    0x0a: "PDC", 0x0b: "UIM", 0x0c: "PBM", 0x0d: "WDA", 0x0e: "RMTFS",
    0x0f: "LOC", 0x10: "COEX", 0x11: "PDR", 0x12: "DFS", 0x13: "SSCTL",
    0x14: "CAT2", 0x15: "REMOTE_EFS", 0x16: "RFS", 0x17: "RFS_PEER",
    0x18: "DFS?", 0x19: "IPA", 0x1a: "TS", 0x1b: "TMD?", 0x1c: "WMS?",
    0x1d: "MFS", 0x1e: "ADC", 0x1f: "MCM", 0x20: "SLQ", 0x21: "CSVT",
    0x22: "QSL", 0x23: "QBT", 0x24: "QBT?", 0x25: "TMD", 0x26: "TMD?",
    0x27: "RFRPE", 0x28: "DSD", 0x29: "DPM", 0x2a: "SSCTL?", 0x2b: "AT",
    0x2c: "MSM", 0x2d: "TMD2", 0x2e: "GHDM", 0x2f: "IMSP", 0x30: "DPM2",
    0x31: "MCS", 0x32: "IMSA", 0x33: "LIMIT", 0x34: "QNS", 0x35: "SAP",
    0x36: "WDS?", 0x37: "PRI", 0x38: "EFS?", 0x39: "RFS?", 0x3a: "CSD",
}


def main():
    sock = socket.socket(AF_QIPCRTR, socket.SOCK_DGRAM)
    sock.settimeout(0.4)

    ids = sorted(SERVICES)
    for sid in ids:
        pkt = struct.pack("<5I", QRTR_TYPE_NEW_LOOKUP, sid, 0, 0, 0)
        try:
            sock.sendto(pkt, (1, QRTR_PORT_CTRL))
        except OSError as e:
            print(f"  sendto service 0x{sid:02x} failed: {e}")

    found = {}
    deadline = time.time() + 4.0
    while time.time() < deadline:
        try:
            data, addr = sock.recvfrom(4096)
        except socket.timeout:
            continue
        except OSError as e:
            print(f"  recv error: {e}")
            break
        if len(data) < 20:
            continue
        typ = struct.unpack_from("<I", data)[0]
        if typ != QRTR_TYPE_NEW_SERVER:
            continue
        svc, inst, node, port = struct.unpack_from("<4I", data, 4)
        found.setdefault(svc, set()).add((node, port))

    if not found:
        print("no service answered")
        return 1

    print(f"{'svc':<6}{'name':<16}{'node':<8}{'port':<8}count")
    for sid in sorted(found):
        name = SERVICES.get(sid, "?")
        eps = sorted(found[sid])
        node, port = eps[0]
        print(f"0x{sid:02x}  {name:<16}0x{node:<6x}0x{port:<6x}{len(eps)}")
    print(f"\ntotal: {len(found)} service(s)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
