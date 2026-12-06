#!/usr/bin/env python3
"""QRTR 端口发现 + 最简 QMI 客户端（modemd 与两个 backend 共用）。

为什么需要它：QRTR 的端口号是模组每次枚举时动态分配的，同一个服务在两次开机
之间可能换号码。2026-12-05 就吃过这个亏——频段锁写死端口 47，模组重枚举之后
那个号码归了别的服务，294 次请求全部失败，而日志里只是一行 FAILED。

    >>> from qrtr import port_of, SVC_NAS
    >>> port_of(SVC_NAS)          # 0 = 还没注册
    47

查表有两条路，按顺序试：
  1. `qrtr-lookup`（libqrtr-glib 的工具，enuma 上有，输出一行一个服务）；
  2. 自己往 ctl 服务发 NEW_LOOKUP（内核要求先 bind 才能收应答，这里做尽力尝试；
     有些内核会拒绝对 AF_QIPCRTR 的 bind，那就只能走第 1 条或配置里的覆盖值）。

配置覆盖：`/etc/sm-modem.device` 里可以写 `WDS_PORT=` / `WDA_PORT=` / `NAS_PORT=`，
用于两种场合：主机没有 qrtr-lookup，或者临时调试要钉住某个端口。

QMI 帧格式（这也是踩过的坑，写在这里省得再试一遍）：QRTR 上走的是裸 QMI，不带
QMUX 头：

    u8 type(0=请求/2=应答/4=指示) | u16 txn | u16 msg_id | u16 tlv_len | TLVs
    TLV: u8 type | u16 len | value

之前给 QMUX（`/dev/wwan0qmi1`）用的那种「01 | len | flags | svc | cid | ...」是
另一条路，两边不能混。
"""
import re
import select
import socket
import struct
import subprocess
import time

NODE = 3                    # SDX55M 在 QRTR 上的节点号
SVC_CTL = 0
SVC_WDS = 1
SVC_DMS = 2
SVC_NAS = 3
SVC_WMS = 11
SVC_WDA = 26

QMI_REQUEST = 0x00
QMI_RESPONSE = 0x02
QMI_INDICATION = 0x04
TLV_RESULT = 0x02

_table_cache = {}           # node -> (expiry, {(svc, inst): port})
TABLE_TTL = 30.0


def _parse_lookup(text, node):
    """`qrtr-lookup` 的行格式：service version instance node port name..."""
    found = {}
    for line in text.splitlines():
        f = line.split()
        if len(f) < 5:
            continue
        try:
            svc, _ver, inst, nd, port = (int(x) for x in f[:5])
        except ValueError:
            continue
        if nd == node:
            found[(svc, inst)] = port
    return found


def _lookup_tool(node):
    try:
        out = subprocess.run(["qrtr-lookup"], capture_output=True, text=True,
                             timeout=5.0).stdout
    except (OSError, subprocess.SubprocessError):
        return {}
    return _parse_lookup(out, node)


def _lookup_ctl(node):
    """自己发 NEW_LOOKUP。内核要求 socket 先 bind，否则应答不会回来。"""
    try:
        s = socket.socket(socket.AF_QIPCRTR, socket.SOCK_DGRAM)
    except (AttributeError, OSError):
        return {}
    found = {}
    try:
        bound = False
        for addr in ((0, 0), (0, 0x8000 + (int(time.time()) & 0x3FFF))):
            try:
                s.bind(addr)
                bound = True
                break
            except OSError:
                continue
        if not bound:
            return {}
        pkt = struct.pack("<IIIII", 5, 0xFFFFFFFF, 0xFFFFFFFF, 0xFFFFFFFF,
                          0xFFFFFFFF)
        s.sendto(pkt, (0xFFFFFFFF, SVC_CTL))
        end = time.time() + 2.0
        while time.time() < end:
            r, _, _ = select.select([s], [], [], 0.2)
            if not r:
                continue
            d = s.recv(8192)
            if len(d) < 20:
                continue
            cmd, svc, inst, nd, port = struct.unpack_from("<IIIII", d, 0)
            if cmd == 3 and nd == node:          # NEW_SERVER
                found[(svc, inst)] = port
    except OSError:
        pass
    finally:
        s.close()
    return found


