#!/usr/bin/env python3
"""数据面的两个后端：m300（lmi 现状）与 native（enuma 现状，进程内 QMI）。

一个 daemon 两种建链方式，其余（状态机、注册门闸、看护、恢复梯度、控制口、
频段锁）全在 lmi-modemd 里共用。选哪个由 `/etc/sm-modem.device` 的
`DATA_BACKEND` 决定，默认 m300。

为什么留两套而不是只留一套：lmi 那条路径里 `m300-hold.py` 除了持有 WDS 呼叫，
还会直接往 `IP_HW0` 环里推包（`/sys/kernel/debug/mhi/…/channels`），那是早期
`mhi_net` 上行不通时的兜底。删不删要靠实测，所以在跑够 A/B 之前，m300 原样保留。

接口只有四个动作：
    prepare()  -> bool      端点格式（必须在没有承载时做，切换格式会让模组 assert）
    open()     -> Bearer    建链，失败抛 RuntimeError
    alive()    -> bool      承载还在吗
    close()                 撤链（把 handle 还给模组）
"""
import socket
import struct
import subprocess
import time

from qrtr import Qmi, SVC_WDA, SVC_WDS, decode_result


class Bearer:
    """一次成功的建链结果。ip/prefix 是主机侧要配的地址，gw 是模组的网关。"""

    __slots__ = ("ip", "gw", "prefix", "mtu", "dns")

    def __init__(self, ip, gw, prefix, mtu=None, dns=None):
        self.ip = ip
        self.gw = gw
        self.prefix = prefix
        self.mtu = mtu
        self.dns = list(dns or [])

    def __str__(self):
        return "%s/%s gw %s mtu %s dns %s" % (self.ip, self.prefix, self.gw,
                                              self.mtu, " ".join(self.dns))


class Backend:
    name = "base"

    def prepare(self):
        return True

    def reconfigure(self, **kw):
        """配置改了（APN/mux 之类）：后端下次 open() 用新值。"""
        return None

    def registered(self):
        """注册状态；None = 这个后端不判断（交给 daemon 的 AT 路径）。"""
        return None

    def has_call(self):
        return False

    def open(self):
        raise NotImplementedError

    def alive(self):
        return False

    def wedged(self):
        return False

    def close(self):
        pass


class M300Backend(Backend):
    """包装 lmi 现有路径：holder 子进程 + 日志解析 + QMAP/rmnet_ctl 端点设置。

    所有实现仍然在 lmi-modemd 里（`*_m300` 那几个方法），这里只是把它套进同一个
    接口，行为一点没改。等 native 在 lmi 上跑够 A/B 之后，这一层可以整块删掉。
    """

    name = "m300"

    def __init__(self, host):
        self.host = host

    def prepare(self):
        return self.host.apply_format_m300()

    def has_call(self):
        return self.host.holder is not None

    def open(self):
        return self.host.start_call_m300()

    def alive(self):
        h = self.host.holder
        return h is not None and h.poll() is None

    def close(self):
        self.host.stop_holder_m300()


