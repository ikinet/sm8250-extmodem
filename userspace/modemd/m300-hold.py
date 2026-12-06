#!/usr/bin/env python3
"""M300: hold a live WDS call open and keep pushing UL packets through IP_HW0.

Why a holder: the call lives on the QMI *client*, so the socket has to stay
open.  Every earlier "start the call, exit, then poke the rings" attempt had
already lost the call by the time the packet was sent.

Sequence is Android's, in Android's order (M298 capture + M300 probe):
    bind -> 0x00AF -> 0x004D(04) -> 0x0020 -> 0x002D -> 0x0021
0x002D (Get Runtime Settings) must come before 0x0021 or the modem answers
0x000f (out of call).

Address bytes come back little-endian: TLV 0x20 = 6e 9b e0 0a means
10.224.155.110, not 110.155.224.10.

M394/M400 correction: TLV 0x20 is the **gateway** and TLV 0x1E is our PDP
address.  The old code read 0x20 because the default requested-settings mask
(0x8210) never asks for 0x1E, so the firmware simply omits it.  With the full
mask (0xffffffff) 0x1E comes back as e.g. 2b 05 a0 0a = 10.160.5.43 while
0x20 = 10.160.5.44.  Assigning the gateway address to the host made every
packet spoof the gateway's source: the carrier dropped them silently, no DL
ever arrived, and the WDS call was released ~40 s later.  AT+CGPADDR is only
a fallback -- its response can lag one command behind.
"""
import argparse, os, random, select, signal, socket, struct, subprocess, sys, time
sys.path.insert(0, "/root")
import qmi2

MHI_CTRL = os.environ.get("SM_MHI_CTRL", "mhi0")
CH = "/sys/kernel/debug/mhi/%s/channels" % MHI_CTRL
PROF_ID = 0x35   # overridden by --profile
MASK = 0xffffffff   # 0x002D requested-settings bitmask: TLV 0x1E (our
                    # address) only comes back when its bit is requested (m400)
IFACE = os.environ.get("SM_MODEM_IFACE", "mhi_hwip0")


def rings():
    out = {}
    for line in open(CH):
        if line.startswith("IP_HW0("):
            idx = line.split("(")[1].split(")")[0]
            d = {}
            for tok in line.split():
                if tok.endswith(":") and tok != "state:":
                    continue
            # rp/wp/base are the ones that matter; keep it simple and positional
            out[idx] = line.rstrip()
    return out


def ptrs(line):
    d = {}
    for tok in line.replace(":", ": ").split():
        pass
    import re
    for k in ("base", "rp", "wp", "db"):
        m = re.search(r"\b%s: (0x[0-9a-fx]+)" % k, line)
        if m:
            d[k] = m.group(1)
    return d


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
    print("TX %-6s 0x%04x %s" % (tag, mid, pkt.hex()), flush=True)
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
        if typ != 0x02:
            # Asynchronous indication (type 0x04).  Log it: the WDS call-status
            # indication carries the call end reason we need for the ~110 s
            # release (m396 showed a periodic DFC_QUERY does not prevent it).
            say("IND 0x%04x %s" % (rmid, d.hex()))
            continue
        if rtxn != txn:
            continue
        print("RX %-6s 0x%04x %s" % (tag, rmid, d.hex()), flush=True)
        out, off = [], 7
        while off + 3 <= 7 + tlen:
            t = d[off]
            ln = struct.unpack("<H", d[off + 1:off + 3])[0]
            out.append((t, d[off + 3:off + 3 + ln]))
            off += 3 + ln
        return out
    print("RX %-6s 0x%04x <no response>" % (tag, mid), flush=True)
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


