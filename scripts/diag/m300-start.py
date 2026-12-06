#!/usr/bin/env python3
"""M300: Android's exact data-call order, then a real UL packet.

Android (qcrild + netmgrd, M298 capture), all on ONE WDS client:

    0x00A2 Bind Mux Data Port   endpoint PCIe(3)/id 4, mux N
    0x00AF (01=1)
    0x004D Set Data Format      01=04 (IPv4)
    0x0020 Start Network        profile id 53 in TLV 0x3E -> packet data handle
    0x002D Get Runtime Settings mask 0x00008210 -> IPv4 addr / mask / family
    0x0021 Start Network Interface  TLV 0x01 = the handle

0x002D has to come *before* 0x0021: after the interface is started the modem
answers 0x000f (out of call), which is what M300's first attempt hit.

Then: put the address on mhi_hwip0 and push one UDP DNS query through the
IP_HW0 UL ring, watching the device's rp.
"""
import argparse, random, select, socket, struct, subprocess, sys, time
sys.path.insert(0, "/root")
import qmi2

CH = "/sys/kernel/debug/mhi/mhi0/channels"
PROF_ID = 0x35
MASK = 0x00008210          # what netmgrd asks for: 0x15 0x16 0x20 0x21 0x2b


def rings(label):
    out = {}
    print("==", label, flush=True)
    for line in open(CH):
        if line.startswith("IP_HW0("):
            print("   ", line.rstrip()[:160], flush=True)
            name = line.split("(")[0] + "(" + line.split("(")[1].split(")")[0] + ")"
            f = dict(kv.split(":", 1) for kv in line.split() if ":" in kv)
            out[name] = {k.strip(): v.strip() for k, v in f.items()}
    return out


def lookup(wait=3.0):
    s = socket.socket(socket.AF_QIPCRTR, socket.SOCK_DGRAM)
    for p in (0x100, 0x101, 0x102, 0x200, 0x2ab):
        try:
            s.bind((1, p)); break
        except OSError:
            continue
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


def req(s, mid, tlvs, timeout=10.0, tag=""):
    txn = random.randint(1, 0xfffe)
    body = b"".join(struct.pack("<BH", t, len(v)) + v for t, v in tlvs)
    pkt = struct.pack("<BHHH", 0x00, txn, mid, len(body)) + body
    print("TX %-7s 0x%04x %s" % (tag, mid, pkt.hex()), flush=True)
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
        print("RX %-7s 0x%04x %s" % (tag, rmid, d.hex()), flush=True)
        out, off = [], 7
        while off + 3 <= 7 + tlen:
            t = d[off]
            ln = struct.unpack("<H", d[off + 1:off + 3])[0]
            out.append((t, d[off + 3:off + 3 + ln]))
            off += 3 + ln
        return out
    print("RX %-7s 0x%04x <no response>" % (tag, mid), flush=True)
    return None


def result_of(tlvs):
    for t, v in (tlvs or []):
        if t == 0x02 and len(v) >= 4:
            return struct.unpack("<HH", v[:4])
    return None, None


