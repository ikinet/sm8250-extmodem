#!/usr/bin/env python3
"""M300: why does WDS 0x0020 return InvalidOperation(0x0046)?

Probes, in order:
  1. WDS 0x0022 Get Packet Statistics      - is the WDS service sane at all
  2. WDS 0x002B Get Profile (index 0x27)   - does profile id 53 (APN 3GWAP) still exist
  3. NAS 0x0024 Get Serving System         - is the modem registered (no attach -> start fails)
  4. one socket: 0x00A2 bind -> 0x00AF -> 0x004D(IPv4) -> 0x0020 -> 0x0021 -> 0x002D
     exactly the order Android's qcrild used on fd116.
"""
import argparse, random, select, socket, struct, sys, time
sys.path.insert(0, "/root")
import qmi2

CH = "/sys/kernel/debug/mhi/mhi0/channels"
PROF_ID = 0x35          # 53, the id Android's 0x0020 carries in TLV 0x3E
PROF_IDX = 0x27         # 39, index that maps to id 53 in Android's 0x002B replies

NAMES = {0x01: "WDS", 0x03: "NAS"}


def rings(label):
    print("==", label, flush=True)
    for line in open(CH):
        if line.startswith("IP_HW0("):
            print("   ", line.rstrip()[:150], flush=True)


def port_of(servers, svc):
    ps = sorted(p for s, i, n, p in servers if s == svc and n == 3)
    return ps


def lookup(wait=3.0):
    """NEW_LOOKUP with bind fallback.

    qmi2.discover() binds a fixed port 0x100 and silently degrades to an
    unbound socket when that port is still held by a previous process; an
    unbound socket gets no replies at all (kernel drops them), which is why
    the first run printed empty port lists while qrtr-probe.py saw 30+.
    """
    s = socket.socket(socket.AF_QIPCRTR, socket.SOCK_DGRAM)
    for p in (0x100, 0x101, 0x102, 0x200, 0x2ab):
        try:
            s.bind((1, p))
            break
        except OSError:
            continue
    else:
        print("warn: could not bind any local port", flush=True)
    s.settimeout(0.4)
    s.sendto(struct.pack("<5I", 10, 0, 0, 0, 0), (1, 0xFFFFFFFE))
    out, end = [], time.time() + wait
    while time.time() < end:
        try:
            d, _ = s.recvfrom(4096)
        except socket.timeout:
            continue
        if len(d) >= 20 and struct.unpack("<I", d[:4])[0] == 4:
            out.append(struct.unpack("<4I", d[4:20]))
    s.close()
    return out


def req(s, mid, tlvs, timeout=8.0, tag=""):
    txn = random.randint(1, 0xfffe)
    body = b"".join(struct.pack("<BH", t, len(v)) + v for t, v in tlvs)
    pkt = struct.pack("<BHHH", 0x00, txn, mid, len(body)) + body
    print("TX %-8s 0x%04x %s" % (tag, mid, pkt.hex()), flush=True)
    s.send(pkt)
    end = time.time() + timeout
    while time.time() < end:
        r, _, _ = select.select([s], [], [], 0.3)
        if not r:
            continue
        d = s.recv(8192)
        if len(d) < 7:
            continue
        typ, rtxn, rmid, tlen = struct.unpack("<BHHH", d[:7])
        if rtxn != txn:
            continue
        print("RX %-8s 0x%04x %s" % (tag, rmid, d.hex()[:400]), flush=True)
        out, off = [], 7
        while off + 3 <= 7 + tlen:
            t = d[off]
            ln = struct.unpack("<H", d[off + 1:off + 3])[0]
            out.append((t, d[off + 3:off + 3 + ln]))
            off += 3 + ln
        return out
    print("RX %-8s 0x%04x <no response>" % (tag, mid), flush=True)
    return None


def result_of(tlvs):
    for t, v in (tlvs or []):
        if t == 0x02 and len(v) >= 4:
            return struct.unpack("<HH", v[:4])
    return None, None


def show(tlvs, keys=()):
    for t, v in (tlvs or []):
        if t in keys:
            try:
                txt = v.decode("ascii", "replace")
            except Exception:
                txt = ""
            print("      tlv %02x = %s %s" % (t, v.hex(), repr(txt) if txt.isprintable() else ""), flush=True)


ap = argparse.ArgumentParser()
ap.add_argument("--mux", type=int, default=3)
ap.add_argument("--skip-start", action="store_true")
ap.add_argument("--create", action="store_true",
                help="replay Android's 0x0027 (APN 3gwap, profile id 53) first")
a = ap.parse_args()

servers = lookup()
wds_ports, nas_ports = port_of(servers, 0x01), port_of(servers, 0x03)
print("WDS ports:", wds_ports, " NAS ports:", nas_ports, flush=True)
if not wds_ports:
    raise SystemExit("no WDS service")

# ---- 1. sanity: packet statistics on a throwaway socket
s0 = socket.socket(socket.AF_QIPCRTR, socket.SOCK_DGRAM)
s0.connect((3, wds_ports[0]))
r = req(s0, 0x0022, [], tag="stats")
res, err = result_of(r)
print("0x0022 result=%s error=%s" % (res, "0x%04x" % err if err else "-"), flush=True)
s0.close()