class NativeBackend(Backend):
    """进程内建链：QMI 在 WDS 服务上直接开承载，U 面走内核 mhi_net + QMAPv5。

    与 m300 的差别是这里没有子进程、没有 rmnet_ctl、没有日志解析：IP 从
    0x002D 的 TLV 0x1E 拿（不是 0x20，0x20 是网关）。

    三个数字是在 enuma 上量出来的，别凭直觉改：
      * 0x0020 只要 APN（TLV 0x14）。lmi 那套完整 TLV 在这个固件上回 0x000e
        CallFailed。
      * 0x002D 要 full mask（0xFFFFFFFF），否则模组不返回 0x1E，就只剩网关地址，
        主机拿网关当自己地址 → 运营商静默丢包 → 40 秒后承载被释放。
      * 0x0022 的 TLV 0x01 在 5G SA 上永远是 suspended，不能拿它判断承载死活，
        只能判断「这条查询有没有人应答」。
    """

    name = "native"

    def __init__(self, apn, profile, mux, ep, log, dns_override=None,
                 wds_port=None, wda_port=None):
        self.apn = apn
        self.profile = profile
        self.mux = mux
        self.ep = tuple(int(x) for x in str(ep).split(","))
        self.log = log
        self.dns_override = dns_override or []
        self.wds_port = wds_port
        self.wda_port = wda_port
        self.q = None
        self.handle = None
        self.prepared = False

    # ---- 端点格式 ----
    def prepare(self):
        """WDA 0x2B（开 DFC client）+ 0x20（QMAPv5）+ rmnet_ctl DFC CONFIG。

        必须按这个顺序，且要在没有承载时做：切换格式会让模组 ERRFATAL。

        最后那步 rmnet_ctl DFC CONFIG 是 native 之前漏掉的：模组要靠它拿到
        下行（DL）流控授权才会往主机转发数据，没有它 RX 恒为 0（只有上行）。
        m300 一直有这一步（apply_format_m300），所以同一个模组 m300 通、native
        不通。参数照抄 m300：send_config=1 cfg_ep_type=3 cfg_iface_id=4。
        """
        try:
            q = Qmi(SVC_WDA, port=self.wda_port, log=self.log, timeout=8.0)
        except (RuntimeError, OSError) as e:
            self.log("wda: %s" % e)
            return False
        try:
            r1 = q.step(0x2B, [(0x10, b"\x00"),
                               (0x11, struct.pack("<II", *self.ep)),
                               (0x12, b"\x01")], "qmap")
            r2 = q.step(0x20, [(0x11, struct.pack("<I", 2)),
                               (0x12, struct.pack("<I", 9)),
                               (0x13, struct.pack("<I", 9)),
                               (0x14, struct.pack("<I", 1)),
                               (0x15, struct.pack("<I", 64512)),
                               (0x16, struct.pack("<I", 0)),
                               (0x17, struct.pack("<II", *self.ep))], "fmt9")
        finally:
            q.close()
        if r1 is None or r2 is None:
            return False

        self.dfc_config()
        self.prepared = True
        return True

    def dfc_config(self):
        """给模组发 DFC CONFIG（下行流控授权）。

        用 rmmod + insmod 而不是 modprobe：`send_config` 只在 probe 时发一次，
        模块已经加载的话 modprobe 什么都不做，参数不会生效。
        """
        mod = "rmnet_ctl_probe"
        args = ["send_config=1", "cfg_ep_type=3", "cfg_iface_id=4",
                "cfg_delay_ms=300", "cfg_repeat=0"]
        for attempt in (1, 2):
            subprocess.run(["rmmod", mod], capture_output=True, timeout=15)
            time.sleep(1)
            r = subprocess.run(["modprobe", mod] + args,
                               capture_output=True, text=True, timeout=20)
            self.log("  rmnet_ctl CONFIG rc=%d%s"
                     % (r.returncode,
                        "" if r.returncode == 0 else " " +
                        (r.stderr or r.stdout).strip()))
            if r.returncode == 0:
                return True
            time.sleep(1)
        return False

    # ---- 注册状态 ----
    def registered(self):
        """问 NAS 的 serving system：比 AT 稳（enuma 上根本没有 AT 中继）。

        只看 PS：5G SA 下 CS 永远是 detached，那是正常的。+CREG 也不看——
        它在这个固件上会回 2,3（CS rejected），而 PDP 开得好好的。
        """
        try:
            p = subprocess.run(["qmicli", "-d", "qrtr://3",
                                "--nas-get-serving-system"],
                               capture_output=True, text=True, timeout=12)
        except (OSError, subprocess.SubprocessError):
            return None
        out = p.stdout or ""
        if "Registration state: 'registered'" not in out:
            return False
        return "PS: 'detached'" not in out

    # ---- 建链 ----
    def reconfigure(self, **kw):
        if kw.get("apn"):
            self.apn = kw["apn"]
        if kw.get("profile"):
            self.profile = kw["profile"]
        if kw.get("mux"):
            self.mux = kw["mux"]
        if kw.get("dns_override") is not None:
            self.dns_override = kw["dns_override"]

    def has_call(self):
        return self.q is not None

    def open(self):
        if self.q is not None:
            self.close()
        self.q = Qmi(SVC_WDS, port=self.wds_port, log=self.log, timeout=10.0)
        q = self.q

        # 0x00A2 只认旧的 TLV 布局（0x10/0x11），0x01/0x02 这个固件回 MalformedMsg。
        # 0x13（tethered）必须有：不给它，模组报成功但学不到数据口，上行环永远没东西。
        bind = [(0x13, struct.pack("<I", 1)),
                (0x10, struct.pack("<II", *self.ep)),
                (0x11, bytes([int(self.mux) & 0xFF]))]
        if q.step(0x00A2, bind, "bind") is None:
            raise RuntimeError("bind 失败")
        q.step(0x00AF, [(0x01, struct.pack("<I", 1))], "00af")
        if q.step(0x004D, [(0x01, bytes([0x04]))], "fmt4") is None:
            raise RuntimeError("设置数据格式失败")

        rsp = q.step(0x0020, [(0x14, self.apn.encode())], "start", timeout=25.0)
        if rsp is None:
            raise RuntimeError("start network 无应答")
        handle = next((v for t, v in rsp if t == 0x01 and len(v) == 4), None)
        if not handle:
            raise RuntimeError("应答里没有 packet data handle")
        self.handle = handle

        rt = q.step(0x002D, [(0x10, struct.pack("<I", 0xFFFFFFFF))], "rt",
                    timeout=12.0)
        if rt is None:
            raise RuntimeError("读运行时设置失败")
        b = self.parse_runtime(rt)
        self.log("handle %s ip %s" % (handle.hex(), b))
        return b

    @staticmethod
    def parse_runtime(tlvs):
        """0x002D 的应答 -> Bearer。地址是 little-endian 的 4 字节。"""
        ip = mask = gw = mtu = None
        dns = []
        for t, v in tlvs:
            if t == 0x1E and len(v) == 4:
                ip = socket.inet_ntoa(v[::-1])
            elif t == 0x20 and len(v) == 4:
                gw = socket.inet_ntoa(v[::-1])
            elif t == 0x21 and len(v) == 4:
                mask = socket.inet_ntoa(v[::-1])
            elif t == 0x29 and len(v) >= 2:
                mtu = struct.unpack("<H", v[:2])[0]
            elif t in (0x15, 0x16) and len(v) == 4:
                dns.append(socket.inet_ntoa(v[::-1]))
        if not ip:
            raise RuntimeError("运行时设置里没有本机地址（TLV 0x1E）")
        prefix = sum(bin(int(x)).count("1")
                     for x in (mask or "255.255.255.252").split("."))
        return Bearer(ip, gw, prefix, mtu, dns)

    # ---- 存活判据 ----
    def alive(self):
        """0x0022 有人应答就算活着。TLV 0x01 不看（5G SA 上永远 suspended）。"""
        if self.q is None:
            return False
        res, _err = decode_result(self.q.call(0x0022, timeout=6.0))
        return res == 0

    def wedged(self):
        """数据面楔死：0x002D 完全不应答，或者它说「没呼叫」而 0x0022 仍说有。

        只看 0x002D 回 OUT_OF_CALL 是不够的：START 刚被网络拒过（0x000e
        CallFailed）时，模组那边本来就没有呼叫，0x002D 当然报 OUT_OF_CALL，
        这和「模组把呼叫吃了但地址还在」是两件事。2026-12-06 在 lmi 上就是这样
        误判的——判成楔死后停了 60 s，而实际上一等网络重新注册就建起来了。
        """
        if self.q is None:
            return True
        res, _err = decode_result(self.q.call(0x002D, [(0x10, struct.pack(
            "<I", 0xFFFFFFFF))], timeout=6.0))
        if res is None:                     # 连状态都不给 = 真的叫不动了
            return True
        if res == 0:
            return False
        # 说没有呼叫，那就看 0x0022 是否还坚持「有承载」——矛盾才是楔死。
        res22, _err22 = decode_result(self.q.call(0x0022, timeout=6.0))
        return res22 == 0

    # ---- 撤链 ----
    def close(self):
        """0x0021 带 handle，把承载还给模组。

        不发这一条的话，下次 0x0020 会排在一个已经死掉的 PDP 后面永远等下去
        （0x0022 还说它在、0x002D 还会给旧地址）。
        """
        q, handle = self.q, self.handle
        self.q, self.handle = None, None
        if q is None:
            return
        try:
            if handle:
                q.step(0x0021, [(0x01, handle)], "stop", timeout=8.0)
        finally:
            q.close()


def make(kind, host=None, **kw):
    if kind == "native":
        return NativeBackend(**kw)
    return M300Backend(host)