def dns_query(src, dst, sport, qname=b"www.baidu.com"):
    q = b"".join(bytes([len(p)]) + p for p in qname.split(b".")) + b"\0"
    q += struct.pack("!HH", 1, 1)
    ln = 8 + len(q)
    udp = struct.pack("!HHHH", sport, 53, ln, 0) + q
    pseudo = socket.inet_aton(src) + socket.inet_aton(dst) + struct.pack("!BBH", 0, 17, ln)
    udp = struct.pack("!HHHH", sport, 53, ln, csum(pseudo + udp)) + q
    ip = struct.pack("!BBHHHBBH4s4s", 0x45, 0, 20 + len(udp), random.randint(1, 0xffff), 0, 64, 17, 0,
                     socket.inet_aton(src), socket.inet_aton(dst))
    ip = ip[:10] + struct.pack("!H", csum(ip)) + ip[12:]
    return ip + udp


def icmp_echo(src, dst, seq, ident=0x4d30):
    body = struct.pack("!BBHHH", 8, 0, 0, ident, seq) + b"m300-ul-probe"
    body = body[:2] + struct.pack("!H", csum(body)) + body[4:]
    ip = struct.pack("!BBHHHBBH4s4s", 0x45, 0, 20 + len(body), random.randint(1, 0xffff), 0, 64, 1, 0,
                     socket.inet_aton(src), socket.inet_aton(dst))
    ip = ip[:10] + struct.pack("!H", csum(ip)) + ip[12:]
    return ip + body


def gw_of(ip, mask):
    a = struct.unpack("!I", socket.inet_aton(ip))[0]
    m = struct.unpack("!I", socket.inet_aton(mask))[0]
    return socket.inet_ntoa(struct.pack("!I", (a & m) + 1))


ap = argparse.ArgumentParser()
ap.add_argument("--mux", type=int, default=3)
ap.add_argument("--secs", type=float, default=600)
ap.add_argument("--interval", type=float, default=5)
ap.add_argument("--dst", default="")
ap.add_argument("--frame", default="both", choices=("bare", "qmap", "both"),
                help="bare IP, QMAP-framed (mux id in a 4-byte rmnet header), or both")
ap.add_argument("--rmnet", action="store_true",
                help="stack rmnet0 (mux_id N) on mhi_hwip0 and send through it, "
                     "so the kernel builds the QMAP header instead of us")
ap.add_argument("--no-bind", action="store_true",
                help="skip 0x00A2/0x00AF entirely: the upstream mhi_net flow, bare IP, no mux")
ap.add_argument("--rt-mask", type=lambda x: int(x, 0), default=MASK,
                help="0x002D requested-settings bitmask")
ap.add_argument("--profile", type=lambda x: int(x, 0), default=None,
                help="3GPP profile id for 0x0020 TLV 0x3e (default 53; "
                     "1 = 3GNET, 2 = 3GWAP)")
ap.add_argument("--apn", default="",
                help="also put TLV 0x14 (APN name) in 0x0020, as qmicli does")
ap.add_argument("--sweep", action="store_true",
                help="with the call up, probe WDS 0x0020..0x0055 for a message that "
                     "reports per-call byte counters (did the modem forward our UL?)")
ap.add_argument("--client-type", type=lambda x: int(x, 0), default=1,
                help="TLV 0x13 of 0x00A2: 1 = tethered (libqmi's default), 2 = non-tethered")
ap.add_argument("--no-client-type", action="store_true",
                help="omit TLV 0x13 (the old, bind-but-no-data-port behaviour)")
ap.add_argument("--bind-tlvs", default="old", choices=("new", "old", "both"),
                help="0x00A2 TLV numbers: new = 0x01 binding + 0x02 mux (libqmi), "
                     "old = 0x10/0x11 (client_type/flow_control - a no-op)")
ap.add_argument("--ep", default="3,4",
                help="bind endpoint as ep_type,ep_id (Android's rmnet_mhi0 is 3,4)")
ap.add_argument("--fmt-llp", default="",
                help="comma list of TLV 0x10 values to send as 0x002A Set Data Format "
                     "before 0x0020; Android sends '0,1' (M341)")
ap.add_argument("--no-send", action="store_true")
ap.add_argument("--idle", action="store_true",
                help="keep the call up and poll the counters, but send no probes "
                     "(use with --no-stop; an external tool drives the traffic)")
ap.add_argument("--exit-on-release", action="store_true",
                help="exit with status 3 when the WDS call is released "
                     "(0x0024 -> OutOfCall), so a supervisor can rebuild it)")
