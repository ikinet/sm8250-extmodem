#!/usr/bin/env python3
"""Ask the QRTR name service what services it knows about.

Runs on the device. The modem announces its QMI services over IPCR right after
the mission-mode channels start; the kernel's qrtr name service stores them, so
a NEW_LOOKUP round trip is the cheapest proof that the whole path works:
modem -> IPCR -> mhi -> qrtr -> userspace.

If the modem is dead (or D3hot) this prints "no replies".
"""
import socket
import struct
import sys
import time

AF_QIPCRTR = 42
QRTR_PORT_CTRL = 0xFFFFFFFE
QRTR_TYPE_NEW_SERVER = 4
QRTR_TYPE_NEW_LOOKUP = 10

CMD = {2: "HELLO", 3: "BYE", 4: "NEW_SERVER", 5: "DEL_SERVER",
       6: "DEL_CLIENT", 7: "RESUME_TX", 8: "EXIT", 9: "PING",
       10: "NEW_LOOKUP", 11: "DEL_LOOKUP"}


def main():
    timeout = float(sys.argv[1]) if len(sys.argv) > 1 else 5.0
    service = int(sys.argv[2], 0) if len(sys.argv) > 2 else 0
    instance = int(sys.argv[3], 0) if len(sys.argv) > 3 else 0

    sock = socket.socket(AF_QIPCRTR, socket.SOCK_DGRAM)
    # qrtr_bind() rejects any sq_node that is not the socket's own node, and the
    # local node here is 1; port 0 is rejected as well, so pick a fixed service.
    try:
        sock.bind((1, 0x100))
    except OSError as exc:
        print(f"bind failed ({exc}), sending unbound")
    sock.settimeout(0.5)

    # cmd + server{service, instance, node, port}
    pkt = struct.pack("<5I", QRTR_TYPE_NEW_LOOKUP, service, instance, 0, 0)
    sock.sendto(pkt, (1, QRTR_PORT_CTRL))
    print(f"sent NEW_LOOKUP service=0x{service:x} instance=0x{instance:x}")

    deadline = time.time() + timeout
    servers = []
    other = 0
    while time.time() < deadline:
        try:
            data, addr = sock.recvfrom(4096)
        except socket.timeout:
            continue
        except OSError as exc:
            print(f"recv error: {exc}")
            break

        if len(data) < 4:
            other += 1
            continue
        cmd = struct.unpack_from("<I", data)[0]
        name = CMD.get(cmd, f"0x{cmd:x}")
        if cmd == QRTR_TYPE_NEW_SERVER and len(data) >= 20:
            svc, inst, node, port = struct.unpack_from("<4I", data, 4)
            servers.append((svc, inst, node, port))
            print(f"NEW_SERVER service=0x{svc:04x} instance={inst} "
                  f"node={node} port={port}")
        else:
            other += 1
            print(f"{name} from node={addr[0]} port={addr[1]} "
                  f"len={len(data)} raw={data.hex()}")

    print(f"--- {len(servers)} server(s), {other} other packet(s)")
    if not servers:
        print("no replies: the modem's announcements never reached the ns "
              "(or it is suspended)")
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
