#!/usr/bin/env python3
"""Drive the SDX55M SBL's Sahara server one packet at a time and report what
comes back.

Background (M231/M232): the modem asserts ~100 s after reaching AMSS and the
host-side picture is empty - BHI_ERRCODE stays 0, the modem PMIC reports no
fault, and the DIAG/F3 stream carries no crash record.  The only place the
reason still exists is the modem's own DDR, so the question is whether Sahara
memory-debug (mode 2) can be reached instead of the image-download mode the SBL
asks for in HELLO (mode 0).

M232 first result: sending SWITCH_MODE(0x0C) before the handshake completes is
answered with a fresh HELLO every time, for every mode value including 0.  That
is the SBL's out-of-sequence reset, not a verdict on the command, so the probe
has to be able to send HELLO_RESP first and only then poke.

Steps are given on the command line and executed in order; whatever the device
sends between steps is printed verbatim.  The SBL re-sends HELLO after a
rejected packet, which restores a clean state, so a failed sequence can simply
be re-run with different steps.

    --steps resp0,switch2      complete the handshake, then ask for memory-debug
    --steps resp2              declare memory-debug in HELLO_RESP
    --steps resp0,ready        handshake, then READY
    --steps switch2            reproduce M232's out-of-sequence bounce

Sahara command numbers used here:
    0x01 HELLO   0x02 HELLO_RESP   0x03 READ_DATA   0x04 END_OF_IMAGE
    0x05 DONE    0x07 RESET        0x09 MEMORY_DEBUG 0x0A MEMORY_READ
    0x0B READY   0x0C SWITCH_MODE  0x0D EXEC        0x11 MEMORY_DEBUG_INFO
"""
import argparse
import os
import select
import struct
import sys
import time

CMD_NAMES = {
    0x01: "HELLO", 0x02: "HELLO_RESP", 0x03: "READ_DATA",
    0x04: "END_OF_IMAGE", 0x05: "DONE", 0x06: "DONE_RESP",
    0x07: "RESET", 0x08: "RESET_RESP", 0x09: "MEMORY_DEBUG",
    0x0A: "MEMORY_READ", 0x0B: "READY", 0x0C: "SWITCH_MODE",
    0x0D: "EXEC", 0x0E: "EXEC_RESP", 0x0F: "EXEC_DATA",
    0x10: "READY_EX", 0x11: "MEMORY_DEBUG_INFO", 0x12: "MEMORY_READ64",
}


def now():
    t = time.time()
    return time.strftime("%H:%M:%S", time.localtime(t)) + ".%03d" % (int(t * 1000) % 1000)


def log(tag, msg):
    print("[%s] %-12s %s" % (now(), tag, msg), flush=True)


def words_of(data):
    n = len(data) // 4
    return list(struct.unpack("<%dI" % n, data[:n * 4]))


def describe(data):
    w = words_of(data)
    if not w:
        return "len=%d (short)" % len(data)
    cmd = w[0]
    name = CMD_NAMES.get(cmd, "cmd0x%02x?" % cmd)
    body = " ".join("0x%08x" % x for x in w[:14])
    tail = "" if len(w) <= 14 else " ...(%d words)" % len(w)
    return "len=%d cmd=0x%02x(%s) %s%s" % (len(data), cmd, name, body, tail)


def drain(fd, seconds, tag):
    out = []
    end = time.monotonic() + seconds
    while True:
        left = end - time.monotonic()
        if left <= 0:
            return out
        r, _, _ = select.select([fd], [], [], min(left, 0.2))
        if not r:
            continue
        try:
            data = os.read(fd, 4096)
        except BlockingIOError:
            continue
        except OSError as exc:
            log(tag, "read failed: %s" % exc)
            return out
        if not data:
            return out
        log(tag + "_rx", describe(data))
        out.append(data)
    return out


def send(fd, words):
    buf = struct.pack("<%dI" % len(words), *words)
    try:
        return os.write(fd, buf)
    except OSError as exc:
        log("write", "FAILED [%s] -> %s" % (" ".join(str(w) for w in words), exc))
        return 0


def step_packet(fd, step, hello):
    """Translate one --steps token into a packet.  Returns (label, words|None)."""
    if step.startswith("resp"):
        mode = int(step[4:] or 0)
        ver = hello[2] if len(hello) > 2 else 2
        compat = hello[3] if len(hello) > 3 else 1
        return ("HELLO_RESP mode=%d" % mode,
                [0x02, 48, ver, compat, 0, mode, 0, 0, 0, 0, 0, 0])
    if step.startswith("switch"):
        return ("SWITCH_MODE mode=%d" % int(step[6:] or 0),
                [0x0C, 12, int(step[6:] or 0)])
    if step == "ready":
        return ("READY", [0x0B, 8])
    if step == "reset":
        return ("RESET", [0x07, 8])
    if step.startswith("hello"):
        mode = int(step[5:] or 0)
        return ("HELLO mode=%d" % mode,
                [0x01, 48, 2, 1, 1024, mode, 0, 0, 0, 0, 0, 0])
    if step.startswith("exec"):
        return ("EXEC cmd=%d" % int(step[4:] or 1), [0x0D, 12, int(step[4:] or 1)])
    return (None, None)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--dev", default="/dev/mhi_sahara0")
    ap.add_argument("--wait", type=float, default=2.0,
                    help="seconds to drain after each step packet")
    ap.add_argument("--settle", type=float, default=1.5,
                    help="seconds to drain right after open")
    ap.add_argument("--steps", default="resp0,switch2")
    args = ap.parse_args()

    steps = [s.strip() for s in args.steps.split(",") if s.strip()]

    flags = os.O_RDWR | os.O_NONBLOCK
    if hasattr(os, "O_CLOEXEC"):
        flags |= os.O_CLOEXEC
    log("open", args.dev)
    try:
        fd = os.open(args.dev, flags)
    except OSError as exc:
        log("open", "FAILED: %s" % exc)
        return 2

    rc = 0
    try:
        log("settle", "drain %.1fs before touching the device" % args.settle)
        pre = drain(fd, args.settle, "settle")
        hello = []
        for p in pre:
            w = words_of(p)
            if len(w) >= 6 and w[0] == 0x01:
                hello = w
                log("settle", "SBL HELLO mode=%d version=0x%x min=0x%x maxcmdlen=%d"
                    % (w[5], w[2], w[3], w[4]))
        if not pre:
            log("settle", "ring empty - no pending HELLO")

        for step in steps:
            label, pkt = step_packet(fd, step, hello)
            if pkt is None:
                log("step", "unknown step %r" % step)
                rc = 3
                break
            log("step", "-> %s" % label)
            if not send(fd, pkt):
                rc = 4
                break
            got = drain(fd, args.wait, step)
            if not got:
                log("step", "%s: silent" % step)
                continue
            for p in got:
                w = words_of(p)
                if not w:
                    continue
                if w[0] == 0x09:
                    log("step", "*** MEMORY_DEBUG: regions=%d"
                        % (w[2] if len(w) > 2 else -1))
                elif w[0] == 0x03 and len(w) >= 5:
                    log("step", "*** READ_DATA: image=%d offset=0x%x len=0x%x"
                        % (w[2], w[3], w[4]))
                elif w[0] == 0x11:
                    log("step", "*** MEMORY_DEBUG_INFO")
                elif w[0] == 0x07:
                    log("step", "*** device sent RESET")
                elif w[0] == 0x01:
                    log("step", "bounced: SBL re-sent HELLO (packet out of sequence)")
    finally:
        os.close(fd)
    return rc


if __name__ == "__main__":
    sys.exit(main())
