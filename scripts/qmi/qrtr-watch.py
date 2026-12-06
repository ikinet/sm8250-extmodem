#!/usr/bin/env python3
"""Log every QRTR name-service event with a timestamp.

Why: in a MISSION MODE round the modem shows up as node 3 (44 services) while
node 2 holds a handful of other services and sends BYE about 9 s before
`MDM2AP_ERRFATAL=1`. Which node is which, and which one leaves first, decides
whether "the modem crashed" or "something next to the modem went away first".

The kernel name service pushes NEW_SERVER / DEL_SERVER to every socket that has
issued a NEW_LOOKUP for the affected service, so subscribing to the whole range
once turns this into a passive event log.

usage: qrtr-watch.py [--secs N] [--out FILE] [--range 0x400]
"""
import argparse
import socket
import struct
import sys
import time

AF_QIPCRTR = 42
QRTR_PORT_CTRL = 0xFFFFFFFE
LOCAL_NODE = 1

# The enum starts at DATA=1, not HELLO=1 (uapi/linux/qrtr.h). Getting this
# wrong by one makes every BYE look like a NEW_SERVER.
T_DATA, T_HELLO, T_BYE, T_NEW_SERVER, T_DEL_SERVER = 1, 2, 3, 4, 5
T_DEL_CLIENT, T_RESUME_TX, T_EXIT, T_PING, T_NEW_LOOKUP, T_DEL_LOOKUP = 6, 7, 8, 9, 10, 11
TNAME = {1: "DATA", 2: "HELLO", 3: "BYE", 4: "NEW_SERVER", 5: "DEL_SERVER",
         6: "DEL_CLIENT", 7: "RESUME_TX", 8: "EXIT", 9: "PING",
         10: "NEW_LOOKUP", 11: "DEL_LOOKUP"}

_out = None


def log(msg):
    line = "[%s] %s" % (time.strftime("%H:%M:%S"), msg)
    print(line, flush=True)
    if _out:
        _out.write(line + "\n")
        _out.flush()


def main():
    global _out
    ap = argparse.ArgumentParser()
    ap.add_argument("--secs", type=int, default=180)
    ap.add_argument("--out", default=None)
    ap.add_argument("--range", type=lambda s: int(s, 0), default=0x400)
    args = ap.parse_args()
    if args.out:
        _out = open(args.out, "a")

    s = socket.socket(AF_QIPCRTR, socket.SOCK_DGRAM)
    try:
        s.bind((LOCAL_NODE, 0x0B03))
    except OSError as exc:
        log("bind 0x0B03 failed (%s), letting the kernel pick" % exc)

    # One lookup per service id subscribes us to that service's events. 1024
    # lookups back to back overflow the socket's send buffer (ENOBUFS/EAGAIN),
    # so pace them and retry the ones that bounce.
    for sid in range(args.range):
        pkt = struct.pack("<5I", T_NEW_LOOKUP, sid, 0, LOCAL_NODE, 0x0B03)
        for _ in range(20):
            try:
                s.sendto(pkt, (LOCAL_NODE, QRTR_PORT_CTRL))
                break
            except OSError:
                time.sleep(0.01)
        if sid % 64 == 63:
            time.sleep(0.02)
    log("subscribed to service 0x00..0x%x, watching %ds"
        % (args.range - 1, args.secs))
    print("READY", flush=True)

    seen = {}
    t0 = time.time()
    while time.time() - t0 < args.secs:
        s.settimeout(1.0)
        try:
            data, addr = s.recvfrom(4096)
        except socket.timeout:
            continue
        if len(data) < 20:
            continue
        typ = struct.unpack_from("<I", data, 0)[0]
        svc, inst, node, port = struct.unpack_from("<4I", data, 4)
        name = TNAME.get(typ, "type%d" % typ)
        t = time.time() - t0

        if typ == T_NEW_SERVER:
            key = (svc, inst, node, port)
            if key in seen:
                continue
            seen[key] = t
            log("t=%6.1fs NEW_SERVER svc=0x%04x inst=%-5d node=%d port=0x%x"
                % (t, svc, inst, node, port))
        elif typ == T_DEL_SERVER:
            log("t=%6.1fs DEL_SERVER svc=0x%04x inst=%-5d node=%d port=0x%x"
                % (t, svc, inst, node, port))
        else:
            log("t=%6.1fs %s from %d:%d svc=0x%04x inst=%d"
                % (t, name, addr[0], addr[1], svc, inst))

    # Who is still there at the end.
    by_node = {}
    for (svc, inst, node, port) in seen:
        by_node.setdefault(node, []).append(svc)
    for node in sorted(by_node):
        log("node %d: %d service(s): %s"
            % (node, len(by_node[node]),
               " ".join("0x%02x" % v for v in sorted(by_node[node]))))
    return 0


if __name__ == "__main__":
    sys.exit(main())
