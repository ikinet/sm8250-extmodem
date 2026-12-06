#!/usr/bin/env python3
"""Play the host side of remotefs_sahara on the EFS channel.

Why this exists (M272): m283 left mhi_raw loaded with EFS claimed and no
reader attached, and mhi_raw's own RX log caught the one packet that
matters:

    [ 4952.131691] mhi_raw_probe mhi0_EFS: RX #1 48 bytes:
    01 00 00 00 30 00 00 00 02 00 00 00 01 00 00 00
    38 00 00 00 02 00 00 00 00 00 00 00 00 00 00 00
    00 00 00 00 00 00 00 00 00 00 00 00 00 00 00 00

That is remotefs_sio_pack_hello(pack, mode=2, counter=0) minus the 8-byte
outer header SIO strips, i.e. a Sahara HELLO.  The modem asserted
remotefs_sahara.c:850 exactly 10.000 s later -- the rx timeout.

The wire format (M272), 48 bytes = 12 u32:

    [0] command   [1] length (48)   [2] type as unpack() sees it
    [3] min_ver   [4] ...           [5] ...   [6] ...   [7] mode

remotefs_sahara.c decompiled:

    mem_dbg_hello()  --tx hello-->  remotefs_sio_rx(timeout=10000, &len)
        r = mem_dbg_dispatch()
        if r == 13 -> return 13                 (clean exit, no assert)
        if r == 0  -> "Success! Status : %d"
        if status != 5 -> ASSERT(sahara_status == SAHARA_END_OF_IMG_TRANSFER)

    mem_dbg_dispatch():
        r = unpack(ctx->rx, ctx->rx_len)         <- the reply
        if r: set_state(5, r); return 10         <- status becomes r

So unpack()'s return value *is* sahara_status, and 5 means "end of image
transfer".  unpack() returns 5 for a type-5 frame whose length is not 12,
so a 48-byte type-5 reply turns the 10 s timeout into a clean
"Failed! Status : 5" and the modem keeps running instead of asserting.

--mode hello sends a well-formed HELLO_RESP instead.  That only advances
the state machine to state 2, where the modem sends a type-9 frame and
waits for type 10 -- answering that is the next step, not this script.

--secs 0 means "run until killed".  e11 showed memory_debug is a *periodic*
task: it fires at mission+90, +180, +270 ... and every round needs an answer.
e11's responder was started with --secs 140, so the third hello (mission+270)
went unanswered and the modem asserted at +280 -- i.e. the 850 assert was
already solved and the round died of the *script's* lifetime, not the modem's.

Usage: efs-respond.py [--node EFS] [--secs 240] [--mode escape|hello]
                      [--raw /var/tmp/x.efs.raw] [--log /var/tmp/x.efs.log]
"""
import argparse
import os
import struct
import sys
import time

DBG = "/sys/kernel/debug/mhi_raw"

# Sahara HELLO: command 1, length 0x30, version 2, min_version 1,
# max_version 0x38, mode, counter.  Matched on the first four u32 only --
# mode/counter vary per attempt and we do not care which one it is.
HELLO_SIG = struct.pack("<IIII", 1, 48, 2, 1)


def build_escape():
    """48 bytes, wire[2] == 5 -> unpack() type-5 branch, len != 12 -> 5."""
    w = [0] * 12
    w[0] = 5          # command
    w[1] = 48         # length
    w[2] = 5          # type seen by unpack()
    return struct.pack("<12I", *w)


