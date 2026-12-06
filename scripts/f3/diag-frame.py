#!/usr/bin/env python3
"""Build (and optionally send) a DIAG/QCDM frame for the SDX55M.

The modem wants HDLC framing with a *reflected* CRC-16 (X-25: poly 0x1021
reflected = 0x8408, init 0xFFFF, result inverted, low byte first) - see M215.
A wrong CRC makes the modem answer 0x13 DIAG_BAD_CMD to every frame.

    diag-frame.py 7d0500001f000000          # print the framed hex
    diag-frame.py --send 7d050000ffffffff   # write it to mhi_raw's DIAG node

Payload is the raw DIAG packet (command byte first), hex, no 0x prefix.
"""
import sys

FLAG = 0x7E
ESC = 0x7D


def crc16_x25(data):
    crc = 0xFFFF
    for b in data:
        crc ^= b
        for _ in range(8):
            crc = (crc >> 1) ^ 0x8408 if crc & 1 else crc >> 1
    return crc ^ 0xFFFF


def frame(payload):
    body = payload + crc16_x25(payload).to_bytes(2, "little")
    out = bytearray()
    for b in body:
        if b in (FLAG, ESC):
            out += bytes((ESC, b ^ 0x20))
        else:
            out.append(b)
    return bytes(out) + bytes((FLAG,))


def main():
    args = sys.argv[1:]
    send = False
    if args and args[0] == "--send":
        send, args = True, args[1:]
    if not args:
        print(__doc__)
        return 2

    payload = bytes.fromhex(args[0])
    raw = frame(payload)
    print(raw.hex())
    if send:
        with open("/sys/kernel/debug/mhi_raw/DIAG", "wb") as f:
            f.write(raw)
        print("sent %d bytes" % len(raw), file=sys.stderr)
    return 0


if __name__ == "__main__":
    sys.exit(main())
