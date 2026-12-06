#!/usr/bin/env python3
"""数据面的离线测试：帧格式、TLV 解析、QRTR 查表、后端分派。

    python3 userspace/modemd/tests/test_data.py

不需要模组，也不需要 root。测的都是「上一次就是因为这里错了才排了一整天」的地方：
地址字节序、0x1E/0x20 搞反、QMAP 参数、端口写死。
"""
import importlib.machinery
import importlib.util
import os
import re
import struct
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
LIB = os.path.dirname(HERE)
sys.path.insert(0, LIB)

import backends          # noqa: E402
import qrtr              # noqa: E402

fails = []


def check(name, cond, detail=""):
    print("%s %s%s" % ("ok  " if cond else "FAIL", name,
                       ("  " + detail) if detail and not cond else ""))
    if not cond:
        fails.append(name)


def test_frame():
    """QMI 帧：u8 type | u16 txn | u16 msg | u16 len | TLVs（没有 QMUX 头）。"""
    body = b"".join(struct.pack("<BH", t, len(v)) + v
                    for t, v in [(0x14, b"3gnet")])
    pkt = struct.pack("<BHHH", 0x00, 7, 0x0020, len(body)) + body
    check("frame: 头 7 字节", pkt[:7] == struct.pack("<BHHH", 0, 7, 0x20, 8),
          pkt[:7].hex())
    check("frame: TLV 头",
          pkt[7:10] == struct.pack("<BH", 0x14, 5), pkt[7:10].hex())
    check("frame: 载荷", pkt[10:] == b"3gnet", pkt[10:])


def test_result():
    rsp = [(0x02, struct.pack("<HH", 0, 0))]
    check("result: 成功", qrtr.decode_result(rsp) == (0, 0), str(qrtr.decode_result(rsp)))
    rsp = [(0x02, struct.pack("<HH", 1, 0x0047))]
    check("result: 失败带错误码", qrtr.decode_result(rsp) == (1, 0x47),
          str(qrtr.decode_result(rsp)))
    check("result: 没有 TLV", qrtr.decode_result([]) == (None, None))


def test_runtime():
    """0x002D 的应答解析：0x1E 是本机地址，0x20 是网关——搞反会把网关当自己。"""
    # 文档里的实测值：0x1E = 2b 05 a0 0a -> 10.160.5.43；0x20 = 10.160.5.44
    tlvs = [
        (0x02, struct.pack("<HH", 0, 0)),
        (0x1E, bytes([0x2b, 0x05, 0xa0, 0x0a])),
        (0x20, bytes([0x2c, 0x05, 0xa0, 0x0a])),
        (0x21, bytes([0xfc, 0xff, 0xff, 0xff])),
        (0x29, struct.pack("<H", 1400)),
        (0x15, bytes([0x08, 0x08, 0x08, 0x08])),
    ]
    b = backends.NativeBackend.parse_runtime(tlvs)
    check("runtime: 本机地址 = TLV 0x1E", b.ip == "10.160.5.43", b.ip)
    check("runtime: 网关 = TLV 0x20", b.gw == "10.160.5.44", b.gw)
    check("runtime: 掩码 255.255.255.252 -> /30", b.prefix == 30, str(b.prefix))
    check("runtime: MTU 1400", b.mtu == 1400, str(b.mtu))
    check("runtime: DNS", b.dns == ["8.8.8.8"], str(b.dns))

    try:
        backends.NativeBackend.parse_runtime([(0x02, b"\x00\x00\x00\x00")])
        check("runtime: 没有 0x1E 要报错", False, "没抛异常")
    except RuntimeError:
        check("runtime: 没有 0x1E 要报错", True)


def test_port_table():
    """qrtr-lookup 的输出解析：端口是动态的，解析错就等于没查。"""
    text = ("0 1 0 3 45 ctl\n"
            "1 1 0 3 50 wds\n"
            "3 1 0 3 47 nas\n"
            "26 1 0 3 54 wda\n"
            "3 1 1 4 48 nas\n")
    t = qrtr._parse_lookup(text, 3)
    check("lookup: 解析服务表", t.get((3, 0)) == 47 and t.get((1, 0)) == 50,
          str(t))
    check("lookup: 只留指定节点", (3, 1) not in t, str(t))
    check("lookup: 空输入", qrtr._parse_lookup("", 3) == {})
    check("lookup: 垃圾行不炸", qrtr._parse_lookup("garbage\n\n", 3) == {})

    qrtr._table_cache[3] = (9e9, {(3, 0): 47, (1, 0): 50})
    check("port_of: 命中缓存", qrtr.port_of(3) == 47)
    check("port_of: 不存在的服务 -> 0", qrtr.port_of(26) == 0)
    check("port_of: 覆盖值优先", qrtr.port_of(26, override="54") == 54)


