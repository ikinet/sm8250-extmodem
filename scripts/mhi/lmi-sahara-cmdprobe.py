#!/usr/bin/env python3
"""Sahara command-mode probe for lmi SDX55M.

On this platform device->host packets are only delivered after the MHI channel
is closed and reopened, so every read runs in its own short session and every
write is followed by a short hold before the channel is closed again.
"""
import os
import select
import struct
import sys
import time

DEV = "/dev/mhi_sahara0"
CMD_HELLO, CMD_HELLO_RESP = 1, 2
CMD_READ_DATA, CMD_END_OF_IMAGE = 3, 4
CMD_DONE, CMD_DONE_RESP = 5, 6
CMD_READY, CMD_SWITCH_MODE = 0x0B, 0x0C
CMD_EXEC, CMD_EXEC_RESP, CMD_EXEC_DATA = 0x0D, 0x0E, 0x0F
SAHARA_HELLO_LEN = 48


def log(tag, msg=""):
    print(f"[{time.strftime('%H:%M:%S')}] [{tag}] {msg}", flush=True)


def words_of(data):
    n = len(data) // 4
    return struct.unpack_from(f"<{n}I", data) if n else ()


def next_pkt(timeout=8.0):
    """One open/read/close cycle: the only reliable way to see a packet here."""
    fd = os.open(DEV, os.O_RDWR | os.O_NONBLOCK | os.O_CLOEXEC)
    try:
        end = time.monotonic() + timeout
        while True:
            left = end - time.monotonic()
            if left <= 0:
                return None
            r, _, _ = select.select([fd], [], [], left)
            if not r:
                return None
            try:
                data = os.read(fd, 4096)
            except BlockingIOError:
                continue
            if data:
                return data
    finally:
        os.close(fd)


def send(payload, hold=1.0):
    fd = os.open(DEV, os.O_RDWR | os.O_NONBLOCK | os.O_CLOEXEC)
    try:
        os.write(fd, payload)
        time.sleep(hold)
    finally:
        os.close(fd)


def main():
    cmd_id = int(sys.argv[1]) if len(sys.argv) > 1 else 9

    pkt = next_pkt(15)
    if not pkt:
        log("hello", "none")
        return 2
    w = words_of(pkt)
    log("hello", f"len={len(pkt)} words={w[:6]}")

    version = w[2] if len(w) > 2 else 2
    compatible = w[3] if len(w) > 3 else 1
    hello_resp = struct.pack("<12I", CMD_HELLO_RESP, SAHARA_HELLO_LEN, version,
                             compatible, 0, 3, 0, 0, 0, 0, 0, 0)
    log("tx", "HELLO_RESP mode=3")
    send(hello_resp)

    ready = False
    for _ in range(4):
        pkt = next_pkt(10)
        if not pkt:
            log("ready", "none")
            continue
        w = words_of(pkt)
        log("rx", f"len={len(pkt)} words={w[:4]}")
        if w and w[0] == CMD_READY:
            ready = True
            break
        if w and w[0] == CMD_HELLO:
            log("tx", "HELLO_RESP mode=3 (again)")
            send(hello_resp)
    if not ready:
        log("ready", "never received CMD_READY")
        return 3

    log("tx", f"CMD_EXEC id={cmd_id}")
    send(struct.pack("<3I", CMD_EXEC, 12, cmd_id))

    resp = None
    for _ in range(4):
        pkt = next_pkt(10)
        if not pkt:
            log("exec_resp", "none")
            continue
        w = words_of(pkt)
        log("rx", f"len={len(pkt)} words={w[:6]}")
        if w and w[0] == CMD_EXEC_RESP:
            resp = w
            break
    if not resp or len(resp) < 4:
        log("exec_resp", "never received CMD_EXEC_RESP")
        return 4

    length = resp[3]
    log("exec_resp", f"response_len={length}")
    if length == 0:
        log("done", "empty command response")
        return 0

    log("tx", "CMD_EXEC_DATA")
    send(struct.pack("<3I", CMD_EXEC_DATA, 12, cmd_id))

    got = b""
    end = time.monotonic() + 30
    while len(got) < length and time.monotonic() < end:
        chunk = next_pkt(6)
        if not chunk:
            continue
        got += chunk
        log("exec_data", f"got={len(got)}/{length}")
    text = "".join(chr(c) if 32 <= c < 127 or c in (10, 13, 9) else "." for c in got)
    print(text[:6000], flush=True)
    with open("/tmp/sahara_cmd_payload.bin", "wb") as fh:
        fh.write(got)
    log("done", f"saved {len(got)} bytes to /tmp/sahara_cmd_payload.bin")
    return 0


if __name__ == "__main__":
    sys.exit(main())
