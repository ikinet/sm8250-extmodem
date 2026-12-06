#!/usr/bin/env python3
"""TFTP-over-QRTR server: hand `modem_pr/so/*.mbn` to the modem.

M216 7b: the AMSS keeps trying to dlopen firmware modules that are not on its
RFS/EFS, and asks the AP for them over IPCR:

    _FOPEN: file 529_0_0.mbn not found on RFS     ~ dlfs_std_io.c
    TFTP_STAT : /readonly/firmware/image/modem_pr/so/529_0_0.mbn
    conn opened sd = 37058, name = [sid = 4096, iid = 3]
    could not resolve remote host                 ~ tftp_socket_ipcr_modem.c

So the peer is QRTR service 0x1000 instance 3 (sid/iid) and the payload is RFC
1350 TFTP. Nothing published that service, so the lookup failed locally and the
request never left the modem.

The first datagram the modem sends after the service appears is a *write* of
`/readwrite/server_check.txt` - a liveness probe of the TFTP server. It only
goes on to fetch firmware once that write is acknowledged, so both directions
are implemented:

  RRQ (op 1) -> serve <root>/<path>            (root = mounted modem partition)
  WRQ (op 2) -> accept into <wdir>/<path>      (wdir must be writable)

Options the modem asks for: blksize (7680), timeoutms (1000), wsize (10). We
OACK blksize/timeoutms and drop wsize, so every DATA needs its own ACK.

usage: tftp-qrtr.py [--service 0x1000] [--instance 3] [--root /var/mnt/fw]
                    [--wdir /var/lib/tftp] [--port 0x1100] [--secs N]
                    [--out FILE] [--verbose] [--no-oack]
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

OP_RRQ, OP_WRQ, OP_DATA, OP_ACK, OP_ERROR, OP_OACK = 1, 2, 3, 4, 5, 6
OPNAME = {1: "RRQ", 2: "WRQ", 3: "DATA", 4: "ACK", 5: "ERROR", 6: "OACK"}

DEF_BLKSIZE = 512
MAX_BLKSIZE = 7680   # what the modem asks for; larger DATA is what it chokes on
RETRY_SECS = 1.5
RETRIES = 8

_out = None
_verbose = False


def log(msg):
    line = "[%s] %s" % (time.strftime("%H:%M:%S"), msg)
    print(line, flush=True)
    if _out:
        _out.write(line + "\n")
        _out.flush()


def hexdump(b, limit=96):
    s = b[:limit].hex()
    out = " ".join(s[i:i + 2] for i in range(0, len(s), 2))
    if len(b) > limit:
        out += " ...(%d bytes)" % len(b)
    return out


def cstr(buf, off):
    end = buf.find(b"\x00", off)
    if end < 0:
        return None, len(buf)
    return buf[off:end], end + 1


def parse_req(body):
    """filename, mode, {opt: val} - or None when the packet is malformed."""
    name, off = cstr(body, 0)
    if name is None:
        return None
    mode, off = cstr(body, off)
    if mode is None:
        return None
    opts = {}
    while off < len(body):
        k, off = cstr(body, off)
        if k is None:
            break
        v, off = cstr(body, off)
        if v is None:
            break
        opts[k.decode("latin-1").lower()] = v.decode("latin-1")
    return name.decode("latin-1"), mode.decode("latin-1").lower(), opts


def strip_prefix(p):
    for pre in ("/readonly/firmware/", "/readwrite/", "/readonly/",
                "/firmware/", "/"):
        if p.startswith(pre):
            return p[len(pre):]
    return p


def find_read(root, wdir, want):
    """`/readonly/firmware/image/x` -> `<root>/image/x`; also tries suffixes.

    `/readwrite/...` is the modem's own scratch area on the host: it writes a
    file there and reads it straight back (`/readwrite/mcfg.tmp`), so those
    paths have to resolve against the upload directory first.
    """
    p = strip_prefix(want)
    base = os.path.basename(want)
    cand = []
    if want.startswith("/readwrite/"):
        cand.append(os.path.join(wdir, p))
    cand.append(os.path.join(root, p))
    cand.append(os.path.join(root, "image", "modem_pr", "so", base))
    cand.append(os.path.join(root, "image", base))
    for c in cand:
        if os.path.isfile(c):
            return c
    return None


def ack(block):
    return struct.pack(">HH", OP_ACK, block)


def err(code, msg):
    return struct.pack(">HH", OP_ERROR, code) + msg.encode() + b"\x00"


def build_oack(opts, blksize, size, wsize=0):
    body = b""
    for k, v in opts.items():
        if k == "blksize":
            v = str(blksize)
        elif k == "tsize":
            v = str(size)
        elif k == "wsize":
            # Accepted now, so it has to be echoed (RFC 7440): the client uses
            # the echoed value to know how many blocks to expect per window.
            if wsize <= 0:
                continue
            v = str(wsize)
        elif k in ("timeoutms", "timeout", "seek", "rsize"):
            v = str(v)        # echo the window back, it is part of the protocol
        elif k == "unlink":
            # Qualcomm extension, not in any RFC: "unlink the destination before
            # writing". The modem's third request for /readwrite/mcfg.tmp carries
            # unlink=0 and then sends no DATA at all when the OACK comes back
            # without it - 40 rounds of "giving up after 9 tries", always the same
            # file. Echo it (0 = do not unlink, which is what we do anyway).
            v = str(v)
        else:
            continue
        body += k.encode() + b"\x00" + str(v).encode() + b"\x00"
    return struct.pack(">H", OP_OACK) + body


class ReadXfer:
    """We send DATA, the modem ACKs.

    Qualcomm's client reads in windows instead of whole files: every RRQ after
    the first carries `seek=<offset>` and `rsize=<len>`, and the transfer covers
    exactly that byte range. Ignoring the pair makes every chunk start at 0, the
    client's ELF validation fails and it restarts from seek=0 forever.

    A window is also *burst*: the 52- and 160-byte windows went through, but an
    8192-byte one is answered with ACK 0 once a second while we wait for the ACK
    of block 1. So the client only acknowledges once the whole window has been
    sent, and the server must push every block of it up front.

    ...but not the *whole range* at once.  The modem asks for `wsize=10` and
    then ACKs cumulatively every 10 blocks (s51: `ack 10`, `ack 20`).  Dumping
    the entire range in one burst overruns the MHI/QRTR path: the 207 692-byte
    tail chunk of 529_0_0.mbn (28 blocks) was sent in one go at 10:32:45, the
    modem got block 10, and the next log line is 101 s later -- a full minute
    and a half of the modem waiting for its own firmware page.  So `wsize` is
    honoured now: send at most wsize blocks, wait for the cumulative ACK, then
    send the next window.
    """

    def __init__(self, path, addr, blksize, offset=0, length=0, window=False,
                 wsize=0):
        self.path = path
        self.addr = addr
        self.blksize = blksize
        self.size = os.path.getsize(path)
        self.offset = offset
        self.length = min(length, max(0, self.size - offset)) if length else \
            max(0, self.size - offset)
        self.fh = open(path, "rb")
        self.fh.seek(offset)
        self.remaining = self.length
        self.window = window
        self.wsize = max(0, wsize)
        self.pkts = []
        self.base = 0          # block number just before self.pkts[0]
        self.block = 0
        self.last = None
        self.sent_at = 0.0
        self.tries = 0

    def build_window(self):
        """Fill self.pkts with the blocks of the next window.

        wsize=0 means "the client did not ask for windowing", which in this
        protocol only happens for non-windowed transfers, so the whole range
        goes out at once there.
        """
        self.pkts = []
        self.base = self.block
        limit = self.wsize
        n = 0
        while self.remaining > 0 and (limit == 0 or n < limit):
            data = self.fh.read(min(self.blksize, self.remaining))
            if not data:
                break
            self.remaining -= len(data)
            self.block = (self.block + 1) & 0xFFFF
            self.pkts.append(struct.pack(">HH", OP_DATA, self.block) + data)
            n += 1
        return self.pkts

    def send_next(self):
        data = self.fh.read(min(self.blksize, self.remaining))
        self.remaining -= len(data)
        self.block = (self.block + 1) & 0xFFFF
        self.last = struct.pack(">HH", OP_DATA, self.block) + data
        self.pkts.append(self.last)
        self.sent_at = time.time()
        self.tries += 1
        return self.last, self.remaining <= 0

    def stalled(self, now):
        return self.last is not None and now - self.sent_at >= RETRY_SECS

    def close(self):
        try:
            self.fh.close()
        except OSError:
            pass


class WriteXfer:
    """The modem sends DATA, we ACK and store."""

    def __init__(self, path, addr, blksize):
        self.path = path
        self.addr = addr
        self.blksize = blksize
        self.fh = open(path, "wb")
        self.expect = 1
        self.bytes = 0
        self.last_ack = ack(0)
        self.sent_at = time.time()
        self.tries = 1

    def on_data(self, block, payload):
        """-> (ack packet, done)"""
        if block == ((self.expect - 1) & 0xFFFF):
            # duplicate of the block we already stored: re-ack, do not rewrite
            self.last_ack = ack(block)
            self.sent_at = time.time()
            return self.last_ack, False
        if block != self.expect:
            return None, False
        self.fh.write(payload)
        self.bytes += len(payload)
        self.expect = (self.expect + 1) & 0xFFFF
        self.last_ack = ack(block)
        self.sent_at = time.time()
        self.tries = 1
        return self.last_ack, len(payload) < self.blksize

    def stalled(self, now):
        return now - self.sent_at >= RETRY_SECS

    def close(self):
        try:
            self.fh.close()
        except OSError:
            pass


def send_window(s, x):
    """Push one window: wsize blocks, or the whole range when wsize is 0."""
    if x.window:
        pkts = x.build_window()
        for p in pkts:
            safe_sendto(s, p, x.addr)
        if pkts:
            x.last = pkts[-1]
        x.sent_at = time.time()
        x.tries = 1
        log("   -> window: %d block(s), %d bytes%s"
            % (len(pkts), sum(len(p) - 4 for p in pkts),
               "" if x.remaining <= 0 else ", %d left" % x.remaining))
    else:
        pkt, done = x.send_next()
        safe_sendto(s, pkt, x.addr)
        log("   -> DATA block %d%s" % (x.block, " (last)" if done else ""))


def safe_sendto(sock, data, addr):
    """sendto that survives the peer disappearing.

    The modem resets on its own every ~75 s.  The moment it goes away, any
    sendto() still aimed at its QRTR port raises EPIPE, and an uncaught one
    takes the whole server down with it (M238: "line 474, in main / s.sendto(p,
    addr) / BrokenPipeError", NRestarts=7).  Every restart re-publishes
    0x1000:3, so the modem's next RRQ lands on a port nobody is listening on —
    that is exactly how `/readwrite/mcfg.tmp` got lost at 23.31 s in m234, and
    the MCFG stack then deactivated.

    Dropping the packet is the right answer: the transfer is either already
    dead (peer gone) or will be retried, and `tries > RETRIES` cleans it up.
    """
    try:
        sock.sendto(data, addr)
        return True
    except OSError as e:
        log("sendto %s failed: %s (peer gone?)" % (addr, e))
        return False

def main():
    global _out, _verbose
    ap = argparse.ArgumentParser()
    ap.add_argument("--service", type=lambda s: int(s, 0), default=0x1000)
    ap.add_argument("--instance", type=lambda s: int(s, 0), default=3)
    ap.add_argument("--root", default="/var/mnt/fw")
    ap.add_argument("--wdir", default="/var/lib/tftp")
    ap.add_argument("--port", type=lambda s: int(s, 0), default=0x1100)
    ap.add_argument("--secs", type=int, default=0, help="0 = run forever")
    ap.add_argument("--out", default=None)
    ap.add_argument("--verbose", action="store_true")
    ap.add_argument("--blksize-cap", type=int, default=MAX_BLKSIZE,
                    help="largest DATA payload we agree to (default %d)" % MAX_BLKSIZE)
    ap.add_argument("--no-oack", action="store_true",
                    help="ignore the option list and ACK 0 instead")
    args = ap.parse_args()

    _verbose = args.verbose
    if args.out:
        _out = open(args.out, "a")
    os.makedirs(args.wdir, exist_ok=True)

    s = socket.socket(AF_QIPCRTR, socket.SOCK_DGRAM)
    s.bind((LOCAL_NODE, args.port))
    safe_sendto(s, struct.pack("<5I", T_NEW_SERVER, args.service, args.instance,
                         LOCAL_NODE, args.port),
             (LOCAL_NODE, QRTR_PORT_CTRL))
    log("published service 0x%x:%d on node %d port 0x%x, root=%s wdir=%s"
        % (args.service, args.instance, LOCAL_NODE, args.port, args.root,
           args.wdir))

    xfers = {}
    served = 0
    t0 = time.time()
    print("READY", flush=True)

    while True:
        now = time.time()
        if args.secs and now - t0 >= args.secs:
            log("timeout after %ds, %d transfer(s) started" % (args.secs, served))
            break

        timeout = 1.0
        for key, x in list(xfers.items()):
            if not x.stalled(now):
                timeout = min(timeout, max(0.05, RETRY_SECS - (now - x.sent_at)))
                continue
            x.tries += 1
            if x.tries > RETRIES:
                log("%s: giving up after %d tries"
                    % (os.path.basename(x.path), x.tries))
                x.close()
                del xfers[key]
                continue
            if isinstance(x, ReadXfer):
                for p in (x.pkts if x.window else [x.last]):
                    safe_sendto(s, p, x.addr)
            else:
                safe_sendto(s, x.last_ack, x.addr)
            x.sent_at = now
            log("%s: retransmit (try %d)"
                % (os.path.basename(x.path), x.tries))

        try:
            r, _, _ = select.select([s], [], [], timeout)
        except InterruptedError:
            continue
        if not r:
            continue

        try:
            data, addr = s.recvfrom(65536)
        except OSError as e:
            log("recvfrom failed: %s" % e)
            continue
        if not data:
            continue
        op = struct.unpack_from(">H", data, 0)[0] if len(data) >= 2 else -1
        log("<- %d:%d %s len=%d" % (addr[0], addr[1],
                                    OPNAME.get(op, "op%d" % op), len(data)))
        if _verbose or op not in (OP_DATA, OP_ACK):
            log("   %s" % hexdump(data))

        if op in (OP_RRQ, OP_WRQ):
            req = parse_req(data[2:])
            if not req:
                log("   malformed request, ignored")
                continue
            want, mode, opts = req
            log("   request %r mode=%s opts=%s" % (want, mode, opts))

            if op == OP_RRQ:
                path = find_read(args.root, args.wdir, want)
                if path is None:
                    log("   NOT FOUND under %s" % args.root)
                    safe_sendto(s, err(1, "not found"), addr)
                    continue
                try:
                    blksize = int(opts.get("blksize", DEF_BLKSIZE))
                except ValueError:
                    blksize = DEF_BLKSIZE
                blksize = max(8, min(blksize, args.blksize_cap))
                try:
                    offset = int(opts.get("seek", 0))
                except ValueError:
                    offset = 0
                try:
                    length = int(opts.get("rsize", 0))
                except ValueError:
                    length = 0
                try:
                    wsize = int(opts.get("wsize", 0))
                except ValueError:
                    wsize = 0
                if addr in xfers:
                    xfers[addr].close()
                x = ReadXfer(path, addr, blksize, offset, length,
                             window=length > 0, wsize=wsize)
                served += 1
                log("   serving %s [%d..%d) of %d bytes, blksize %d%s"
                    % (path, offset, offset + x.length, x.size, blksize,
                       " burst" if x.window else ""))
                if opts and not args.no_oack:
                    x.last = build_oack(opts, blksize, x.length, wsize)
                    x.sent_at = time.time()
                    x.tries = 1
                    safe_sendto(s, x.last, addr)
                    log("   -> OACK %s" % " ".join(
                        "%s=%s" % (k, blksize if k == "blksize" else
                                   (x.length if k == "tsize" else v))
                        for k, v in sorted(opts.items())))
                else:
                    send_window(s, x)
                xfers[addr] = x
                continue

            # WRQ: the modem uploads (tombstones, server_check.txt, ...)
            rel = strip_prefix(want).lstrip("/") or "upload.bin"
            dest = os.path.join(args.wdir, rel)
            os.makedirs(os.path.dirname(dest) or ".", exist_ok=True)
            if addr in xfers:
                xfers[addr].close()
            x = WriteXfer(dest, addr, DEF_BLKSIZE)
            served += 1
            log("   accepting upload -> %s" % dest)
            if opts and not args.no_oack:
                try:
                    blksize = int(opts.get("blksize", DEF_BLKSIZE))
                except ValueError:
                    blksize = DEF_BLKSIZE
                blksize = max(8, min(blksize, args.blksize_cap))
                x.blksize = blksize
                pkt = build_oack(opts, blksize, 0)
                x.last_ack = pkt
                x.sent_at = time.time()
                safe_sendto(s, pkt, addr)
                log("   -> OACK blksize=%d" % blksize)
            else:
                safe_sendto(s, x.last_ack, addr)
                log("   -> ACK 0")
            xfers[addr] = x

        elif op == OP_DATA:
            block = struct.unpack_from(">H", data, 2)[0]
            x = xfers.get(addr)
            if not isinstance(x, WriteXfer):
                log("   DATA for unknown transfer, ignored")
                continue
            pkt, done = x.on_data(block, data[4:])
            if pkt is None:
                log("   block %d out of order (expect %d), ignored"
                    % (block, x.expect))
                continue
            safe_sendto(s, pkt, addr)
            log("   -> ACK %d (%d bytes so far)" % (block, x.bytes))
            if done:
                x.close()
                log("   upload %s done (%d bytes)"
                    % (os.path.basename(x.path), x.bytes))
                try:
                    if x.bytes <= 256:
                        log("   content: %r" % open(x.path, "rb").read())
                except OSError:
                    pass
                del xfers[addr]

        elif op == OP_ACK:
            block = struct.unpack_from(">H", data, 2)[0]
            x = xfers.get(addr)
            if not isinstance(x, ReadXfer):
                log("   ACK for unknown transfer, ignored")
                continue
            if x.last and x.last[:2] == struct.pack(">H", OP_OACK):
                if block != 0:
                    log("   ack %d for OACK, ignored" % block)
                    continue
                send_window(s, x)
                continue
            if x.window:
                if block == x.block:
                    if x.remaining > 0:
                        # cumulative ACK for the window just sent: next one
                        send_window(s, x)
                    else:
                        log("   %s window done (%d bytes, %d block(s))"
                            % (os.path.basename(x.path), x.length, x.block))
                        x.close()
                        del xfers[addr]
                elif block < x.block:
                    # resend only the tail of the *current* window
                    idx = (block - x.base) & 0xFFFF
                    if 0 <= idx < len(x.pkts):
                        for p in x.pkts[idx:]:
                            safe_sendto(s, p, addr)
                        log("   ack %d -> resend blocks %d..%d"
                            % (block, block + 1, x.block))
                    else:
                        for p in x.pkts:
                            safe_sendto(s, p, addr)
                        log("   ack %d outside window %d..%d -> resend all"
                            % (block, x.base + 1, x.block))
                    x.sent_at = time.time()
                else:
                    log("   ack %d > last block %d, ignored" % (block, x.block))
                continue
            if block != x.block:
                # a duplicate ACK for the previous block is TFTP's way of asking
                # for the current one again; answer at once instead of waiting
                # for our own 1.5 s timer
                if block == ((x.block - 1) & 0xFFFF) and x.last:
                    safe_sendto(s, x.last, x.addr)
                    x.sent_at = time.time()
                    log("   dup ack %d -> resend block %d" % (block, x.block))
                else:
                    log("   ack %d != block %d, ignored" % (block, x.block))
                continue
            if x.remaining <= 0:
                log("   %s window done (%d bytes, %d block(s))"
                    % (os.path.basename(x.path), x.length, x.block))
                x.close()
                del xfers[addr]
                continue
            pkt, done = x.send_next()
            safe_sendto(s, pkt, addr)
            log("   -> DATA block %d%s" % (x.block, " (last)" if done else ""))

        elif op == OP_ERROR:
            code = struct.unpack_from(">H", data, 2)[0]
            msg, _ = cstr(data, 4)
            log("   peer error %d: %r" % (code, msg))
            x = xfers.pop(addr, None)
            if x:
                x.close()

    for x in xfers.values():
        x.close()


main()
