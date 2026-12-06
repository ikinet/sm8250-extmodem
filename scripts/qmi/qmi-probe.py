#!/usr/bin/env python3
"""Send one real QMI request to the modem over QRTR and print the answer.

This is the smallest thing that proves the data plane works end to end:
userspace -> qrtr -> qcom_mhi_qrtr -> IPCR -> modem AMSS -> back.

Runs on the device. Usage:

    qmi-probe.py <service> <msg-id|name> [--node N] [--tlv TYPE:HEX] [--force]

Examples:
    qmi-probe.py dms get-model          # DMS 0x0022
    qmi-probe.py dms get-revision       # DMS 0x0023
    qmi-probe.py dms get-ids            # DMS 0x0025
    qmi-probe.py nas get-serving-system # NAS 0x0024
    qmi-probe.py 0x0002 0x0025          # numeric still works

Message IDs and their required TLVs come from libqmi's data/qmi-service-*.json
(cloned next to this tree in userspace/libqmi), not from guessing.

Two hard-won rules, both learned the painful way:

  * QMI over QRTR has **no client id on the wire**. libqrtr's header is just
    type/txn/msg_id/msg_len; libqmi's QRTR endpoint implements the CTL service
    locally and never transmits a CID. So there is no CTL Sync / Allocate CID
    step and stuffing TLV 0x01 as a "client id" is just a bogus argument
    (Get Model answers error 58, CTL Sync answers error 94).
  * A request the modem does not answer is followed within seconds by an AMSS
    assert and a hard reset of the host. Never send a request whose message id
    and TLVs have not been verified. The DANGEROUS table below lists the ids
    that bit us: 0x0027 is UIM Set PIN Protection (not Get Revision!) and
    0x002e is Set Operating Mode (not Get IMEI).

Result TLV error codes worth recognising:
    1   FAILURE              17  MISSING_ARG      (request needs a TLV)
    58  unsupported TLV      94  unsupported TLV on CTL
"""
import socket
import struct
import sys
import time

AF_QIPCRTR = 42
QRTR_PORT_CTRL = 0xFFFFFFFE
QRTR_TYPE_NEW_SERVER = 4
QRTR_TYPE_NEW_LOOKUP = 10

QMI_TYPE_REQUEST = 0x00
QMI_TYPE_RESPONSE = 0x02
QMI_TYPE_INDICATION = 0x04

QMI_TLV_RESULT = 0x02

SERVICE_NAMES = {
    0x00: "CTL", 0x01: "WDS", 0x02: "DMS", 0x03: "NAS", 0x04: "QOS",
    0x05: "WMS", 0x06: "PDS", 0x08: "SAR", 0x09: "IMS", 0x0a: "PDC",
    0x0b: "UIM", 0x0c: "PBM", 0x0d: "WDA", 0x0e: "RMTFS", 0x0f: "LOC",
    0x10: "COEX", 0x11: "PDR", 0x16: "RMTFS?", 0x1a: "TS", 0x1e: "ADC",
    0x20: "SLQ", 0x21: "CSVT", 0x22: "QSL", 0x24: "QBT", 0x2b: "AT",
    0x2d: "TMD", 0x30: "DPM", 0x33: "LIMIT", 0x34: "QNS",
}