def build_hello_resp():
    """HELLO_RESP: unpack() needs [2]==2, [4] in {1,2}, [5] <= [4];
    the state-0 handler then reads [7] and wants 2 or 3."""
    w = [0] * 12
    w[0] = 2          # command = SAHARA_HELLO_RESP
    w[1] = 48         # length
    w[2] = 2          # version  (also unpack()'s "type")
    w[3] = 1          # min_version
    w[4] = 2          # max_version
    w[5] = 0          # status
    w[6] = 2          # mode
    w[7] = 2          # -> set_state(2, 0)
    return struct.pack("<12I", *w)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--node", default="EFS")
    ap.add_argument("--secs", type=float, default=240.0,
                    help="0 = run until killed (memory_debug is periodic)")
    ap.add_argument("--mode", default="escape", choices=("escape", "hello"))
    ap.add_argument("--raw", default="")
    ap.add_argument("--log", default="")
    args = ap.parse_args()

    stream = os.path.join(DBG, args.node + "_stream")
    send = os.path.join(DBG, args.node)

    logf = open(args.log, "w", buffering=1) if args.log else sys.stdout
    rawf = open(args.raw, "wb") if args.raw else None

    def say(msg):
        logf.write("%s %s\n" % (time.strftime("%H:%M:%S"), msg))

    reply = build_escape() if args.mode == "escape" else build_hello_resp()
    say("mode=%s reply=%s%s"
        % (args.mode, reply.hex(), "" if args.secs else " (no deadline)"))

    # Opening <chan>_stream can block inside lookup when the module from an
    # earlier round left a poisoned dentry behind (s41), so bound the wait:
    # the caller starts us ~90 s before the modem needs an answer.
    fd = None
    open_wait = args.secs if args.secs else 600.0
    t0 = time.time()
    while time.time() - t0 < open_wait:
        try:
            fd = os.open(stream, os.O_RDONLY | os.O_NONBLOCK)
            break
        except OSError as e:
            say("open %s: %s" % (stream, e))
            time.sleep(0.5)
    if fd is None:
        say("gave up waiting for the stream node")
        return 1
    say("reading %s" % stream)

    sfd = None
    buf = bytearray()
    answered = 0
    deadline = time.time() + args.secs if args.secs else None
    idle_since = time.time()

    while deadline is None or time.time() < deadline:
        try:
            chunk = os.read(fd, 65536)
        except BlockingIOError:
            chunk = b""
        except OSError as e:
            say("read: %s" % e)
            break
        if chunk:
            buf += chunk
            idle_since = time.time()
            if rawf:
                rawf.write(chunk)
                rawf.flush()      # the round may kill us with SIGTERM
            # The stream is a byte ring, but in practice each read lands on a
            # packet boundary (16 B end_of_transfer, 48 B hello), so dumping
            # short chunks verbatim is how we learn the rest of the protocol.
            if len(chunk) <= 128:
                say("rx %d bytes: %s" % (len(chunk), chunk.hex()))
            else:
                say("rx %d bytes, buf %d" % (len(chunk), len(buf)))

        # The ring hands us a byte stream, not packets, so scan for the
        # signature and keep the tail in case a packet straddles two reads.
        while True:
            i = buf.find(HELLO_SIG)
            if i < 0:
                if len(buf) > 4096:
                    del buf[:-4096]
                break
            if len(buf) - i < 48:
                break                      # wait for the rest
            pkt = bytes(buf[i:i + 48])
            w = struct.unpack("<12I", pkt)
            del buf[:i + 48]
            answered += 1
            say("hello #%d: %s" % (answered, pkt.hex()))
            say("  cmd=%d len=%d type=%d mode=%d counter=%d"
                % (w[0], w[1], w[2], w[5], w[6]))
            if sfd is None:
                try:
                    sfd = os.open(send, os.O_WRONLY)
                except OSError as e:
                    say("open %s: %s" % (send, e))
                    sfd = None
            if sfd is None:
                continue
            try:
                os.write(sfd, reply)
                say("  -> reply %s" % reply.hex())
            except OSError as e:
                say("  write: %s" % e)
                os.close(sfd)
                sfd = None

        if not chunk:
            time.sleep(0.02)
        if args.secs and time.time() - idle_since > args.secs:
            break

    say("done, %d hello(s) answered" % answered)
    try:
        os.close(fd)
    except OSError:
        pass
    if sfd is not None:
        os.close(sfd)
    if rawf:
        rawf.close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