ap.add_argument("--no-stop", action="store_true",
                help="do not send 0x0021 (Stop Network Interface) after the call is up")
ap.add_argument("--rebind", action="store_true",
                help="re-send 0x00A2 after the call is up (Android binds after "
                     "start; we bind before it because 0x0020 needs a mux)")
ap.add_argument("--no-defprof", action="store_true",
                help="(历史参数，已无作用：0x0029 是 Delete Profile，M362 起不再发送)")
ap.add_argument("--defprof", action="store_true",
                help="send 0x004A Set Default Profile Number {type=1,family=0,index=0x67}")
ap.add_argument("--log", default="")
a = ap.parse_args()
if a.profile is not None:
    PROF_ID = a.profile

LOG = open(a.log, "a", buffering=1) if a.log else sys.stdout


def say(*x):
    print(*x, file=LOG, flush=True)


# 2026-11-29: 系统装了 python3-abrt，它把 sys.excepthook 换成了「只往 ABRT 守护
# 进程发消息」的版本。ABRT 没在跑时 traceback 就彻底丢了——holder 崩溃那次
# /run/lmi-modem/holder.out 里只有一行 "detected unhandled Python exception"，
# 什么也查不到。自己接管 excepthook，保证下次崩溃有完整栈。
def _excepthook(t, v, tb):
    import traceback
    text = "".join(traceback.format_exception(t, v, tb))
    say("EXCEPTION:\n" + text)
    print(text, file=sys.stderr, flush=True)


sys.excepthook = _excepthook


# 2026-11-29: 模组刚注册完 / 刚从 CFUN 循环里出来时 QRTR 的服务表会短暂为空，
# 一次 lookup 拿不到 WDS 就退出去会被 modemd 当成 "call setup failed" 重来一遍。
# 给 10 s 重试窗口，真正没有 WDS 服务时才报错。
ports = []
for _ in range(10):
    ports = sorted(p for s, i, n, p in lookup() if s == 0x01 and n == 3)
    if ports:
        break
    time.sleep(1)
if not ports:
    say("no WDS service")
    raise SystemExit(1)
port = ports[0]
say("WDS port %d  start %s" % (port, time.strftime("%H:%M:%S")))

s = socket.socket(socket.AF_QIPCRTR, socket.SOCK_DGRAM)
s.connect((3, port))


def step(mid, tlvs, tag):
    r = req(s, mid, tlvs, tag=tag)
    res, err = result_of(r)
    say("%s 0x%04x result=%s error=%s" % (tag, mid, res, "0x%04x" % err if err else "-"))
    if res != 0:
        raise SystemExit("%s failed" % tag)
    return r


def bind_tlvs(ep_type, ep_id, mux):
    """WDS 0x00A2 Bind Mux Data Port.

    The binding is TLV 0x01 (endpoint_type, interface_number) and the mux id is
    TLV 0x02.  0x10/0x11 are client_type and flow_control, so the earlier code
    put the binding in the wrong TLVs and the modem answered success while
    learning nothing - which is exactly how a bind that never happened looks.
    """
    # TLV 0x13 "Client Type" = 1 (tethered) is what libqmi's
    # --wds-bind-mux-data-port sends and what we were missing: qmicli's
    # translated dump of 0x00A2 shows 0x13=01:00:00:00, 0x11=mux, 0x10=(3, iface)
    # with 3 translated as "pcie".  Without it the modem accepts the binding but
    # still has no data port to route our packets to.
    ct = [] if a.no_client_type else [(0x13, struct.pack("<I", a.client_type))]
    if a.bind_tlvs == "old":
        return ct + [(0x10, struct.pack("<II", ep_type, ep_id)), (0x11, bytes([mux]))]
    if a.bind_tlvs == "both":
        return ct + [(0x01, struct.pack("<II", ep_type, ep_id)), (0x02, bytes([mux])),
                     (0x10, struct.pack("<II", ep_type, ep_id)), (0x11, bytes([mux]))]
    return ct + [(0x01, struct.pack("<II", ep_type, ep_id)), (0x02, bytes([mux]))]


