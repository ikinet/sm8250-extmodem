#!/usr/bin/env python3
"""qmi-qmux.py - hold up the host half of QMI/QMUX on an MHI "QMI pipe".

Why this exists (M259): with every MHI channel claimed and started, mhi0_QMI1
starts spitting out

    01 0b 00 80 00 00 02 00 27 00 00 00

six times at MHI READY and then once every ~25 s, forever, with tid 0 and no
reply.  Decoded as QMUX that is iftype 1 / length 11 / control flags 0x80 /
service CTL(0) / client 0 / QMI type 0x02 / txn 0 / msg 0x0027 (CTL Sync) /
0 TLVs.  In other words the modem is sitting there asking the host to do the
QMI registration handshake, which Android's qcrild does at boot and we never
did -- we only ever bound the channel (M259 excluded the *channel consumer*
layer, not the *protocol* on top of it).

Wire format, for reference (libqmi calls this QmiQmuxHeader):

    0       1..2      3          4        5          6     7     8..9    10..11   12..
    iftype  length    ctl_flags  service  client_id  type  txn   msg_id  qlen     tlvs

`length` counts everything after itself (flags+service+client+qmi).  ctl_flags
0x00 = request, 0x80 = response, 0x04 = indication.  QMI type 0x00/0x02/0x04 is
request/response/indication.  TLVs are type(u8) len(u16le) value.

The tool does not assume which of QMI0/QMI1 the modem answers on: it can hold
both at once, sends Sync on each, and reports where the replies come from.

Usage (on the device):
    qmi-qmux.py --chan QMI0,QMI1 --secs 240 [--sync-every 20] [--alloc-all]

Timeline once the debugfs node appears (i.e. once mhi_raw bound the channel):
    t+0    send CTL Sync on every channel
    t+2    CTL Get Version Info  (0x0021) -- the service list
    t+4    Allocate CID (0x0022) for every service the modem listed
    ...    keep listening, re-Sync every --sync-every seconds
"""

import argparse
import os
import struct
import sys
import time

DBG = "/sys/kernel/debug/mhi_raw"

QMI_REQ, QMI_RSP, QMI_IND = 0x00, 0x02, 0x04
FLAG_REQ, FLAG_RSP, FLAG_IND = 0x00, 0x80, 0x04

CTL = 0x00
MSG_VERSION = 0x0021     # CTL Get Version Info
MSG_ALLOC = 0x0022       # CTL Allocate CID
MSG_SYNC = 0x0027        # CTL Sync

SERVICE_NAMES = {
    0x00: "CTL", 0x01: "WDS", 0x02: "DMS", 0x03: "NAS", 0x04: "QOS",
    0x05: "WMS", 0x06: "PDS", 0x07: "AUTH", 0x08: "AT", 0x09: "VOICE",
    0x0a: "CAT2", 0x0b: "UIM", 0x0c: "PBM", 0x0d: "QCHAT", 0x0e: "RMTFS",
    0x0f: "LOC", 0x10: "SAR", 0x11: "IMSP", 0x12: "IMSVT", 0x13: "IMSA",
    0x14: "COEX", 0x15: "PDC", 0x16: "DSD", 0x17: "ADP", 0x18: "DFS",
    0x19: "SSCTL", 0x1a: "TMD", 0x1b: "CAT", 0x1c: "RMS", 0x1d: "DMS?",
    0x1e: "GMS", 0x1f: "GAS", 0x20: "DPM", 0x21: "GSS", 0x22: "BSP",
    0x23: "QBI", 0x24: "IMSR", 0x25: "FS", 0x26: "TMD?",
    0x2b: "AT?", 0x30: "WDA", 0x31: "TS", 0x33: "RF", 0x36: "CSD",
    0x40: "SSCTL?", 0x41: "???", 0x42: "QSL", 0x43: "QBT",
}


def svc_name(s):
    return SERVICE_NAMES.get(s, "0x%02x" % s)


def tlv(t, v):
    return bytes([t]) + struct.pack("<H", len(v)) + v