class FakeModem:
    """把 0x0020/0x0022/0x002D 的应答排好，用来测 native 后端的时序。"""

    def __init__(self):
        self.sent = []
        self.replies = {}

    def reply(self, msg, tlvs):
        self.replies[msg] = tlvs

    def close(self):
        pass

    def __enter__(self):
        return self

    def __exit__(self, *_exc):
        return False

    def call(self, msg_id, tlvs=(), timeout=None):
        self.sent.append((msg_id, list(tlvs)))
        if msg_id not in self.replies:
            return None
        wait = self.replies[msg_id]
        return wait() if callable(wait) else wait

    def step(self, msg_id, tlvs, tag, timeout=None):
        rsp = self.call(msg_id, tlvs, timeout)
        if rsp is None:
            return None
        res, _err = qrtr.decode_result(rsp)
        return rsp if res == 0 else None


def test_native():
    nb = backends.NativeBackend(apn="3gnet", profile="1", mux="3", ep="3,4",
                                log=lambda *_a: None)
    fake = FakeModem()
    fake.reply(0x00A2, [(0x02, struct.pack("<HH", 0, 0))])
    fake.reply(0x00AF, [(0x02, struct.pack("<HH", 0, 0))])
    fake.reply(0x004D, [(0x02, struct.pack("<HH", 0, 0))])
    fake.reply(0x0020, [(0x02, struct.pack("<HH", 0, 0)),
                        (0x01, b"\x01\x00\x00\x00")])
    fake.reply(0x002D, [(0x02, struct.pack("<HH", 0, 0)),
                        (0x1E, bytes([0x2b, 0x05, 0xa0, 0x0a])),
                        (0x20, bytes([0x2c, 0x05, 0xa0, 0x0a])),
                        (0x21, bytes([0xfc, 0xff, 0xff, 0xff]))])
    fake.reply(0x0022, [(0x02, struct.pack("<HH", 0, 0))])
    orig = backends.Qmi
    backends.Qmi = lambda *a, **kw: fake
    try:
        b = nb.open()
    finally:
        backends.Qmi = orig
    check("native: open 拿到地址", b.ip == "10.160.5.43", str(b))
    check("native: 建链顺序",
          [m for m, _ in fake.sent] == [0x00A2, 0x00AF, 0x004D, 0x0020, 0x002D],
          str([hex(m) for m, _ in fake.sent]))
    bind = dict(fake.sent[0][1])
    check("native: bind 带 tethered(0x13)",
          0x13 in bind and bind[0x13] == struct.pack("<I", 1), str(bind))
    check("native: bind 的 ep 是 3/4",
          bind[0x10] == struct.pack("<II", 3, 4), bind[0x10].hex())
    check("native: 0x0020 只带 APN",
          fake.sent[3][1] == [(0x14, b"3gnet")], str(fake.sent[3][1]))
    check("native: 0x002D 用 full mask",
          fake.sent[4][1] == [(0x10, struct.pack("<I", 0xFFFFFFFF))],
          str(fake.sent[4][1]))
    check("native: alive", nb.alive())
    check("native: 没楔死", not nb.wedged())

    # 0x002D 回 OUT_OF_CALL -> 楔死
    fake.reply(0x002D, [(0x02, struct.pack("<HH", 1, 0x000F))])
    check("native: OUT_OF_CALL 判楔死", nb.wedged())

    # 但「0x002D 说没呼叫 + 0x0022 也说没承载」只是 START 被拒，不是楔死
    # （2026-12-06 lmi 上就是这样误判的，白等 60 s）
    fake.reply(0x0022, [(0x02, struct.pack("<HH", 1, 0x0010))])
    check("native: 两边都说没呼叫不算楔死", not nb.wedged())

    # 0x002D 干脆不应答才是真死了
    fake.reply(0x002D, None)
    check("native: 0x002D 无应答判楔死", nb.wedged())
    fake.reply(0x002D, [(0x02, struct.pack("<HH", 0, 0)),
                        (0x1E, bytes([0x2b, 0x05, 0xa0, 0x0a])),
                        (0x20, bytes([0x2c, 0x05, 0xa0, 0x0a])),
                        (0x21, bytes([0xfc, 0xff, 0xff, 0xff]))])
    fake.reply(0x0022, [(0x02, struct.pack("<HH", 0, 0))])

    # 撤链要发 0x0021 并带上 handle
    fake.sent.clear()
    fake.reply(0x0021, [(0x02, struct.pack("<HH", 0, 0))])
    nb.close()
    check("native: close 发 0x0021", [m for m, _ in fake.sent] == [0x0021],
          str([hex(m) for m, _ in fake.sent]))
    check("native: close 带 handle",
          fake.sent[0][1] == [(0x01, b"\x01\x00\x00\x00")], str(fake.sent[0][1]))
    check("native: close 之后 has_call 为假", not nb.has_call())