if not a.no_bind:
    ep_type, ep_id = (int(x) for x in a.ep.split(","))
    step(0x00A2, bind_tlvs(ep_type, ep_id, a.mux), "bind")
    step(0x00AF, [(0x01, struct.pack("<I", 1))], "00af")
step(0x004D, [(0x01, bytes([0x04]))], "fmt4")
# 0x004A Set Default Profile Number（M362 修正）。
# 旧代码发的是 0x0029 —— libqmi 的 qmi-service-wds.json 里 0x0029 是
# **Delete Profile**，不是 Set Default Profile：那一步实际是在删 profile 0x67，
# 只是模组回了 0x0051 拒绝，才没删成。真正要发的 0x004A 入参是
# TLV 0x01 = {type:u8, family:u8, index:u8} 三字节。
# 默认不发（Android 那条 {0x01,0x67} 只有两字节，对不上三字节结构，存疑）。
if a.defprof:
    step(0x004A, [(0x01, bytes([0x01, 0x00, 0x67]))], "defprof")
# 0x002A 在 libqmi 里是 **Get Profile List**（M362 核对），发它等于查一次列表，
# 不会设置任何东西 —— M341 记的「0x002A Set Data Format」是服务/消息号记错了：
# 真正的 Set Data Format 在 **WDA 服务（0x1A）0x0020**，TLV 0x11=LLP(2=raw-ip)、
# 0x12/0x13=聚合协议(9=QMAPv5)、0x17={ep_type,iface}。但实测这块模组的 WDA
# 服务在 QRTR 上**完全不应答**（0x001E/0x0021/0x0020 全部 no response），
# 所以这里保留原样（默认不发），只当作一个历史探针。
for _v in [x for x in a.fmt_llp.split(",") if x != ""]:
    step(0x002A, [(0x10, bytes([int(_v, 0)]))], "setfmt%s" % _v)
# M377: 0x31 is the real "Profile Index 3GPP" (libqmi: guint8).  The 0x3E
# u64 that Android's netmgrd sends on its own 0xFFF2 message is not a Start
# Network TLV at all, so until now the call ran with an implicit profile built
# from the inline APN and never picked up the SIM profile's attributes.
start_tlvs = [(0x16, bytes([0x00])), (0x19, bytes([0x04])), (0x35, bytes([0x01])),
              (0x39, bytes([0x00])), (0x3D, bytes([0x01])),
              (0x31, bytes([PROF_ID & 0xFF])),
              (0x3E, struct.pack("<Q", PROF_ID))]
if a.apn:
    start_tlvs.insert(0, (0x14, a.apn.encode()))
r = step(0x0020, start_tlvs, "start")
handle = next((v for t, v in (r or []) if t == 0x01 and len(v) == 4), None)
say("handle %s" % (handle.hex() if handle else None))
if not handle:
    raise SystemExit("no handle")

# M397: ask for call-status indications before the call can die, so the
# Packet Service Status indication (0x0022) tells us *why* the modem releases
# the call at ~110 s.  TLV 0x01 = Report Call Status.
try:
    ri = req(s, 0x0003, [(0x01, bytes([0x01]))], tag="indreg")
    say("0x0003 result=%s" % (result_of(ri)[0],))
except Exception as e:
    say("0x0003 failed: %s" % e)

r = req(s, 0x002D, [(0x10, struct.pack("<I", a.rt_mask))], tag="rt")
res, err = result_of(r)
say("0x002D result=%s error=%s" % (res, "0x%04x" % err if err else "-"))
for t, v in (r or []):
    if t != 0x02:
        say("   rt tlv 0x%02x len=%d %s" % (t, len(v), v.hex()))
ip = mask = gw = None
dns = []
for t, v in (r or []):
    if t == 0x1E and len(v) == 4:
        ip = socket.inet_ntoa(v[::-1])        # UE address, when present
    if t == 0x20 and len(v) == 4:
        gw = socket.inet_ntoa(v[::-1])        # gateway (m394: not our address)
    if t == 0x21 and len(v) == 4:
        mask = socket.inet_ntoa(v[::-1])
    if t in (0x15, 0x16) and len(v) == 4:
        dns.append(socket.inet_ntoa(v[::-1]))
