#!/usr/bin/env python3
"""Register a QMI client for every service the modem announces and hold them.

Why: on Android the modem resets within a second of `pm-service` dying (see
MODEM_BRINGUP M221), and `sysmon-qmi` keeps a QMI handle on the modem's SSCTL
service for its whole life. On mainline nothing ever connects to the modem's
QMI services at all, and AMSS asserts ~28 s after it reaches MISSION MODE no
matter what the host does. This tests the cheap version of that hypothesis:
does holding QMI client registrations keep AMSS alive?

A registration is just QMI_CTL Get Client ID (msg 0x0022) sent to the modem's
CTL service with TLV 0x01 = the service id. The client id lives in the modem as
long as our QRTR port stays open, so the socket is never closed.

Runs on the device. Usage:
    qmi-keeper.py [seconds] [--no-ee]

Prints one line per registration and the EE transitions while it holds.
"""
import os
import socket
import struct
import sys
import time

AF_QIPCRTR = 42
QRTR_PORT_CTRL = 0xFFFFFFFE
T_NEW_SERVER = 4
T_NEW_LOOKUP = 10
QMI_CTL = 0x00
MSG_GET_CLIENT_ID = 0x0022

EE_GLOB = "/sys/bus/pci/devices"


def ee_state():
    for dev in os.listdir(EE_GLOB):
        p = os.path.join(EE_GLOB, dev, "sdx55m_esoc_diag_state")
        if not os.path.exists(p):
            continue
        try:
            txt = open(p).read()
        except OSError:
            continue
        out = []
        for key in ("MDM2AP_STATUS=", "MDM2AP_ERRFATAL="):
            i = txt.find(key)
            out.append(txt[i:i + len(key) + 1] if i >= 0 else key + "?")
        i = txt.find("cached_ee=")
        j = txt.find("cached_state=", i)
        out.append(txt[i:j].strip() if i >= 0 else "cached_ee=?")
        return " ".join(out)
    return "?"


def collect_servers(sock, sids, wait=1.5):
    """Ask the name service for every sid, then gather NEW_SERVER answers."""
    for sid in sids:
        sock.sendto(struct.pack("<5I", T_NEW_LOOKUP, sid, 0, 1, 0x0B00),
                    (1, QRTR_PORT_CTRL))
    out = []
    end = time.time() + wait
    while time.time() < end:
        sock.settimeout(max(0.05, end - time.time()))
        try:
            data, _ = sock.recvfrom(4096)
        except socket.timeout:
            break
        if len(data) < 20:
            continue
        if struct.unpack_from("<I", data, 0)[0] != T_NEW_SERVER:
            continue
        svc, inst, node, port = struct.unpack_from("<4I", data, 4)
        if node == 0 or (svc == 0 and port == 0):
            continue
        out.append((svc, inst, node, port))
    return out


def get_client_id(sock, node, ctl_port, sid, txn):
    tlv = bytes([0x01, 0x01, sid & 0xFF])
    pkt = struct.pack("<BHHH", 0x00, txn & 0xFF, MSG_GET_CLIENT_ID, len(tlv)) + tlv
    sock.sendto(pkt, (node, ctl_port))


def main():
    secs = 150
    show_ee = True
    for a in sys.argv[1:]:
        if a == "--no-ee":
            show_ee = False
        else:
            secs = int(a)

    sock = socket.socket(AF_QIPCRTR, socket.SOCK_DGRAM)
    # QRTR ports start at 0x1000; the kernel auto-assigns one on first send if
    # we never bind, but binding makes the port stable across runs.
    try:
        sock.bind((1, 0x0B01))
    except OSError as exc:
        print("bind 0x0B01 failed (%s), letting the kernel pick" % exc, flush=True)

    servers = collect_servers(sock, range(0x00, 0x60))
    # Service 0x00 is the local name service, not something the modem publishes.
    # Over QRTR a QMI client is registered by sending Get Client ID straight to
    # the service's own node:port -- there is no separate QMUX/CTL hop.
    servers = [s for s in servers if s[2] != 1 and not (s[0] == 0 and s[2] == 0)]
    if not servers:
        print("modem announced no services", flush=True)
        return 1
    node = servers[0][2]
    print("modem node=%d, %d service(s) announced" % (node, len(servers)), flush=True)

    sids = sorted({s[0] for s in servers})
    print("registering %d client(s): %s"
          % (len(sids), " ".join("0x%02x" % s for s in sids)), flush=True)

    for i, (svc, inst, nd, port) in enumerate(servers):
        get_client_id(sock, nd, port, svc, i + 1)

    ok = 0
    end = time.time() + 2.0
    while time.time() < end:
        sock.settimeout(max(0.05, end - time.time()))
        try:
            data, _ = sock.recvfrom(4096)
        except socket.timeout:
            break
        if len(data) < 7:
            continue
        msg_id = struct.unpack_from("<H", data, 3)[0]
        if msg_id != MSG_GET_CLIENT_ID:
            continue
        ok += 1
        print("  client id reply: %s" % data[7:].hex(), flush=True)
    print("registered replies=%d" % ok, flush=True)

    prev = None
    t0 = time.time()
    while time.time() - t0 < secs:
        if show_ee:
            s = ee_state()
            if s != prev:
                print("ee t=%ds %s" % (int(time.time() - t0), s), flush=True)
                prev = s
        time.sleep(0.5)
    print("KEEPER done %ds, registrations held for the whole window"
          % int(time.time() - t0), flush=True)
    return 0


if __name__ == "__main__":
    sys.exit(main())