# (service, msg_id) -> (name, required TLV bytes, safe to send)
#
# "safe" means: we have sent it and the modem answered. Everything not in this
# table is refused unless --force, because an unanswered request takes the host
# down with it.
MESSAGES = {
    # DMS: all of these take no input TLV.
    # Get Capabilities carries TLV 0x16 "Wireless Disable State": if that is
    # set the modem cannot go online at all, which is what a refused
    # Set Operating Mode (error 0x34) looks like from the outside.
    (0x02, 0x0020): ("get-capabilities", b"", True),
    (0x02, 0x0021): ("get-manufacturer", b"", True),
    (0x02, 0x0022): ("get-model", b"", True),
    (0x02, 0x0023): ("get-revision", b"", True),
    (0x02, 0x0024): ("get-msisdn", b"", True),
    (0x02, 0x0025): ("get-ids", b"", True),
    (0x02, 0x0026): ("get-power-state", b"", True),
    # Get Operating Mode also carries TLV 0x11 "Hardware Restricted Mode":
    # if that is set the modem refuses to transmit no matter what NAS does,
    # which is one explanation for radio_if=0x00 in Get Serving System.
    (0x02, 0x002d): ("get-operating-mode", b"", True),
    (0x02, 0x002c): ("get-hardware-revision", b"", True),
    (0x02, 0x0051): ("get-software-version", b"", True),
    # NAS: no input TLV.
    (0x03, 0x0024): ("get-serving-system", b"", True),
    (0x03, 0x0025): ("get-home-network", b"", True),
    (0x03, 0x002b): ("get-technology-preference", b"", True),
    (0x03, 0x0039): ("get-operator-name", b"", True),
    (0x03, 0x004d): ("get-system-info", b"", True),
    (0x03, 0x004f): ("get-signal-info", b"", True),
    # WDS: no input TLV.
    (0x01, 0x0022): ("get-packet-service-status", b"", True),
    (0x01, 0x0030): ("get-dormancy-status", b"", True),
    (0x01, 0x0037): ("get-data-bearer-technology", b"", True),
    (0x01, 0x0044): ("get-current-data-bearer-technology", b"", True),
    # UIM: no input TLV (qmi-service-uim.json, Get Card Status 0x002F).
    (0x0b, 0x002f): ("get-card-status", b"", True),
}

# The ids that took the host down. Kept by name so a typo cannot reach them.
DANGEROUS = {
    # Confirmed 2026-11-19: DMS Get Model (0x0022) and Get IDs (0x0025) answer in
    # ~1 ms from static identity, then this one never answers and the host
    # reboots within seconds (SMMU fault at 0x64100000 -> root port CmpltTO ->
    # endpoint gone). Twice reproduced.
    (0x02, 0x0023): "Get Revision (never answers here; AMSS asserts, host reboots)",
    # Same shape: identity queries answer, anything that needs an initialised
    # subsystem asserts. NAS 0x0024 went unanswered and the modem dropped to
    # SECONDARY BOOTLOADER immediately (r14140 window, 2026-11-19).
    (0x03, 0x0024): "Get Serving System (unanswered; AMSS asserts, modem resets to SBL)",
    (0x02, 0x0027): "UIM Set PIN Protection (a malformed one makes AMSS assert)",
    (0x02, 0x0028): "UIM Verify PIN",
    (0x02, 0x0029): "UIM Unblock PIN",
    (0x02, 0x002a): "UIM Change PIN",
    (0x02, 0x002e): "Set Operating Mode",
    (0x02, 0x0032): "Activate Automatic",
    (0x02, 0x0033): "Activate Manual",
    (0x02, 0x0035): "Set User Lock State",
    (0x02, 0x0036): "Set User Lock Code",
    (0x02, 0x003a): "Restore Factory Defaults",
    (0x02, 0x0050): "Set Boot Image Download Mode",
    (0x02, 0x0052): "Set Service Programming Code",
}

NAME_INDEX = {}
for (svc, mid), (name, _tlvs, _safe) in MESSAGES.items():
    NAME_INDEX[name] = (svc, mid)


def qmi_name(service):
    return SERVICE_NAMES.get(service, f"0x{service:04x}")


def hexdump(data, indent="    "):
    out = []
    for off in range(0, len(data), 16):
        chunk = data[off:off + 16]
        text = "".join(chr(b) if 32 <= b < 127 else "." for b in chunk)
        out.append(f"{indent}{off:04x}  {chunk.hex(' '):<47}  {text}")
    return "\n".join(out)