def _lookup_libqrtr(node):
    """借 qmicli（libqrtr）拿服务表。

    为什么需要这条：lmi 的内核在 qrtr 上做过改动，用户态给广播地址
    （node 0xffffffff, port ctl）发 NEW_LOOKUP 会被拒成 ENOTCONN——connect 到
    广播地址不会进 ESTABLISHED，sendto 又被 CPython 吃掉地址参数，所以自己发
    广播这条路在这台机器上根本走不通（enuma 的内核没这个问题）。libqrtr 走的是
    同一个内核接口，但它能成，说明差别在我们这边的用法；与其去猜，不如直接借它
    的服务表。代价是起一次 qmicli（约 0.2 s），只在缓存过期时做。
    """
    try:
        r = subprocess.run(
            ["qmicli", "-d", "qrtr://%d" % node, "--dms-get-model", "-v"],
            capture_output=True, text=True, timeout=10.0)
    except (OSError, subprocess.SubprocessError):
        return {}
    text = (r.stdout or "") + (r.stderr or "")
    found = {}
    for m in re.finditer(r"added server on (\d+):(\d+) -> service (\d+), "
                         r"version \d+, instance (\d+)", text):
        nd, port, svc, inst = (int(x) for x in m.groups())
        if nd == node:
            found[(svc, inst)] = port
    return found


def table(node=NODE, refresh=False):
    """{(svc, inst): port}，带 30 秒缓存（查表要起进程或发广播，别每轮都做）。"""
    now = time.time()
    hit = _table_cache.get(node)
    if hit and not refresh and hit[0] > now:
        return hit[1]
    found = (_lookup_tool(node) or _lookup_libqrtr(node) or _lookup_ctl(node))
    _table_cache[node] = (now + TABLE_TTL, found)
    return found


def port_of(service, node=NODE, override=None):
    """服务号 -> 端口；0 表示还没注册（模组还在启动）。"""
    if override:
        return int(override)
    t = table(node)
    ports = [p for (svc, _inst), p in sorted(t.items()) if svc == service]
    return ports[0] if ports else 0


def encode(msg_id, tlvs):
    body = b"".join(struct.pack("<BH", t, len(v)) + v for t, v in tlvs)
    return struct.pack("<BHHH", QMI_REQUEST, 0, msg_id, len(body)) + body


def decode_result(tlvs):
    """(result, error)；没有 result TLV 就返回 (None, None)。"""
    for t, v in tlvs or []:
        if t == TLV_RESULT and len(v) >= 4:
            return struct.unpack("<HH", v[:4])
    return None, None


class Qmi:
    """一个服务上的 QMI 客户端。端口在构造时查一次，重连要重新构造。"""

    def __init__(self, service, node=NODE, port=None, timeout=8.0, log=None):
        self.node = node
        self.service = service
        self.port = port or port_of(service, node)
        if not self.port:
            raise RuntimeError("service %d 还没有注册（模组没起来？）" % service)
        self.s = socket.socket(socket.AF_QIPCRTR, socket.SOCK_DGRAM)
        self.s.connect((node, self.port))
        self.s.settimeout(1.0)
        self.timeout = timeout
        self.txn = 0
        self.log = log

    def close(self):
        try:
            self.s.close()
        except OSError:
            pass

    def __enter__(self):
        return self

    def __exit__(self, *_exc):
        self.close()
        return False

    def call(self, msg_id, tlvs=(), timeout=None):
        """发一条请求，返回应答的 TLV 列表；超时返回 None。"""
        self.txn = (self.txn + 1) & 0xFFFF or 1
        body = b"".join(struct.pack("<BH", t, len(v)) + v for t, v in tlvs)
        self.s.send(struct.pack("<BHHH", QMI_REQUEST, self.txn, msg_id,
                                len(body)) + body)
        end = time.time() + (timeout if timeout is not None else self.timeout)
        while time.time() < end:
            r, _, _ = select.select([self.s], [], [], 0.3)
            if not r:
                continue
            d = self.s.recv(8192)
            if len(d) < 7:
                continue
            _typ, rtxn, _mid, tlen = struct.unpack("<BHHH", d[:7])
            if rtxn != self.txn:
                continue
            out, off = [], 7
            while off + 3 <= 7 + tlen:
                t = d[off]
                ln = struct.unpack("<H", d[off + 1:off + 3])[0]
                out.append((t, d[off + 3:off + 3 + ln]))
                off += 3 + ln
            return out
        return None

    def step(self, msg_id, tlvs, tag, timeout=None):
        """call + 解 result；失败返回 None（调用方负责退避）。"""
        rsp = self.call(msg_id, tlvs, timeout)
        if self.log:
            if rsp is None:
                self.log("%-10s 0x%04x 无应答" % (tag, msg_id))
            else:
                res, err = decode_result(rsp)
                self.log("%-10s 0x%04x result=%s error=%s"
                         % (tag, msg_id, res, "0x%04x" % err if err else "-"))
        if rsp is None:
            return None
        res, _err = decode_result(rsp)
        return rsp if res == 0 else None