r2 = req(s, 0x0022, [], tag="cur")
res2, err2 = result_of(r2)
say("0x0022 result=%s error=%s" % (res2, "0x%04x" % err2 if err2 else "-"))
for t, v in (r2 or []):
    if t != 0x02:
        say("   cur tlv 0x%02x len=%d %s" % (t, len(v), v.hex()))
atip = None
if ip is None:
    # Fallback only: AT+CGPADDR answers can lag one command behind.
    for attempt in range(3):
        try:
            import re as _re
            out = subprocess.run(["python3", "/root/at_one.py", "/dev/wwan0at0",
                                  "AT+CGPADDR", "8"], capture_output=True, text=True,
                                 timeout=25).stdout
            m = _re.search(r"\+CGPADDR: 1,(\d+\.\d+\.\d+\.\d+)", out)
            if m:
                atip = m.group(1)
                break
            say("AT+CGPADDR attempt %d: no match" % (attempt + 1))
        except Exception as e:
            say("AT+CGPADDR attempt %d failed: %s" % (attempt + 1, e))
        time.sleep(3)
    say("AT+CGPADDR %s" % atip)
if ip is None and atip:
    ip = atip
elif ip is None and gw:
    # Fallback: /30 has exactly two usable hosts, the gateway and us.
    head, tail = gw.rsplit(".", 1)
    last = int(tail)
    net = last & 0xfc
    ip = "%s.%d" % (head, net + 2 if last == net + 1 else net + 1)
say("IP %s gw %s mask %s dns %s" % (ip, gw, mask, dns))
if not ip:
    raise SystemExit("no ip in runtime settings")

# 0x0021 is WDS **Stop** Network Interface (libqmi: --wds-stop-network=<handle>),
# not "bring the interface up".  Sending it here tore the call down the moment
# we had an IP, which is why Get Packet Statistics answered OutOfCall and why
# nothing ever came back on the DL ring.  Keep it available for teardown only.
if not a.no_stop:
    step(0x0021, [(0x01, handle)], "stop")

prefix = sum(bin(int(x)).count("1") for x in (mask or "255.255.255.252").split("."))
subprocess.run(["ip", "link", "set", IFACE, "up"], check=False)
if a.rmnet:
    # rmnet on top of mhi_hwip0: the kernel adds the QMAP header with this mux
    # id, which is what Android's rmnet_data* devices do.  mhi_hwip0 itself must
    # stay up but addressless.
    subprocess.run(["ip", "addr", "flush", "dev", IFACE], check=False)
    subprocess.run(["ip", "link", "del", "rmnet0"], check=False)
    r = subprocess.run(["ip", "link", "add", "link", IFACE, "name", "rmnet0",
                        "type", "rmnet", "mux_id", str(a.mux)],
                       capture_output=True, text=True)
    say("rmnet add: rc=%d %s%s" % (r.returncode, r.stdout.strip(), r.stderr.strip()))
    subprocess.run(["ip", "addr", "flush", "dev", "rmnet0"], check=False)
    subprocess.run(["ip", "addr", "add", "%s/%d" % (ip, prefix), "dev", "rmnet0"], check=False)
    subprocess.run(["ip", "link", "set", "rmnet0", "up"], check=False)
    say(subprocess.run(["ip", "-br", "addr"], capture_output=True, text=True).stdout.strip())
else:
    subprocess.run(["ip", "addr", "flush", "dev", IFACE], check=False)
    subprocess.run(["ip", "addr", "add", "%s/%d" % (ip, prefix), "dev", IFACE], check=False)
    say(subprocess.run(["ip", "-br", "addr", "show", IFACE], capture_output=True, text=True).stdout.strip())
say("CALL_UP %s/%d  %s" % (ip, prefix, time.strftime("%H:%M:%S")))