def qmux(service, client, qtype, txn, msgid, tlvs=b"", flags=FLAG_REQ):
    """QMUX length is (total frame length - 1): it covers the length field
    itself plus flags/service/client/qmi.  Verified against the modem's own
    Sync frame (12 bytes, length 0x000b = 6-byte QMI message + 5)."""
    qmi = struct.pack("<BBHH", qtype, txn, msgid, len(tlvs)) + tlvs
    body = bytes([flags, service, client]) + qmi
    return b"\x01" + struct.pack("<H", len(body) + 2) + body


class Chan:
    """One claimed channel: write frames to <name>, read the RX ring from <name>_stream."""

    def __init__(self, name):
        self.name = name
        self.wfd = None
        self.rfd = None
        self.buf = b""
        self.txn = 1
        self.rx = 0
        self.tx = 0
        self.gone = False
        self.last_junk = 0.0

    def wait(self, deadline):
        """Wait for the debugfs nodes to show up (mhi_raw binds at MHI READY)."""
        tx_path = os.path.join(DBG, self.name)
        rx_path = tx_path + "_stream"
        warned = False
        while time.time() < deadline:
            if os.path.exists(tx_path) and os.path.exists(rx_path):
                try:
                    self.wfd = os.open(tx_path, os.O_WRONLY)
                    self.rfd = os.open(rx_path, os.O_RDONLY)
                    log("=== %s: debugfs up, listening" % self.name)
                    return True
                except OSError as e:
                    log("=== %s: open failed: %s" % (self.name, e))
            elif not warned:
                log("=== %s: waiting for %s" % (self.name, tx_path))
                warned = True
            time.sleep(0.1)
        return False

    def send(self, frame, what):
        if self.wfd is None:
            return
        try:
            os.write(self.wfd, frame)
        except OSError as e:
            log("[%7.2f] %s TX failed: %s" % (time.time() - T0, self.name, e))
            return
        self.tx += 1
        log("[%7.2f] %s TX %s  %s" % (time.time() - T0, self.name, what,
                                      frame.hex(" ")))

    def next_txn(self):
        t = self.txn
        self.txn = (self.txn + 1) & 0xFF
        if self.txn == 0:
            self.txn = 1
        return t

    def reopen(self):
        """The chain does `rmmod mhi_raw` and later insmods it again, so the
        debugfs nodes come and go; re-open rather than sit on a dead fd.

        Only the *write* node is authoritative: mhi_raw_remove() drops that one
        but leaks <chan>_stream, whose private_data then points at freed memory
        (M237 -- reading it oopses).  So a channel is dead exactly when the
        write node is gone, and we must never touch either fd after that.
        """
        tx_path = os.path.join(DBG, self.name)
        rx_path = tx_path + "_stream"
        if not os.path.exists(tx_path):
            for fd in (self.wfd, self.rfd):
                if fd is not None:
                    try:
                        os.close(fd)
                    except OSError:
                        pass
            self.wfd = self.rfd = None
            if not self.gone:
                self.gone = True
                log("[%7.2f] %s: node gone -> modem left mission mode (assert)"
                    % (time.time() - T0, self.name))
            return False
        if self.rfd is not None:
            return True
        try:
            self.wfd = os.open(tx_path, os.O_WRONLY)
            self.rfd = os.open(rx_path, os.O_RDONLY)
            self.buf = b""
            log("[%7.2f] %s: re-opened debugfs" % (time.time() - T0, self.name))
            return True
        except OSError:
            return False

    def drain(self, on_frame):
        if self.rfd is None:
            return
        try:
            chunk = os.read(self.rfd, 1 << 16)
        except OSError:
            self.rfd = None
            return
        if not chunk:
            return
        self.buf += chunk
        while len(self.buf) >= 3:
            if self.buf[0] != 0x01:
                # Not a QMUX frame.  After the modem dies this ring is freed
                # memory and the "frames" are arbitrary kernel text (q10 wrote
                # 1.9 GB of it), so drop the whole buffer and say so once a
                # second instead of per byte.
                now = time.time()
                if now - self.last_junk > 1.0:
                    self.last_junk = now
                    log("[%7.2f] %s RX junk (%d bytes, head %s) -- dropping"
                        % (now - T0, self.name, len(self.buf), self.buf[:8].hex(" ")))
                self.buf = b""
                break
            total = 1 + struct.unpack("<H", self.buf[1:3])[0]
            if len(self.buf) < total:
                break
            frame, self.buf = self.buf[:total], self.buf[total:]
            self.rx += 1
            on_frame(self, frame)