# ---- 2. profile table: is id 53 (APN 3GWAP) still there
s1 = socket.socket(socket.AF_QIPCRTR, socket.SOCK_DGRAM)
s1.connect((3, wds_ports[0]))
r = req(s1, 0x002B, [(0x01, struct.pack("<H", PROF_IDX))], tag="profile")
res, err = result_of(r)
print("0x002B idx=%d result=%s error=%s" % (PROF_IDX, res, "0x%04x" % err if err else "-"), flush=True)
show(r, keys=(0xDD, 0x14, 0x11, 0x10))
s1.close()

# ---- 3. registration
if nas_ports:
    s2 = socket.socket(socket.AF_QIPCRTR, socket.SOCK_DGRAM)
    s2.connect((3, nas_ports[0]))
    r = req(s2, 0x0024, [], tag="serving")
    res, err = result_of(r)
    print("0x0024 serving result=%s error=%s" % (res, "0x%04x" % err if err else "-"), flush=True)
    show(r, keys=(0x01, 0x0C, 0x0D, 0x0E, 0x11, 0x12, 0x13, 0x14, 0x15, 0x16, 0x17, 0x18, 0x19))
    s2.close()

if a.skip_start:
    raise SystemExit(0)

# ---- 3b. profile create, byte-for-byte from Android's 0x0027 (M298 capture)
if a.create:
    s3 = socket.socket(socket.AF_QIPCRTR, socket.SOCK_DGRAM)
    s3.connect((3, wds_ports[0]))
    create_tlvs = [
        (0x01, bytes([0x01])),                      # profile type = 3GPP
        (0x8F, bytes([0x00])),
        (0x9A, bytes([0x00])),
        (0xA1, b"3gwap"),                           # APN name
        (0xA2, bytes([0x00])),
        (0xAD, bytes([0x00])),
        (0xDD, struct.pack("<Q", PROF_ID)),         # profile id 53
    ]
    r = req(s3, 0x0027, create_tlvs, tag="create")
    res, err = result_of(r)
    print("0x0027 create id=%d result=%s error=%s"
          % (PROF_ID, res, "0x%04x" % err if err else "-"), flush=True)
    r = req(s3, 0x002B, [(0x01, struct.pack("<H", PROF_IDX))], tag="verify")
    res, err = result_of(r)
    print("0x002B idx=%d result=%s error=%s"
          % (PROF_IDX, res, "0x%04x" % err if err else "-"), flush=True)
    show(r, keys=(0xDD, 0x14, 0x11, 0x10))
    s3.close()

# ---- 4. Android fd116 order, one socket
rings("before")
s = socket.socket(socket.AF_QIPCRTR, socket.SOCK_DGRAM)
s.connect((3, wds_ports[0]))
print("one socket -> node 3 port %d" % wds_ports[0], flush=True)

r = req(s, 0x00A2, [(0x10, struct.pack("<II", 3, 4)), (0x11, bytes([a.mux]))], tag="bind")
res, err = result_of(r)
print("0x00A2 mux %d result=%s error=%s" % (a.mux, res, "0x%04x" % err if err else "-"), flush=True)

r = req(s, 0x00AF, [(0x01, struct.pack("<I", 1))], tag="00af")
res, err = result_of(r)
print("0x00AF result=%s error=%s" % (res, "0x%04x" % err if err else "-"), flush=True)

r = req(s, 0x004D, [(0x01, bytes([0x04]))], tag="fmt4")
res, err = result_of(r)
print("0x004D(04) result=%s error=%s" % (res, "0x%04x" % err if err else "-"), flush=True)

start_tlvs = [
    (0x16, bytes([0x00])),
    (0x19, bytes([0x04])),
    (0x35, bytes([0x01])),
    (0x39, bytes([0x00])),
    (0x3D, bytes([0x01])),
    (0x3E, struct.pack("<Q", PROF_ID)),
]
r = req(s, 0x0020, start_tlvs, tag="start")
res, err = result_of(r)
print("0x0020 result=%s error=%s" % (res, "0x%04x" % err if err else "-"), flush=True)
handle = None
for t, v in (r or []):
    if t == 0x01 and len(v) == 4:
        handle = v
print("handle:", handle.hex() if handle else None, flush=True)
if res != 0 or handle is None:
    print("START_FAILED", flush=True)
    raise SystemExit(2)

r = req(s, 0x0021, [(0x01, handle)], tag="iface")
res, err = result_of(r)
print("0x0021 result=%s error=%s" % (res, "0x%04x" % err if err else "-"), flush=True)

r = req(s, 0x002D, [(0x10, bytes.fromhex("10820000"))], tag="002d")
res, err = result_of(r)
print("0x002D result=%s error=%s" % (res, "0x%04x" % err if err else "-"), flush=True)

time.sleep(2)
rings("after")
print("READY_FOR_DATA", flush=True)