if a.rebind:
    # Android's order is start -> iface -> bind (M298/M280), ours is bind first
    # because 0x0020 refuses to start without one.  Re-binding now that the
    # call exists is the one ordering the modem has not seen from us.
    ep_type, ep_id = (int(x) for x in a.ep.split(","))
    step(0x00A2, bind_tlvs(ep_type, ep_id, a.mux),
         "rebind")

if a.sweep:
    for mid in list(range(0x0022, 0x0036)) + list(range(0x0040, 0x0056)):
        r = req(s, mid, [], timeout=4.0, tag="sweep")
        res, err = result_of(r)
        if r is None:
            continue
        tl = " ".join("%02x=%s" % (t, v.hex()[:40]) for t, v in r if t != 0x02)
        say("  0x%04x result=%s %s" % (mid, res, tl))
    raise SystemExit(0)

if a.no_send:
    while True:
        time.sleep(30)
        req(s, 0x0022, [], tag="stats")

def dl_events():
    """Count real DL events on ring 8.

    chan_ctxt->rp is not maintained by the device for these channels, so the
    debugfs rp stays at base even when packets flow (M300: UL looked stuck for
    the same reason).  The completion events in dmesg are the ground truth.
    """
    try:
        out = subprocess.run(["dmesg"], capture_output=True, text=True).stdout
        return out.count("data er8 event")
    except Exception:
        return -1


if a.rmnet:
    udp = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    udp.setsockopt(socket.SOL_SOCKET, 25, b"rmnet0")   # SO_BINDTODEVICE
    udp.settimeout(2)
else:
    raw = socket.socket(socket.AF_PACKET, socket.SOCK_RAW, socket.htons(0x0800))
    raw.bind((IFACE, 0))
    raw.settimeout(2)

r0 = ptrs(rings().get("100", ""))
d0 = ptrs(rings().get("101", ""))
dl0 = dl_events()
say("ring100 %s" % r0)
say("ring101 %s  er8 events %d" % (d0, dl0))

end = time.time() + a.secs
n = 0
gw = gw_of(ip, mask or "255.255.255.252")
# The PDN's own DNS server is the only target guaranteed to answer: an ICMP
# echo to the /30 gateway is routinely dropped by the carrier.
dns1 = dns[0] if dns else "223.5.5.5"
probes = [("icmp", gw), ("dns", dns1), ("dns", "223.5.5.5")]
if a.dst:
    probes = [("icmp", a.dst)] + probes