def test_wda():
    """prepare() 必须发 0x2B 和 0x20，且 0x20 的聚合是 9/9（QMAPv5）。"""
    nb = backends.NativeBackend(apn="3gnet", profile="1", mux="3", ep="3,4",
                                log=lambda *_a: None)
    fake = FakeModem()
    fake.reply(0x2B, [(0x02, struct.pack("<HH", 0, 0))])
    fake.reply(0x20, [(0x02, struct.pack("<HH", 0, 0))])
    orig = backends.Qmi
    backends.Qmi = lambda *a, **kw: fake      # 不打真 socket
    try:
        ok = nb.prepare()
    finally:
        backends.Qmi = orig
    check("wda: prepare 成功", ok)
    msgs = [m for m, _ in fake.sent]
    check("wda: 两条请求", msgs == [0x2B, 0x20], str([hex(m) for m in msgs]))
    fmt = dict(fake.sent[1][1])
    check("wda: UL/DL 聚合 = 9",
          fmt.get(0x12) == struct.pack("<I", 9)
          and fmt.get(0x13) == struct.pack("<I", 9), str(fmt))
    check("wda: 端点对 3/4", fmt.get(0x17) == struct.pack("<II", 3, 4),
          fmt.get(0x17, b"").hex())


def test_dispatch():
    """device.conf 的 DATA_BACKEND 决定用哪个后端；名字拼错要落回 m300。"""
    host = object()
    check("dispatch: m300", backends.make("m300", host=host).name == "m300")
    check("dispatch: native",
          backends.make("native", apn="a", profile="1", mux="0", ep="3,4",
                        log=print).name == "native")
    check("dispatch: 拼错落回 m300",
          backends.make("nativ", host=host).name == "m300")


def test_m300_parse():
    """m300 后端从 holder 日志里抠地址；行格式变了这里会先炸。"""
    loader = importlib.machinery.SourceFileLoader(
        "lmi_modemd", os.path.join(LIB, "lmi-modemd"))
    mod = importlib.util.module_from_spec(
        importlib.util.spec_from_loader("lmi_modemd", loader))
    loader.exec_module(mod)
    import tempfile
    tmp = tempfile.mkdtemp()
    mod.CALL_LOG = os.path.join(tmp, "call.log")
    with open(mod.CALL_LOG, "w") as f:
        f.write("IP 10.63.14.158 gw 10.63.14.157 mask 255.255.255.252 "
                "dns ['223.5.5.5', '119.29.29.29']\n")
        f.write("CALL_UP 10.63.14.158/30\n")
    d = mod.Daemon.__new__(mod.Daemon)        # 不做 __init__：会去打后端
    ip, gw, mask, dns, prefix = d.parse_log()
    check("m300: 解析 IP", ip == "10.63.14.158", str(ip))
    check("m300: 解析网关", gw == "10.63.14.157", str(gw))
    check("m300: 解析前缀", prefix == 30, str(prefix))
    check("m300: 解析 DNS", dns == ["223.5.5.5", "119.29.29.29"], str(dns))


def test_daemon_wiring():
    """Daemon 在两种后端下都能构造，status 里的 backend 字段跟着 device.conf。"""
    import tempfile
    loader = importlib.machinery.SourceFileLoader(
        "lmi_modemd2", os.path.join(LIB, "lmi-modemd"))
    mod = importlib.util.module_from_spec(
        importlib.util.spec_from_loader("lmi_modemd2", loader))
    loader.exec_module(mod)
    tmp = tempfile.mkdtemp()
    mod.RUN = tmp
    mod.STATE_DIR = tmp
    mod.ENABLED_PATH = os.path.join(tmp, "enabled")
    mod.STATUS_PATH = os.path.join(tmp, "status.json")
    for kind in ("m300", "native"):
        mod.DATA_BACKEND = kind
        d = mod.Daemon()
        try:
            st = d.status()
            check("daemon: %s 后端装配" % kind, st["backend"] == kind, str(st))
            check("daemon: %s 初始状态 off" % kind, st["state"] == "off",
                  st["state"])
        finally:
            d.backend.close()


