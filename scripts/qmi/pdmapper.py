#!/usr/bin/env python3
"""Minimal pd-mapper: answer servreg_loc GET_DOMAIN_LIST over QRTR.

Android runs a daemon ("pd-mapper") that publishes QRTR service 64 and answers
"which protection domain provides service X?" using the firmware's modemr.jsn.
Without it, the modem's PDR/servreg client gets no answer and the subsystems
that locate each other through servreg never come up.

Wire format (mirrors drivers/soc/qcom/qmi_encdec.c):
  QMI header over QRTR: type u8, txn u16, msg_id u16, len u16, then TLVs
  GET_DOMAIN_LIST req  TLV 1  : domain/service name, no length prefix (level 1)
  resp TLV 2  : result{result u16, error u16}
       TLV 16 : total_domains u16
       TLV 17 : db_revision u16
       TLV 18 : count u8, then per entry:
                  u8 strlen, name bytes, u32 instance_id,
                  u8 service_data_valid, u32 service_data

usage: pdmapper.py [modemr.jsn] [--quiet]
"""
import json
import socket
import struct
import sys
import time

AF_QIPCRTR = 42
QRTR_PORT_CTRL = 0xFFFFFFFE
QRTR_TYPE_NEW_SERVER = 4
QRTR_TYPE_DATA = 1

SERVREG_QMI_SERVICE = 64
SERVREG_QMI_VERSION = 257
SERVREG_QMI_INSTANCE = 0
SERVREG_LOC_GET_DOMAIN_LIST = 33
SERVREG_LOC_PFR = 36
QMI_REQUEST, QMI_RESPONSE = 0, 2

MY_PORT = 0x1E40  # 7744, arbitrary fixed port (bind rejects port 0)


def tlv(t, v):
    return bytes([t]) + struct.pack("<H", len(v)) + v


def load_map(path):
    with open(path) as f:
        doc = json.load(f)
    d = doc["sr_domain"]
    domain = "%s/%s/%s" % (d["soc"], d["domain"], d["subdomain"])
    instance = int(d["qmi_instance_id"])
    m = {}
    for s in doc.get("sr_service", []):
        key = "%s/%s" % (s["provider"], s["service"])
        m[key] = (domain, instance,
                  int(s.get("service_data_valid", 0)),
                  int(s.get("service_data", 0)))
    return m


def parse_tlvs(buf):
    out = {}
    i = 0
    while i + 3 <= len(buf):
        t = buf[i]
        ln = struct.unpack_from("<H", buf, i + 1)[0]
        i += 3
        out[t] = buf[i:i + ln]
        i += ln
    return out


def build_resp(txn, matches):
    body = tlv(2, struct.pack("<HH", 0, 0))
    body += tlv(16, struct.pack("<H", len(matches)))
    body += tlv(17, struct.pack("<H", 1))
    entries = bytes([len(matches)]) if matches else b""
    for name, inst, sdv, sd in matches:
        nb = name.encode()
        entries += bytes([len(nb)]) + nb
        entries += struct.pack("<I", inst)
        entries += bytes([sdv & 0xFF])
        entries += struct.pack("<I", sd)
    if matches:
        body += tlv(18, entries)
    return struct.pack("<BHHH", QMI_RESPONSE, txn, SERVREG_LOC_GET_DOMAIN_LIST,
                       len(body)) + body


def main():
    path = "/usr/lib/firmware/qcom/sdx55m/modemr.jsn"
    quiet = False
    for a in sys.argv[1:]:
        if a == "--quiet":
            quiet = True
        else:
            path = a

    pmap = load_map(path)
    print("pd-mapper: %d services from %s" % (len(pmap), path), flush=True)
    for k, v in pmap.items():
        print("  %-18s -> %s instance %d" % (k, v[0], v[1]), flush=True)

    s = socket.socket(AF_QIPCRTR, socket.SOCK_DGRAM)
    s.bind((1, MY_PORT))
    s.sendto(struct.pack("<5I", QRTR_TYPE_NEW_SERVER, SERVREG_QMI_SERVICE,
                         SERVREG_QMI_INSTANCE, 1, MY_PORT), (1, QRTR_PORT_CTRL))
    print("pd-mapper: published service %d on port %d" % (SERVREG_QMI_SERVICE, MY_PORT),
          flush=True)

    while True:
        data, addr = s.recvfrom(8192)
        if len(data) < 7:
            continue
        typ, txn, msg_id, mlen = struct.unpack_from("<BHHH", data, 0)
        tlvs = parse_tlvs(data[7:7 + mlen])
        name = ""
        if 1 in tlvs:
            name = tlvs[1].decode("latin-1", "replace")
        if not quiet:
            print("[%s] from %s:%d type=%d msg=0x%02x txn=%d name=%r"
                  % (time.strftime("%H:%M:%S"), addr[0], addr[1], typ, msg_id,
                     txn, name), flush=True)

        if msg_id == SERVREG_LOC_GET_DOMAIN_LIST and typ == QMI_REQUEST:
            hit = pmap.get(name)
            matches = [(hit[0], hit[1], hit[2], hit[3])] if hit else []
            s.sendto(build_resp(txn, matches), addr)
            print("    -> %s" % ("domain " + hit[0] if hit else "NOT FOUND"),
                  flush=True)
        elif msg_id == SERVREG_LOC_PFR:
            body = tlv(2, struct.pack("<HH", 0, 0))
            s.sendto(struct.pack("<BHHH", QMI_RESPONSE, txn, msg_id, len(body)) + body,
                     addr)
            print("    -> pfr ack", flush=True)


main()