T0 = time.time()


def log(msg):
    print(msg, flush=True)


def decode(frame):
    """Return (svc, cid, qtype, txn, msgid, tlvs, flags) or None."""
    if len(frame) < 12:
        return None
    flags, svc, cid = frame[3], frame[4], frame[5]
    qtype, txn = frame[6], frame[7]
    msgid, qlen = struct.unpack("<HH", frame[8:12])
    return flags, svc, cid, qtype, txn, msgid, frame[12:12 + qlen]


def show_tlvs(tlvs):
    out = []
    i = 0
    while i + 3 <= len(tlvs):
        t = tlvs[i]
        ln = struct.unpack("<H", tlvs[i + 1:i + 3])[0]
        v = tlvs[i + 3:i + 3 + ln]
        out.append("tlv 0x%02x len %d: %s" % (t, ln, v.hex(" ") if v else "-"))
        i += 3 + ln
    return out


class Client:
    def __init__(self, chans, secs, sync_every, alloc_all, alloc_list, gap):
        self.chans = chans
        self.deadline = time.time() + secs
        self.sync_every = sync_every
        self.alloc_all = alloc_all
        self.alloc_list = alloc_list
        self.gap = gap
        self.next_sync = 0.0
        self.next_version = 0.0
        self.services = []          # from Get Version Info
        self.alloc_sent = {}        # chan -> [service]
        self.alloc_done = {}        # chan -> {service: cid or None}
        self.syncs = 0
        self.version_seen = 0

    def send_sync(self):
        for ch in self.chans:
            ch.send(qmux(CTL, 0, QMI_REQ, ch.next_txn(), MSG_SYNC), "CTL Sync req")
            time.sleep(self.gap)
        self.syncs += 1

    def send_version(self):
        for ch in self.chans:
            ch.send(qmux(CTL, 0, QMI_REQ, ch.next_txn(), MSG_VERSION),
                    "CTL Get Version Info")
            time.sleep(self.gap)

    def send_allocs(self, ch):
        todo = self.alloc_list or [s for s, _, _ in self.services]
        sent = self.alloc_sent.setdefault(ch.name, [])
        for s in todo:
            if s == CTL or s in sent:
                continue
            ch.send(qmux(CTL, 0, QMI_REQ, ch.next_txn(), MSG_ALLOC,
                         tlv(0x01, bytes([s]))),
                    "CTL Allocate CID svc 0x%02x (%s)" % (s, svc_name(s)))
            sent.append(s)
            self.alloc_done.setdefault(ch.name, {})[s] = None
            time.sleep(self.gap)

    def on_frame(self, ch, frame):
        d = decode(frame)
        now = time.time() - T0
        if d is None:
            log("[%7.2f] %s RX %dB short: %s" % (now, ch.name, len(frame), frame.hex(" ")))
            return
        flags, svc, cid, qtype, txn, msgid, tlvs = d
        kind = {QMI_REQ: "req", QMI_RSP: "rsp", QMI_IND: "ind"}.get(qtype, "type%d" % qtype)
        log("[%7.2f] %s RX %dB svc 0x%02x(%s) cid 0x%02x %s txn %d id 0x%04x len %d"
            % (now, ch.name, len(frame), svc, svc_name(svc), cid, kind, txn, msgid, len(tlvs)))
        for line in show_tlvs(tlvs):
            log("            " + line)

        if svc != CTL:
            return
        if msgid == MSG_SYNC:
            # The modem's own Sync (rsp, txn 0) means "re-register, host".  We
            # already re-Sync on a timer; just make sure one is queued soon.
            if qtype in (QMI_RSP, QMI_IND) and txn == 0:
                self.next_sync = min(self.next_sync, time.time() + 1.0)
        elif msgid == MSG_VERSION:
            self.version_seen += 1
            # output TLV 0x01: u8 count + {svc, major:u16, minor:u16}*
            # (TLV 0x02 with the result comes first, so walk the list)
            v = b""
            i = 0
            while i + 3 <= len(tlvs):
                t = tlvs[i]
                ln = struct.unpack("<H", tlvs[i + 1:i + 3])[0]
                if t == 0x01:
                    v = tlvs[i + 3:i + 3 + ln]
                    break
                i += 3 + ln
            if v:
                n = v[0]
                self.services = []
                off = 1
                for _ in range(n):
                    if off + 5 > len(v):
                        break
                    s = v[off]
                    major, minor = struct.unpack("<HH", v[off + 1:off + 5])
                    self.services.append((s, major, minor))
                    off += 5
                log("            services: %s" % ", ".join(
                    "%s %d.%d" % (svc_name(s), a, b) for s, a, b in self.services))
            if self.alloc_all:
                self.send_allocs(ch)
        elif msgid == MSG_ALLOC:
            # output TLV 0x02 = (result u16, error u16); TLV 0x01 = (svc, cid)
            res = err = None
            alloc = None
            i = 0
            while i + 3 <= len(tlvs):
                t = tlvs[i]
                ln = struct.unpack("<H", tlvs[i + 1:i + 3])[0]
                val = tlvs[i + 3:i + 3 + ln]
                if t == 0x02 and len(val) >= 4:
                    res, err = struct.unpack("<HH", val[:4])
                elif t == 0x01 and len(val) >= 2:
                    alloc = (val[0], val[1])
                i += 3 + ln
            if alloc:
                self.alloc_done.setdefault(ch.name, {})[alloc[0]] = alloc[1]
            log("            alloc -> result %s error %s%s"
                % (res, err, "" if not alloc else " cid 0x%02x for %s"
                   % (alloc[1], svc_name(alloc[0]))))

    def run(self):
        log("=== qmi-qmux: chans %s, %ds, sync every %ss"
            % (",".join(c.name for c in self.chans), self.deadline - time.time(),
               self.sync_every))
        alive = []
        for ch in self.chans:
            if ch.wait(self.deadline):
                alive.append(ch)
        if not alive:
            log("=== qmi-qmux: no channel appeared, giving up")
            return 1
        self.chans = alive
        # Catch the modem's own boot burst before anything else.
        self.send_sync()
        self.next_sync = time.time() + self.sync_every
        self.next_version = time.time() + 2.0

        while time.time() < self.deadline:
            for ch in self.chans:
                if not ch.reopen():
                    continue
                ch.drain(self.on_frame)
            now = time.time()
            if now >= self.next_version:
                self.next_version = 1e18   # once is enough unless a reply is missing
                self.send_version()
            if now >= self.next_sync:
                self.send_sync()
                self.next_sync = now + self.sync_every
            time.sleep(0.02)

        log("=== qmi-qmux: summary")
        for ch in self.chans:
            log("    %-5s tx %d rx %d" % (ch.name, ch.tx, ch.rx))
        for name, m in self.alloc_done.items():
            ok = ["%s=%s" % (svc_name(s), "0x%02x" % c if c is not None else "none")
                  for s, c in sorted(m.items())]
            log("    %s cids: %s" % (name, " ".join(ok) if ok else "-"))
        log("    version replies %d, sync requests sent %d"
            % (self.version_seen, self.syncs))
        return 0


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--chan", default="QMI0,QMI1")
    ap.add_argument("--secs", type=int, default=240)
    ap.add_argument("--sync-every", type=float, default=20.0)
    ap.add_argument("--alloc-all", action="store_true",
                    help="allocate a CID for every service in the version list")
    ap.add_argument("--alloc", default="",
                    help="comma separated service ids to allocate instead")
    ap.add_argument("--gap", type=float, default=0.12,
                    help="seconds between writes (mhi_raw reuses one UL buffer)")
    a = ap.parse_args()

    alloc_list = [int(x, 0) for x in a.alloc.split(",") if x.strip()]
    chans = [Chan(n) for n in a.chan.split(",") if n.strip()]
    sys.exit(Client(chans, a.secs, a.sync_every, a.alloc_all, alloc_list, a.gap).run())


if __name__ == "__main__":
    main()