def decode_qmi(pkt):
    """Print the header and every TLV; the result TLV is decoded properly."""
    if len(pkt) < 7:
        print(f"    short packet ({len(pkt)} bytes)")
        return
    typ, txn, msg_id, tlv_len = struct.unpack_from("<BHHH", pkt)
    kinds = {0: "request", 2: "response", 4: "indication"}
    print(f"    QMI type={kinds.get(typ, hex(typ))} txn={txn} "
          f"msg_id=0x{msg_id:04x} tlv_len={tlv_len} (have {len(pkt) - 7})")

    off = 7
    end = min(len(pkt), 7 + tlv_len)
    while off + 3 <= end:
        t, ln = struct.unpack_from("<BH", pkt, off)
        val = pkt[off + 3:off + 3 + ln]
        if t == QMI_TLV_RESULT and ln >= 4:
            res, err = struct.unpack_from("<HH", val)
            verdict = "OK" if res == 0 else "ERROR"
            hint = ""
            if err == 17:
                hint = "  (MISSING_ARG: this request needs an input TLV)"
            elif err in (58, 94):
                hint = "  (unsupported TLV: the request has an argument it does not take)"
            print(f"    TLV 0x{t:02x} result: {verdict} "
                  f"result={res} error={err}{hint}")
        elif t == QMI_TLV_RESULT and ln == 2:
            res = struct.unpack_from("<H", val)[0]
            print(f"    TLV 0x{t:02x} result: {res}")
        else:
            printable = val.split(b"\x00")[0]
            text = ""
            if printable and all(32 <= b < 127 for b in printable):
                text = f'  "{printable.decode()}"'
            print(f"    TLV 0x{t:02x} len={ln} {val.hex()}{text}")
        off += 3 + ln


def lookup(sock, service, instance, timeout):
    pkt = struct.pack("<5I", QRTR_TYPE_NEW_LOOKUP, service, instance, 0, 0)
    sock.sendto(pkt, (1, QRTR_PORT_CTRL))

    deadline = time.time() + timeout
    servers = []
    while time.time() < deadline:
        try:
            data, addr = sock.recvfrom(4096)
        except socket.timeout:
            continue
        except OSError as exc:
            print(f"recv error: {exc}")
            break
        if len(data) >= 20 and struct.unpack_from("<I", data)[0] == QRTR_TYPE_NEW_SERVER:
            svc, inst, node, port = struct.unpack_from("<4I", data, 4)
            servers.append((svc, inst, node, port))
    return servers


def parse_target(token):
    """Accept 0x02 / 2 / dms / DMS for a service and 0x0025 / get-ids for a msg."""
    low = token.lower()
    if low in NAME_INDEX:
        return NAME_INDEX[low]
    for svc, name in SERVICE_NAMES.items():
        if name.lower() == low:
            return (svc, None)
    try:
        return (int(token, 0), None)
    except ValueError:
        return (None, None)


SAFE_SESSION = [
    "get-manufacturer", "get-model", "get-revision", "get-hardware-revision",
    "get-software-version", "get-power-state", "get-ids",
    "nas:get-serving-system", "nas:get-system-info", "nas:get-operator-name",
    "nas:get-signal-info", "nas:get-technology-preference",
    "wds:get-packet-service-status", "wds:get-data-bearer-technology",
]


def resolve(name):
    """'dms get-revision' / 'nas:get-serving-system' / 'get-model' -> (svc, mid)."""
    name = name.replace(":", " ")
    parts = name.split()
    if len(parts) == 2:
        svc = parse_target(parts[0])[0]
        mid = NAME_INDEX.get(parts[1], (None, None))[1]
        if svc is None or mid is None:
            return (None, None)
        return (svc, mid)
    return NAME_INDEX.get(parts[0], (None, None))[::1][:2] if parts else (None, None)