frames = ("bare", "qmap") if a.frame == "both" else (a.frame,)
say("gateway %s  probes %s  frames %s" % (gw, probes, frames))
while time.time() < end:
    n += 1
    proto, tgt = probes[(n - 1) % len(probes)]
    fr = frames[(n - 1) % len(frames)]
    if a.idle:
        # Keep the call up and the counters readable while an external tool
        # drives the traffic: that is the only way to attribute a change in
        # rx_pkts_drop to a known number of packets.
        fr = "idle"
        sent = 0
    elif a.rmnet:
        # kernel builds IP+UDP, rmnet0 prepends the QMAP header for this mux
        q = b"".join(bytes([len(p)]) + p for p in b"www.baidu.com".split(b".")) + b"\0"
        q += struct.pack("!HH", 1, 1)
        payload = struct.pack("!HHHH", 40000 + n % 1000, 53, 8 + len(q), 0) + q
        try:
            udp.sendto(payload, (tgt if proto == "dns" else dns1, 53))
            sent = len(payload) + 28
        except OSError as e:
            say("send %d failed: %s" % (n, e))
            time.sleep(a.interval)
            continue
        fr = "rmnet"
    else:
        pkt = dns_query(ip, tgt, 40000 + n % 1000) if proto == "dns" else icmp_echo(ip, tgt, n)
        if fr == "qmap":
            # QMAPv5, as captured off Android's rmnet_mhi0 in M338:
            #   [0x40][mux][pkt_len BE][0x04][0x00][0x00][0x00] + IP
            # 0x40 = next_hdr, 0x04>>1 = RMNET_MAP_HEADER_TYPE_CSUM_OFFLOAD.
            # hdr[5] is csum_valid_required and must stay 0 unless the stack
            # marked the skb CHECKSUM_PARTIAL -- M369 showed the modem drops
            # every frame that has it set (and can even ERRFATAL on raw-ip).
            pkt = (bytes([0x40, a.mux & 0xff]) + struct.pack("!H", len(pkt)) +
                   bytes([0x04, 0x00, 0x00, 0x00]) + pkt)
        try:
            raw.send(pkt)
            sent = len(pkt)
        except OSError as e:
            say("send %d failed: %s" % (n, e))
            time.sleep(a.interval)
            continue
    time.sleep(0.4)
    rr = rings()
    u = ptrs(rr.get("100", ""))
    d = ptrs(rr.get("101", ""))
    nd = dl_events()
    say("tx#%d %s %s->%s %dB  ul wp %s | dl rp %s wp %s | er8 %d"
        % (n, fr, proto, tgt, sent, u.get("wp"), d.get("rp"), d.get("wp"), nd))
    try:
        rxp = int(open("/sys/class/net/%s/statistics/rx_packets" % IFACE).read())
        txp = int(open("/sys/class/net/%s/statistics/tx_packets" % IFACE).read())
    except OSError:
        rxp = txp = -1
    say("   netdev %s rx_packets=%d tx_packets=%d" % (IFACE, rxp, txp))
    if nd > dl0:
        say("DL_PACKET_ARRIVED (er8 %d -> %d)" % (dl0, nd))
        dl0 = nd
    if a.idle or n % 4 == 0:
        # Same client as the call: packet statistics are per-call, so this is
        # the only place that can tell whether the modem forwarded our UL.
        # 0x0024 is Get Packet Statistics (0x0022 only reports service status,
        # which is why every earlier "stats" probe came back with just 01=01).
        # The mask TLV is 0x01, not 0x10 - libqmi's translated dump of
        # --wds-get-packet-statistics shows type "Mask" (0x01), value 0x3ff.
        # With 0x10 the firmware answers MISSING_ARG (0x0011), which is what
        # every earlier attempt hit.
        for m in (0x000003ff, 0xffffffff):
            rr2 = req(s, 0x0024, [(0x01, struct.pack("<I", m))], tag="pktstats")
            res2, err2 = result_of(rr2)
            # TLV ids straight from libqmi's qmi-service-wds.json (0x0024).
            # The old table was shifted by three and mislabelled the two
            # u64 "Last Call * Bytes Ok" counters (0x1b/0x1c) as packet
            # counters, which is how 228 bytes of uplink turned into
            # "tx_pkts_ok=228" in every previous round.
            names = {0x10: "tx_pkts_ok", 0x11: "rx_pkts_ok",
                     0x12: "tx_pkts_err", 0x13: "rx_pkts_err",
                     0x14: "tx_ovf", 0x15: "rx_ovf",
                     0x19: "tx_bytes_ok", 0x1a: "rx_bytes_ok",
                     0x1b: "last_tx_bytes", 0x1c: "last_rx_bytes",
                     0x1d: "tx_pkts_drop", 0x1e: "rx_pkts_drop"}
            u64_ids = {0x19, 0x1a, 0x1b, 0x1c}
            pretty = []
            for t, v in (rr2 or []):
                if t == 0x02:
                    continue
                if t in u64_ids and len(v) == 8:
                    pretty.append("%s=%d" % (names[t],
                                             struct.unpack("<Q", v)[0]))
                elif len(v) % 4 == 0:
                    pretty.append("%s=%s" % (names.get(t, "0x%02x" % t),
                                             struct.unpack("<%dI" % (len(v) // 4),
                                                           v[:len(v) // 4 * 4])))
            say("   stats mask 0x%08x result=%s %s" % (m, res2, " ".join(pretty)))
            if res2 == 0:
                break
            # OutOfCall: the modem dropped the call object (CM released it or
            # the network deactivated the PDN).  A supervisor wants a process
            # exit here, not a log regex.
            if res2 == 1 and a.exit_on_release:
                say("CALL_DOWN")
                sys.exit(3)
    time.sleep(max(0, a.interval - 0.4))
