#!/usr/bin/env python3
"""Send real DNS queries through the PDN and wait for the answers.

The raw AF_PACKET probes in m300-hold.py only prove that the modem counted our
UL packets; they cannot tell whether the packet ever left the operator.  A UDP
socket bound to the PDN address and pinned to mhi_hwip0 goes through the whole
kernel path (route -> mhi_net -> MHI -> modem) and, more importantly, a reply
can only arrive if the network really answered us.

Usage: dns-udp.py <pdn-ip> <dns-ip> [count]
"""
import random
import socket
import struct
import sys
import time

ip = sys.argv[1]
dns = sys.argv[2]
count = int(sys.argv[3]) if len(sys.argv) > 3 else 6
gap = float(sys.argv[4]) if len(sys.argv) > 4 else 0.3

names = ["www.baidu.com", "www.qq.com", "www.163.com",
         "www.taobao.com", "www.jd.com", "www.aliyun.com",
         "www.bilibili.com", "www.zhihu.com"]


def query(name, tid):
    q = b"".join(bytes([len(p)]) + p.encode() for p in name.split(".")) + b"\0"
    return struct.pack("!HHHHHH", tid, 0x0100, 1, 0, 0, 0) + q + struct.pack("!HH", 1, 1)


s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
s.setsockopt(socket.SOL_SOCKET, socket.SO_BINDTODEVICE, b"mhi_hwip0")
s.bind((ip, 0))
s.settimeout(1.0)
print("bound %s:%d -> %s:53" % (ip, s.getsockname()[1], dns))

sent = {}
for i in range(count):
    tid = random.randint(0, 0xffff)
    nm = names[i % len(names)]
    pkt = query(nm, tid)
    try:
        s.sendto(pkt, (dns, 53))
        sent[tid] = (nm, time.time())
        print("tx %2d %-20s tid=0x%04x %dB" % (i + 1, nm, tid, len(pkt)))
    except OSError as e:
        print("tx %2d %-20s failed: %s" % (i + 1, nm, e))
    time.sleep(gap)

got = 0
deadline = time.time() + 12
while time.time() < deadline and got < len(sent):
    try:
        data, peer = s.recvfrom(2048)
    except socket.timeout:
        continue
    tid = struct.unpack("!H", data[:2])[0]
    nm, t0 = sent.get(tid, ("?", 0))
    ancount = struct.unpack("!H", data[6:8])[0]
    print("rx tid=0x%04x %-20s %dB from %s  ancount=%d  rtt=%.0fms"
          % (tid, nm, len(data), peer[0], ancount, (time.time() - t0) * 1000))
    got += 1

print("RESULT %d/%d answered" % (got, len(sent)))
sys.exit(0 if got else 1)
