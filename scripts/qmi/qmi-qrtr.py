#!/usr/bin/env python3
"""Talk QMI to a QRTR service.  Device side (runs on the phone).

Why this exists: on this platform every QMI path we have used so far is the
*QMUX* one -- mhi0_QMI0/QMI1 carry a 1-byte-iftype + 2-byte-length header in
front of the QMI message.  Android never does that: its whole QMI stack
(qrild, pm-service, sysmon-qmi) goes through the IPC router, which rides on
mhi0_IPCR and hands the QMI message over *bare* -- no QMUX header at all.

That matters because the one thing we still cannot see on our side is the SFR
(subSystem Failure Reason) the modem records when it dies.  On Android that
string comes from a QMI request to the modem's SSCTL service, over QRTR:

    sysmon-qmi: ssctl_new_server: Connection established between QMI handle
                and esoc0's SSCTL service
    mdm restart reason is ssr:MP:EX:kernel:0x0:ps:0xc1:PC=0xc161f690:LR=0xc1ab5be

Our qcom_mhi_qrtr is bound to mhi0_IPCR and the modem's nodes do show up
(`qrtr-ns: pkt new-server from 2:-2`), so the transport has been working all
along -- nobody ever sent a QMI message over it.

Addressing, which is the part that bit us (M261):

  * AF_QIPCRTR is 42, a socket address is (node, port).
  * The *name service* lives at (local_node, QRTR_PORT_CTRL=0xfffffffe).
  * A QRTR port is NOT a QMI service id.  Sending to (node, service_id)
    returns ECONNRESET.  You have to ask the name service first:
        send  NEW_LOOKUP{service, instance}  to (1, PORT_CTRL)
        recv  NEW_SERVER{service, instance, node, port}   (one per match)
        recv  NEW_SERVER{0,0,0,0}                         (end of list)
  * bind() must use the socket's own node (1 here) and a non-zero port;
    qrtr_bind() rejects anything else with EINVAL.  Skipping bind() also works
    -- sendto() auto-binds -- but then the port changes under you.

Service ids are not guesses: they were read out of the service objects in
Android's own /vendor/lib64/libqmiservices.so (see --ids below).  SSCTL is
0x2b, not 0x13 (that is DFS) and not 0x2a.

usage:
  qmi-qrtr.py lookup [service] [instance]     enumerate what the bus knows
  qmi-qrtr.py ids                             print the service id table
  qmi-qrtr.py call --svc 0x2b --msg 0x21 [--tlv 1:s:modem] [--tlv 2:u8:0]
  qmi-qrtr.py sfr [--subsys modem]            SSCTL Get Failure Reason
  qmi-qrtr.py probe --svc 0x2b 0x20 0x21 0x22 send bare msg ids, print replies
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

T_HELLO, T_BYE = 2, 3
T_NEW_SERVER, T_DEL_SERVER, T_DEL_CLIENT = 4, 5, 6
T_NEW_LOOKUP, T_DEL_LOOKUP = 10, 11

# QMI message "flags" byte on QRTR.  This is the first byte of the frame, where
# QMUX would have put iftype+length instead.
#
# The rest of the header is NOT the same shape as the QMUX one: the transaction
# id is 2 bytes here, so the header is 7 bytes, not 6.
#
#     type(1)  txn(2)  msgid(2)  length(2)  tlvs
#
# Sending the 1-byte-transaction form gets you a well-formed error response to
# every message you send, because the far side parses your txn as txn|msgid<<8
# and your msgid as length<<8 -- so it looks like you asked for a message that
# does not exist.  That cost an hour (M262).
Q_REQ, Q_RESP, Q_IND = 0x00, 0x02, 0x04

# From libqmiservices.so service objects (idl_version 6, major, service_id,
# max_msg_len, ..., n_messages).  Only the ones we have a use for.
SERVICES = {
    0x00: ("CTL", "control: Sync, Get Version Info, Allocate CID"),
    0x01: ("WDS", ""),
    0x02: ("DMS", "device: model, revision, IDs"),
    0x03: ("NAS", "serving system, signal"),
    0x05: ("WMS", "SMS"),
    0x0B: ("UIM", "SIM"),
    0x2B: ("SSCTL", "subsystem control: Get Failure Reason (the SFR)"),
}

_out = None


def log(msg):
    line = "[%7.2f] %s" % (time.monotonic() - _T0, msg)
    print(line, flush=True)
    if _out:
        _out.write(line + "\n")
        _out.flush()


def hexdump(b, limit=160):
    s = b[:limit].hex()
    out = " ".join(s[i:i + 2] for i in range(0, len(s), 2))
    if len(b) > limit:
        out += " ...(%d bytes)" % len(b)
    return out


class Qrtr:
    """One QRTR socket, plus the name-service lookup that makes it usable."""

    def __init__(self, port=0x1200):
        self.s = socket.socket(AF_QIPCRTR, socket.SOCK_DGRAM)
        # Port 0 is rejected by qrtr_bind(); pick something stable so the
        # modem's replies land on a port we can name in the log.  0x1100 is
        # tftp-qrtr.service's, hence 0x1200 here.
        try:
            self.s.bind((LOCAL_NODE, port))
        except OSError as e:
            log("bind((%d,0x%x)) failed: %s -- falling back to auto-bind"
                % (LOCAL_NODE, port, e))
        self.s.settimeout(0.3)
        log("socket up, local addr %s" % (self.s.getsockname(),))

    def ctrl(self, cmd, a=0, b=0):
        # qrtr_ctrl_pkt is cmd + 4 x u32, always 20 bytes on the wire.
        self.s.sendto(struct.pack("<5I", cmd, a, b, 0, 0),
                      (LOCAL_NODE, QRTR_PORT_CTRL))

    def lookup(self, service=0, instance=0, wait=1.0, keep=False):
        """-> [(service, instance, node, port)]; the empty terminator is dropped."""
        self.ctrl(T_NEW_LOOKUP, service, instance)
        out = []
        end = time.monotonic() + wait
        while time.monotonic() < end:
            try:
                data, _ = self.s.recvfrom(4096)
            except socket.timeout:
                continue
            except OSError as e:
                log("recv: %s" % e)
                break
            if len(data) < 20:
                continue
            cmd, svc, inst, node, port = struct.unpack_from("<5I", data)
            if cmd != T_NEW_SERVER:
                continue
            if svc == 0 and inst == 0 and node == 0 and port == 0:
                break                       # end of listing
            out.append((svc, inst, node, port))
        if not keep:
            self.ctrl(T_DEL_LOOKUP, service, instance)
        return out

    def resolve(self, service, instance=0, tries=10, gap=0.5, at=None):
        """Wait for a service to be announced; -> (node, port) or None.

        `at` is "node:port" and skips the lookup entirely -- useful when the
        same service id is published by several processors and only one of them
        is the one being asked.
        """
        if at:
            node, port = at.split(":")
            log("using fixed endpoint %s:%s" % (node, port))
            return int(node, 0), int(port, 0)
        for i in range(tries):
            got = self.lookup(service, instance, wait=0.6)
            if got:
                # Prefer a remote node: the modem is 2/3, we are 1.
                got.sort(key=lambda t: (t[2] == LOCAL_NODE, t[2], t[3]))
                svc, inst, node, port = got[0]
                log("resolved 0x%02x:%d -> node %d port 0x%x (%d match%s)"
                    % (svc, inst, node, port, len(got),
                       "" if len(got) == 1 else "es"))
                return node, port
            if i + 1 < tries:
                time.sleep(gap)
        return None

    def send_qmi(self, addr, msgid, tlvs=b"", txn=1, qtype=Q_REQ):
        pkt = struct.pack("<BHHH", qtype, txn & 0xFFFF, msgid, len(tlvs)) + tlvs
        try:
            self.s.sendto(pkt, addr)
        except OSError as e:
            log("sendto %s: %s" % (addr, e))
            return None
        log("-> %s msg 0x%04x txn %d len %d" % (addr, msgid, txn, len(pkt)))
        log("   %s" % hexdump(pkt))
        return pkt

    def recv_qmi(self, wait=2.0):
        """-> [(addr, qtype, txn, msgid, tlvs)] for everything that arrives."""
        out = []
        end = time.monotonic() + wait
        while time.monotonic() < end:
            try:
                data, addr = self.s.recvfrom(65536)
            except socket.timeout:
                continue
            except OSError as e:
                log("recv: %s" % e)
                break
            if len(data) < 6:
                log("<- %s short %s" % (addr, hexdump(data)))
                continue
            qtype, txn, msgid, ln = struct.unpack_from("<BHHH", data)
            body = data[7:7 + ln]
            out.append((addr, qtype, txn, msgid, body))
            log("<- %s type 0x%02x txn %d msg 0x%04x len %d"
                % (addr, qtype, txn, msgid, ln))
            log("   %s" % hexdump(data))
        return out


def parse_tlvs(body):
    """-> [(type, value)]; QMI TLVs are type(1) len(2) value."""
    out = []
    off = 0
    while off + 3 <= len(body):
        t, ln = struct.unpack_from("<BH", body, off)
        off += 3
        out.append((t, body[off:off + ln]))
        off += ln
    return out


def build_tlv(spec):
    """`1:s:modem` -> string TLV;  `2:u8:0` -> 1-byte;  `3:h:0011ff` -> raw."""
    tid, kind, val = spec.split(":", 2)
    tid = int(tid, 0)
    if kind == "s":
        raw = val.encode() + b"\x00"      # QMI strings are NUL-terminated
    elif kind == "sn":
        raw = val.encode()
    elif kind in ("u8", "u16", "u32"):
        raw = int(val, 0).to_bytes(int(kind[1:]) // 8, "little")
    elif kind == "h":
        raw = bytes.fromhex(val)
    else:
        raise SystemExit("bad tlv kind %r (s|sn|u8|u16|u32|h)" % kind)
    return struct.pack("<BH", tid, len(raw)) + raw


def show_reply(addr, qtype, txn, msgid, body):
    name = {Q_REQ: "REQ", Q_RESP: "RESP", Q_IND: "IND"}.get(qtype, "0x%02x" % qtype)
    log("   %s msg 0x%04x txn %d, %d TLV(s)" % (name, msgid, txn, len(parse_tlvs(body))))
    for t, v in parse_tlvs(body):
        printable = all(32 <= c < 127 or c == 0 for c in v)
        if printable and len(v) > 1:
            log("     tlv 0x%02x (%2d) str %r" % (t, len(v), v.rstrip(b"\x00").decode("latin-1")))
        else:
            log("     tlv 0x%02x (%2d) %s" % (t, len(v), hexdump(v, 64)))
    # QMI puts the error code in TLV 0x02 of a response: u16 result + u16 error.
    for t, v in parse_tlvs(body):
        if t == 0x02 and len(v) >= 4:
            res, err = struct.unpack_from("<HH", v)
            log("     result %d error %d" % (res, err))


def cmd_watch(args):
    """Sample the whole server table and log only what changed.

    This is the QRTR-layer version of the MHI snapshot comparison (M261): the
    modem announces its QMI services over IPCR the moment mission mode starts,
    so the set of servers *is* the modem's own statement about what it is
    running, and the moment they vanish is the moment it died -- visible from
    userspace without any debugfs.
    """
    q = Qrtr(port=args.port)
    prev = {}
    t0 = time.monotonic()
    n = 0
    while True:
        cur = {}
        for svc, inst, node, port in q.lookup(0, 0, wait=0.7):
            cur[(svc, inst, node, port)] = True
        now = time.monotonic() - t0
        for k in sorted(cur):
            if k not in prev:
                svc, inst, node, port = k
                log("t=%5.1f + 0x%02x %-8s inst %-6d %d:0x%-5x"
                    % (now, svc, SERVICES.get(svc, ("?",))[0], inst, node, port))
        for k in sorted(prev):
            if k not in cur:
                svc, inst, node, port = k
                log("t=%5.1f - 0x%02x %-8s inst %-6d %d:0x%-5x"
                    % (now, svc, SERVICES.get(svc, ("?",))[0], inst, node, port))
        if args.table and (n % args.table == 0):
            log("t=%5.1f %d server(s): %s" % (now, len(cur), " ".join(
                "0x%02x@%d" % (k[0], k[2]) for k in sorted(cur))))
        prev = cur
        n += 1
        if args.secs and now + args.ival > args.secs:
            log("done after %.1fs, %d server(s) left" % (now, len(cur)))
            return 0
        time.sleep(args.ival)


def cmd_ids(_args):
    print("%-6s %-8s %s" % ("svc", "name", "note"))
    for sid in sorted(SERVICES):
        name, note = SERVICES[sid]
        print("0x%02x   %-8s %s" % (sid, name, note))
    return 0


def cmd_lookup(args):
    q = Qrtr(port=args.port)
    got = q.lookup(args.service, args.instance, wait=args.wait)
    if not got:
        log("no service answered (modem dead, or name service empty)")
        return 1
    log("%-6s %-10s %-6s %-8s %s" % ("svc", "name", "inst", "node:port", ""))
    for svc, inst, node, port in sorted(got):
        name = SERVICES.get(svc, ("?", ""))[0]
        log("0x%02x   %-10s %-6d %d:0x%-6x"
            % (svc, name, inst, node, port))
    log("total %d server(s)" % len(got))
    return 0


def cmd_call(args):
    q = Qrtr(port=args.port)
    addr = q.resolve(args.svc, args.instance, tries=args.tries, at=args.at)
    if addr is None:
        log("service 0x%02x never showed up" % args.svc)
        return 1
    tlvs = b"".join(build_tlv(t) for t in args.tlv)
    q.send_qmi(addr, args.msg, tlvs, txn=args.txn)
    for r in q.recv_qmi(wait=args.wait):
        show_reply(*r)
    return 0


def cmd_probe(args):
    """Bare message ids, no TLVs: does the service know this message at all?

    A QMI service built on libqmi's CSI answers an unknown/undecodable request
    with a response carrying an error TLV, so the *presence* of an answer for
    msg N is the signal.  Silence means "no such message" (or "service dead").
    """
    q = Qrtr(port=args.port)
    addr = q.resolve(args.svc, args.instance, tries=args.tries, at=args.at)
    if addr is None:
        log("service 0x%02x never showed up" % args.svc)
        return 1
    for i, m in enumerate(args.msgs):
        log("--- probe msg 0x%04x" % m)
        q.send_qmi(addr, m, b"", txn=(0x40 + i) & 0xFF)
        replies = q.recv_qmi(wait=args.wait)
        for r in replies:
            show_reply(*r)
        if not replies:
            log("   no answer")
    return 0


def cmd_sfr(args):
    """SSCTL Get Failure Reason.

    Message ids and the request shape come from Android's own binaries:
    libqmiservices.so advertises SSCTL as service 0x2b with max_msg_len 101 and
    messages 0x20..0x23; the SFR pair is 0x21/0x22 (the 0x2x block is the whole
    service, so there is nothing else it could be).  The request carries the
    subsystem name as TLV 0x01; TLV 0x02 (msg_type, 0 = SFR string) is optional
    in v02 and we try both.
    """
    q = Qrtr(port=args.port)
    addr = q.resolve(args.svc, args.instance, tries=args.tries, at=args.at)
    if addr is None:
        log("SSCTL (0x%02x) never showed up -- modem not in mission mode?"
            % args.svc)
        return 1

    variants = [
        ("tlv1=name only", b"".join([build_tlv("1:s:" + args.subsys)])),
        ("tlv1=name + tlv2 msg_type=0",
         b"".join([build_tlv("1:s:" + args.subsys), build_tlv("2:u8:0")])),
        ("tlv1=name + tlv2 msg_type=1",
         b"".join([build_tlv("1:s:" + args.subsys), build_tlv("2:u8:1")])),
    ]
    for i, (label, tlvs) in enumerate(variants):
        log("--- GET_FAILURE_REASON (0x%04x) %s" % (args.msg, label))
        q.send_qmi(addr, args.msg, tlvs, txn=(0x50 + i) & 0xFF)
        for r in q.recv_qmi(wait=args.wait):
            show_reply(*r)
            body = r[4]
            for t, v in parse_tlvs(body):
                if len(v) > 4 and all(32 <= c < 127 for c in v[:8]):
                    log("   *** SFR: %s" % v.rstrip(b"\x00").decode("latin-1"))
    return 0


def main():
    global _out, _T0
    _T0 = time.monotonic()

    ap = argparse.ArgumentParser()
    ap.add_argument("--port", type=lambda s: int(s, 0), default=0x1200)
    ap.add_argument("--out", default=None)
    sub = ap.add_subparsers(dest="cmd", required=True)

    p = sub.add_parser("watch")
    p.add_argument("--secs", type=int, default=200)
    p.add_argument("--ival", type=float, default=5.0)
    p.add_argument("--table", type=int, default=6,
                   help="print the full table every N samples (0 = never)")
    p.set_defaults(fn=cmd_watch)

    p = sub.add_parser("ids")
    p.set_defaults(fn=cmd_ids)

    p = sub.add_parser("lookup")
    p.add_argument("service", nargs="?", type=lambda s: int(s, 0), default=0)
    p.add_argument("instance", nargs="?", type=lambda s: int(s, 0), default=0)
    p.add_argument("--wait", type=float, default=1.5)
    p.set_defaults(fn=cmd_lookup)

    p = sub.add_parser("call")
    p.add_argument("--svc", type=lambda s: int(s, 0), required=True)
    p.add_argument("--instance", type=lambda s: int(s, 0), default=0)
    p.add_argument("--msg", type=lambda s: int(s, 0), required=True)
    p.add_argument("--tlv", action="append", default=[])
    p.add_argument("--txn", type=lambda s: int(s, 0), default=1)
    p.add_argument("--at", default=None, help="node:port, skip the lookup")
    p.add_argument("--tries", type=int, default=6)
    p.add_argument("--wait", type=float, default=2.0)
    p.set_defaults(fn=cmd_call)

    p = sub.add_parser("probe")
    p.add_argument("--svc", type=lambda s: int(s, 0), required=True)
    p.add_argument("--instance", type=lambda s: int(s, 0), default=0)
    p.add_argument("--at", default=None, help="node:port, skip the lookup")
    p.add_argument("--tries", type=int, default=6)
    p.add_argument("--wait", type=float, default=1.5)
    p.add_argument("msgs", nargs="+", type=lambda s: int(s, 0))
    p.set_defaults(fn=cmd_probe)

    p = sub.add_parser("sfr")
    p.add_argument("--svc", type=lambda s: int(s, 0), default=0x2B)
    p.add_argument("--instance", type=lambda s: int(s, 0), default=0)
    p.add_argument("--msg", type=lambda s: int(s, 0), default=0x21)
    p.add_argument("--subsys", default="modem")
    p.add_argument("--at", default=None, help="node:port, skip the lookup")
    p.add_argument("--tries", type=int, default=8)
    p.add_argument("--wait", type=float, default=2.0)
    p.set_defaults(fn=cmd_sfr)

    args = ap.parse_args()
    if args.out:
        _out = open(args.out, "a")
    return args.fn(args)


if __name__ == "__main__":
    sys.exit(main())