def csum(b):
    if len(b) % 2:
        b += b"\0"
    s = sum(struct.unpack("!%dH" % (len(b) // 2), b))
    while s >> 16:
        s = (s & 0xffff) + (s >> 16)
    return (~s) & 0xffff


def dns_query(src, dst, sport=40000, qname=b"www.baidu.com"):
    q = b"".join(bytes([len(p)]) + p for p in qname.split(b".")) + b"\0"
    q += struct.pack("!HH", 1, 1)
    udp = struct.pack("!HHHH", sport, 53, 8 + len(q), 0) + q
    pseudo = socket.inet_aton(src) + socket.inet_aton(dst) + struct.pack("!BBH", 0, 17, len(udp))
    c = csum(pseudo + udp)
    udp = struct.pack("!HHHH", sport, 53, 8 + len(q), c) + q
    ip = struct.pack("!BBHHHBBH4s4s", 0x45, 0, 20 + len(udp), random.randint(1, 0xffff), 0, 64, 17, 0,
                     socket.inet_aton(src), socket.inet_aton(dst))
    ip = ip[:10] + struct.pack("!H", csum(ip)) + ip[12:]
    return ip + udp


ap = argparse.ArgumentParser()
ap.add_argument("--mux", type=int, default=3)
ap.add_argument("--no-call", action="store_true", help="only query runtime settings on the live call")
ap.add_argument("--send", action="store_true", help="send one UL packet after the call is up")
ap.add_argument("--dst", default="223.5.5.5")
a = ap.parse_args()

ports = sorted(p for s, i, n, p in lookup() if s == 0x01 and n == 3)
print("WDS ports:", ports, flush=True)
if not ports:
    raise SystemExit("no WDS service")
port = ports[0]

if a.no_call:
    s = socket.socket(socket.AF_QIPCRTR, socket.SOCK_DGRAM)
    s.connect((3, port))
    r = req(s, 0x002D, [(0x10, struct.pack("<I", MASK))], tag="rt")
    res, err = result_of(r)
    print("0x002D result=%s error=%s" % (res, "0x%04x" % err if err else "-"), flush=True)
    raise SystemExit(0 if res == 0 else 2)

rings("before")
s = socket.socket(socket.AF_QIPCRTR, socket.SOCK_DGRAM)
s.connect((3, port))
print("one socket -> node 3 port %d" % port, flush=True)


def step(mid, tlvs, tag, fatal=True):
    r = req(s, mid, tlvs, tag=tag)
    res, err = result_of(r)
    print("%s 0x%04x result=%s error=%s" % (tag, mid, res, "0x%04x" % err if err else "-"), flush=True)
    if fatal and res != 0:
        print("%s_FAILED" % tag.upper(), flush=True)
        raise SystemExit(3)
    return r


step(0x00A2, [(0x10, struct.pack("<II", 3, 4)), (0x11, bytes([a.mux]))], "bind")
step(0x00AF, [(0x01, struct.pack("<I", 1))], "00af")
step(0x004D, [(0x01, bytes([0x04]))], "fmt4")

r = step(0x0020, [(0x16, bytes([0x00])), (0x19, bytes([0x04])), (0x35, bytes([0x01])),
                  (0x39, bytes([0x00])), (0x3D, bytes([0x01])),
                  (0x3E, struct.pack("<Q", PROF_ID))], "start")
handle = next((v for t, v in (r or []) if t == 0x01 and len(v) == 4), None)
print("handle:", handle.hex() if handle else None, flush=True)
if not handle:
    raise SystemExit(4)

# runtime settings *before* 0x0021
r = req(s, 0x002D, [(0x10, struct.pack("<I", MASK))], tag="rt")
res, err = result_of(r)
print("0x002D result=%s error=%s" % (res, "0x%04x" % err if err else "-"), flush=True)
ip = mask = None
for t, v in (r or []):
    if t == 0x20 and len(v) == 4:
        ip = socket.inet_ntoa(v)
    if t == 0x21 and len(v) == 4:
        mask = socket.inet_ntoa(v)
print("IP=%s mask=%s" % (ip, mask), flush=True)

step(0x0021, [(0x01, handle)], "iface")
time.sleep(1)
rings("after start+iface")

if not a.send or not ip:
    print("READY (no send)" if not a.send else "NO_IP", flush=True)
    raise SystemExit(0)

# ---- UL packet
prefix = sum(bin(int(x)).count("1") for x in mask.split("."))
subprocess.run(["ip", "link", "set", "mhi_hwip0", "up"], check=False)
subprocess.run(["ip", "addr", "flush", "dev", "mhi_hwip0"], check=False)
subprocess.run(["ip", "addr", "add", "%s/%d" % (ip, prefix), "dev", "mhi_hwip0"], check=False)
print(subprocess.run(["ip", "-br", "addr", "show", "mhi_hwip0"], capture_output=True, text=True).stdout.strip(), flush=True)

pkt = dns_query(ip, a.dst)
print("UL packet %d bytes -> %s:53" % (len(pkt), a.dst), flush=True)
print("   " + pkt.hex(), flush=True)
raw = socket.socket(socket.AF_PACKET, socket.SOCK_RAW, socket.htons(0x0800))
raw.bind(("mhi_hwip0", 0))
raw.settimeout(3)
before = rings("before send")
try:
    n = raw.send(pkt)
    print("sent %d" % n, flush=True)
except OSError as e:
    print("send failed: %s" % e, flush=True)
time.sleep(1.5)
after = rings("after send")

b = before.get("IP_HW0(100)", {})
af = after.get("IP_HW0(100)", {})
print("UL rp %s -> %s   wp %s -> %s"
      % (b.get("rp"), af.get("rp"), b.get("wp"), af.get("wp")), flush=True)
print("MOVE" if af.get("rp") != b.get("rp") else "STUCK", flush=True)

for _ in range(6):
    time.sleep(1)
    d = subprocess.run(["dmesg"], capture_output=True, text=True).stdout.splitlines()
    hits = [l for l in d if ("IP_HW0" in l or "mhi_hwip0" in l) and ("data er" in l or "TX" in l or "tx" in l)]
    if hits:
        print("\n".join(hits[-6:]), flush=True)
    if any("chan 101" in l for l in hits):
        print("DL_PACKET_ARRIVED", flush=True)
        break