def test_nas_port():
    """daemon 取 NAS 端口必须真的拿到表里的值。

    这条是补一个真实的坑：`nas_port()` 外面包了 except，导入漏掉 `port_of`
    时会静默返回 0，频段锁就永远「查不到服务」——和写死 47 那次一样安静。
    """
    loader = importlib.machinery.SourceFileLoader(
        "lmi_modemd3", os.path.join(LIB, "lmi-modemd"))
    mod = importlib.util.module_from_spec(
        importlib.util.spec_from_loader("lmi_modemd3", loader))
    loader.exec_module(mod)
    qrtr._table_cache[3] = (9e9, {(3, 0): 47, (1, 0): 50})
    d = mod.Daemon.__new__(mod.Daemon)
    check("nas_port: 取到表里的端口", d.nas_port() == 47, str(d.nas_port()))
    qrtr._table_cache[3] = (9e9, {(1, 0): 50})
    check("nas_port: 没注册时返回 0", d.nas_port() == 0, str(d.nas_port()))
    qrtr._table_cache.pop(3, None)


def test_qrtr_table_sources():
    """三条查表来源：qrtr-lookup、qmicli 的 libqrtr、自己发广播。"""
    sample = ("[06 Dec 2026, 05:41:53] [Debug] [qrtr] added server on 3:47 -> "
              "service 3, version 1, instance 0\n"
              "[06 Dec 2026, 05:41:53] [Debug] [qrtr] added server on 3:52 -> "
              "service 1, version 1, instance 0\n"
              "[06 Dec 2026, 05:41:53] [Debug] [qrtr] added server on 2:19 -> "
              "service 49, version 1, instance 1\n")
    found = {}
    for m in re.finditer(r"added server on (\d+):(\d+) -> service (\d+), "
                         r"version \d+, instance (\d+)", sample):
        nd, port, svc, inst = (int(x) for x in m.groups())
        if nd == 3:
            found[(svc, inst)] = port
    check("qrtr: 解析出本节点的两个服务", len(found) == 2, str(found))
    check("qrtr: NAS 端口", found.get((3, 0)) == 47, str(found))
    check("qrtr: 别的节点的服务不算", (49, 1) not in found, str(found))


def test_signal():
    """信号字段：status.json 必须带上 rsrp/snr/rsrq，百分比换算不许出现负数。

    `daemon_wiring` 已经证明 status() 能跑；这里盯的是 2026-12-06 之前
    status.json 里根本没有信号字段，顶栏只能退到 MM（5G SA 恒 0%）或
    AT+CSQ（回 99,99），所以一直显示「—」。
    """
    loader = importlib.machinery.SourceFileLoader(
        "lmi_modemd4", os.path.join(LIB, "lmi-modemd"))
    mod = importlib.util.module_from_spec(
        importlib.util.spec_from_loader("lmi_modemd4", loader))
    loader.exec_module(mod)
    import tempfile
    tmp = tempfile.mkdtemp()
    mod.RUN = tmp
    mod.STATE_DIR = tmp
    mod.ENABLED_PATH = os.path.join(tmp, "enabled")
    mod.STATUS_PATH = os.path.join(tmp, "status.json")
    mod.DATA_BACKEND = "native"
    d = mod.Daemon()
    try:
        st = d.status()
        for key in ("rsrp", "snr", "rsrq", "signal"):
            check("signal: status 有 %s" % key, key in st, str(sorted(st)))
        check("signal: 没样本时 rsrp=0", st["rsrp"] == 0, str(st.get("rsrp")))
        check("signal: 没样本时 signal=-1", st["signal"] == -1,
              str(st.get("signal")))

        # 换算：-104 dBm 是这块设备 5G 的常见值；边界要夹住。
        d.rsrp = -104
        check("signal: -104 dBm -> 60", d.signal_pct() == 60,
              str(d.signal_pct()))
        d.rsrp = -140
        check("signal: -140 dBm -> 0", d.signal_pct() == 0,
              str(d.signal_pct()))
        d.rsrp = -70
        check("signal: 高于 -80 也封顶 100", d.signal_pct() == 100,
              str(d.signal_pct()))
    finally:
        d.backend.close()


def main():
    test_frame()
    test_result()
    test_runtime()
    test_port_table()
    test_native()
    test_wda()
    test_dispatch()
    test_m300_parse()
    test_daemon_wiring()
    test_nas_port()
    test_qrtr_table_sources()
    test_signal()
    print("\n%d failure(s)" % len(fails))
    return 1 if fails else 0


if __name__ == "__main__":
    sys.exit(main())