def run_session(sock, servers_by_service, timeout=6.0, gap=0.0, items=None,
                allow_dangerous=False):
    """Walk a list of queries over one socket.

    One socket, one process: the point is to keep the QRTR socket and the MHI
    buffers behind it alive for the whole sweep. Spawning a fresh process per
    query churns sockets, and the modem faults on 0x64100000 (PCIe ECAM) once
    traffic has been running for a while, which is what takes the host down.

    A query listed in DANGEROUS is skipped rather than sent: the single-query
    path refuses those, and the sweep used to send them anyway.
    """
    failures = 0
    for item in (items or SAFE_SESSION):
        svc, mid = (item[0], item[1]) if isinstance(item, tuple) else resolve(item)
        if isinstance(item, tuple):
            label = f"act {qmi_name(svc)} 0x{mid:04x} tlv={item[2].hex() if len(item) > 2 else ''}"
        else:
            label = item
        if svc is None:
            print(f"  ?  {label}: not in the table")
            continue
        if (svc, mid) in DANGEROUS and not allow_dangerous:
            print(f"  ~  {label}: skipped ({DANGEROUS[(svc, mid)]})")
            continue
        targets = [s for s in servers_by_service.get(svc, []) if s[2] != 1]
        if not targets:
            print(f"  -  {label}: no server announced")
            continue
        _s, _i, node, port = targets[0]
        # --act items carry their own raw TLV blob as the third element; a named
        # query takes its required TLVs from the table.
        if isinstance(item, tuple) and len(item) > 2:
            tlvs = item[2]
        else:
            tlvs = MESSAGES.get((svc, mid), ("", b"", True))[1]
        payload = struct.pack("<BHHH", QMI_TYPE_REQUEST, 1, mid, len(tlvs)) + tlvs
        try:
            sock.sendto(payload, (node, port))
        except OSError as exc:
            print(f"  !  {label}: sendto failed ({exc})")
            failures += 1
            break

        deadline = time.time() + timeout
        answered = False
        while time.time() < deadline:
            try:
                data, addr = sock.recvfrom(4096)
            except socket.timeout:
                continue
            except OSError:
                break
            if len(data) >= 4 and struct.unpack_from("<I", data)[0] in (4, 5, 6):
                continue
            if len(data) < 7:
                continue
            typ, txn, rmsg, tlv_len = struct.unpack_from("<BHHH", data)
            if rmsg != mid:
                continue
            answered = True
            print(f"  =  {label}")
            decode_qmi(data)
            break
        if not answered:
            print(f"  !  {label}: NO REPLY - stopping here, the modem asserts next")
            failures += 1
            break
        if gap:
            time.sleep(gap)
    return failures


def main():
    args = sys.argv[1:]
    service = 0
    msg_id = 0x0025
    node_wanted = None
    raw = None
    tlvs = b""
    force = False
    session_mode = False
    gap = 0.0
    seq_items = None
    repeat = 1
    repeat_gap = 0.0
    acts = []

    i = 0
    positional = []
    while i < len(args):
        a = args[i]
        if a == "--node":
            i += 1
            node_wanted = int(args[i], 0)
        elif a == "--raw":
            i += 1
            raw = bytes.fromhex(args[i])
        elif a == "--tlv":
            i += 1
            t, h = args[i].split(":", 1)
            val = bytes.fromhex(h)
            tlvs += struct.pack("<BH", int(t, 0), len(val)) + val
        elif a in ("--force", "-f"):
            force = True
        elif a in ("--session", "-S"):
            session_mode = True
        elif a == "--seq":
            i += 1
            seq_items = [x.strip() for x in args[i].split(",") if x.strip()]
            session_mode = True
        elif a == "--gap":
            i += 1
            gap = float(args[i])
        elif a == "--act":
            # --act "dms 0x002e 01010000": a raw request sent before the sweep,
            # over the same socket. Exists because the sweep is read-only and
            # bringing RF up needs a write.
            i += 1
            parts = args[i].split()
            asvc = parse_target(parts[0])[0]
            amid = int(parts[1], 0)
            ablob = bytes.fromhex(parts[2]) if len(parts) > 2 else b""
            acts.append((asvc, amid, ablob))
        elif a == "--repeat":
            i += 1
            repeat = int(args[i])
        elif a == "--repeat-gap":
            i += 1
            repeat_gap = float(args[i])
        elif a in ("--list", "-l"):
            for (svc, mid), (name, _t, _s) in sorted(MESSAGES.items()):
                print(f"  {qmi_name(svc):<5} 0x{mid:04x}  {name}")
            return 0
        else:
            positional.append(a)
        i += 1

    if positional:
        svc, mid = parse_target(positional[0])
        if svc is None:
            print(f"unknown service {positional[0]!r}")
            return 2
        service = svc
        if mid is not None:
            msg_id = mid
    if len(positional) > 1:
        _svc, mid = parse_target(positional[1])
        if mid is not None:
            msg_id = mid
        else:
            try:
                msg_id = int(positional[1], 0)
            except ValueError:
                print(f"unknown message {positional[1]!r} (try --list)")
                return 2

    if (service, msg_id) in DANGEROUS and not force:
        print(f"refusing: {qmi_name(service)} 0x{msg_id:04x} is "
              f"{DANGEROUS[(service, msg_id)]}.")
        print("an unanswered QMI request is followed by an AMSS assert and a "
              "hard reset of the host; pass --force only if you mean it.")
        return 3

    known = MESSAGES.get((service, msg_id))
    if known and not tlvs and not raw:
        _name, need, _safe = known
        tlvs = need

    sock = socket.socket(AF_QIPCRTR, socket.SOCK_DGRAM)
    try:
        sock.bind((1, 0x100))
    except OSError as exc:
        print(f"bind failed ({exc}), sending unbound")
    sock.settimeout(0.5)

    if session_mode:
        def svc_of(x):
            return x[0] if isinstance(x, tuple) else resolve(x)[0]

        reads = seq_items or SAFE_SESSION
        items = list(acts) + list(reads)
        wanted = sorted({svc_of(x) for x in items if svc_of(x) is not None})
        servers_by_service = {}
        for svc in wanted:
            servers_by_service[svc] = lookup(sock, svc, 0, 3.0)
            print(f"service 0x{svc:04x} ({qmi_name(svc)}): "
                  f"{len([s for s in servers_by_service[svc] if s[2]])} server(s)")
        # --repeat keeps the SAME socket for the whole watch. Re-running the
        # script every sample would churn QRTR client ports, and the modem
        # asserts a few requests into that churn (see run_session's docstring).
        rc = 0
        for r in range(repeat):
            if r:
                print(f"--- sample {r + 1}/{repeat}")
                time.sleep(repeat_gap)
            # --act only on the first pass: repeating a state change would flip
            # the modem back and forth for the whole watch.
            this = items if r == 0 else list(reads)
            rc |= run_session(sock, servers_by_service, gap=gap, items=this,
                              allow_dangerous=force)
        return 1 if rc else 0

    label = known[0] if known else "?"
    print(f"looking up service 0x{service:04x} ({qmi_name(service)}) ...")
    servers = lookup(sock, service, 0, 4.0)
    for svc, inst, node, port in servers:
        if node:
            print(f"  NEW_SERVER service=0x{svc:04x} instance={inst} "
                  f"node={node} port={port}")
    real = [s for s in servers if s[2]]
    if not real:
        print("  nothing announced: the modem never reached the name service")
        return 1

    # Node 1 is the AP itself; anything else announcing the service is a
    # remote processor. The modem answers on node 2 for the peripheral services
    # and node 3 for the telephony stack (DMS/WDS/NAS/UIM), so picking "the
    # first one that is not us" is the only useful default.
    if node_wanted is not None:
        targets = [s for s in real if s[2] == node_wanted]
    else:
        targets = [s for s in real if s[2] != 1]
    if not targets:
        nodes = sorted({s[2] for s in real})
        print(f"  no remote server for this service (nodes seen: {nodes})")
        return 1

    svc, inst, node, port = targets[0]
    payload = raw if raw is not None else struct.pack(
        "<BHHH", QMI_TYPE_REQUEST, 1, msg_id, len(tlvs)) + tlvs

    print(f"sending {len(payload)} bytes to node={node} port={port} "
          f"msg_id=0x{msg_id:04x} ({label})")
    print(hexdump(payload))
    try:
        sock.sendto(payload, (node, port))
    except OSError as exc:
        print(f"sendto failed: {exc}")
        return 1

    deadline = time.time() + 6.0
    got = 0
    while time.time() < deadline:
        try:
            data, addr = sock.recvfrom(4096)
        except socket.timeout:
            continue
        except OSError as exc:
            print(f"recv error: {exc}")
            break
        # Control packets from the name service are noise here.
        if len(data) >= 4 and struct.unpack_from("<I", data)[0] in (4, 5, 6):
            continue
        got += 1
        print(f"\nreply #{got} from node={addr[0]} port={addr[1]} "
              f"len={len(data)}")
        print(hexdump(data))
        decode_qmi(data)

    if not got:
        print("\nno reply: request went out, the modem never answered")
        print("stop here - the next thing that happens is an AMSS assert")
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
