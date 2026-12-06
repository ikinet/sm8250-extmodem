#!/usr/bin/env python3
"""lmi-sms —— lmi（SDX55M）上的应用层短信收发。

设计要点
--------
* **收件走 PDU，发送走文本模式。** 收件用 PDU（AT+CMGF=0）一次到位，
  中英文都能解；但发送不能用 PDU —— 这块 SDX55M 固件的 PDU 提交路径是坏的
  （PDU 逐字节核对无误，仍会挂死 AT 解析器或 45 s 后回 500），
  所以发送临时切 `AT+CMGF=1` + `AT+CSCS` 走文本模式，发完再切回来。
* **`AT+CSCS` 是总闸。** 模组复位后默认 UCS2，在这个字符集下：
  `AT+CSCA?` 会把短信中心号码渲染成多一位的错值；文本模式 `AT+CMGS="号码"`
  会把号码当 UCS2 hex 解析而直接 ERROR。所以初始化时固定 `CSCS=GSM`。
* **`AT+CSMP` 每次显式设。** dcs 会持久化进模组 NV，UCS2 发过一次后残留的
  `dcs=8` 会让下一条 ASCII 报 `+CMS ERROR: 305`。
* 纯标准库，不依赖 pyserial（设备上没有）。AT 口由 **lmi-atd** 独占，本进程
  通过 /run/lmi-at.sock 发命令；`LMI_SMS_DIRECT=1` 时才自己 os.open
  /dev/wwan0at0（中继不在时的逃生通道，两边不能同时开）。
* **长短信按 UDH 拼接。** 运营商的长短信拆成多条 DELIVER，带 UDH 拼接
  IE（0x00 8-bit ref / 0x08 16-bit ref）。按 (号码, ref, 总片数) 分组，收齐
  按序拼成一条；缺片先 pending 入库（不进列表），超时按分片放出。见 concat_*。
* 监听 /run/lmi-sms.sock，CLI 和图形前端通过它说话。
* 存储是 JSONL，一行一条，方便 grep/tail。

子命令
------
  init                    设置 CMGF=0 / CNMI=2,1,0,0,0（daemon 启动时也做）
  send <号码> <文本>       发一条；可加 --smsc=+86... 显式指定短信中心
                           （SIM 里的 EF_SMSP 坏了就必须给，见 M359）
  recover                 CS 域被拒（+CREG 0,3）时用：去注册 + 自动选网，
                           强制一次 combined attach（约 1 分钟，会拆掉数据呼叫）
  list [n] [--ids]        列出本地存的消息（默认 20 条；--ids 带上 id 供 delete 用）
  read <索引>              从模组读第 <索引> 条并解码
  delete --peer <号码>     删除本地库里这个号码的全部记录（界面上的「删会话」）
  delete --id <id>         删除本地库里的一条（id 见 list --json）
  delete --modem <索引>    删除模组里的第 <索引> 条（AT+CMGD）
  status                  模组/存储概况
  daemon                  常驻：收 +CMTI、解码入库、提供 socket

新短信入库后会以桌面用户身份弹一条系统通知（notify-send，落在 Plasma 的
org.freedesktop.Notifications 上）；`/etc/lmi-sms.conf` 里 `notify=0` 可关。

号码格式：+8613800138000 / 13800138000 都行；以 + 开头按国际（TOA 0x91），
否则按国内（TOA 0x81）。
"""
import binascii
import errno
import json
import os
import pwd
import re
import select
import socket
import subprocess
import sys
import threading
import time

AT_DEV = os.environ.get("LMI_SMS_AT", "/dev/wwan0at0")
AT_SOCK = os.environ.get("LMI_AT_SOCK", "/run/lmi-at.sock")
# 1 = 直接 open /dev/wwan0at0（lmi-atd 不在时的逃生通道），0 = 走中继
DIRECT = os.environ.get("LMI_SMS_DIRECT", "0") == "1"
STORE = os.environ.get("LMI_SMS_STORE", "/var/lib/lmi-sms/messages.jsonl")
SOCK = os.environ.get("LMI_SMS_SOCK", "/run/lmi-sms.sock")
# 信号强度对外暴露的文件：Plasma Mobile 状态栏的蜂窝指示器读 MM，
# 而 MM 拿不到 AT 口（被本 daemon 占着），所以由我们把 AT+CSQ 写出来给它。
SIGNAL_FILE = os.environ.get("LMI_SMS_SIGNAL", "/run/lmi-sms.signal")
CONF = os.environ.get("LMI_SMS_CONF", "/etc/lmi-sms.conf")


def load_conf():
    d = {}
    try:
        with open(CONF) as f:
            for line in f:
                line = line.strip()
                if not line or line.startswith("#") or "=" not in line:
                    continue
                k, v = line.split("=", 1)
                d[k.strip()] = v.strip().strip('"')
    except OSError:
        pass
    return d


CONF_D = load_conf()


def resolve_smsc(explicit=None):
    """短信中心地址：显式参数 > 环境变量 > /etc/lmi-sms.conf > None（用 SIM 默认）。"""
    return explicit or os.environ.get("LMI_SMS_SMSC") or CONF_D.get("smsc") or None

# ---------------------------------------------------------------- GSM 7-bit

GSM7_BASIC = (
    "@£$¥èéùìòÇ\nØø\rÅåΔ_ΦΓΛΩΠΨΣΘΞ\x1bÆæßÉ !\"#¤%&'()*+,-./0123456789:;<=>?"
    "¡ABCDEFGHIJKLMNOPQRSTUVWXYZÄÖÑÜ§¿abcdefghijklmnopqrstuvwxyzäöñüà"
)
GSM7_EXT = {
    "\f": 0x0A, "^": 0x14, "{": 0x28, "}": 0x29, "\\": 0x2F,
    "[": 0x3C, "~": 0x3D, "]": 0x3E, "|": 0x40, "€": 0x65,
}


def gsm7_encode(text):
    """返回 (septets, udl)。不可编码的字符直接抛错。"""
    septets = []
    for ch in text:
        if ch in GSM7_EXT:
            septets.append(0x1B)
            septets.append(GSM7_EXT[ch])
        else:
            idx = GSM7_BASIC.find(ch)
            if idx < 0:
                raise ValueError("字符 %r 不在 GSM-7 基本表里" % ch)
            septets.append(idx)
    return septets, len(septets)


def gsm7_pack(septets):
    out = bytearray()
    acc = 0
    bits = 0
    for s in septets:
        acc |= (s & 0x7F) << bits
        bits += 7
        while bits >= 8:
            out.append(acc & 0xFF)
            acc >>= 8
            bits -= 8
    if bits:
        out.append(acc & 0xFF)
    return bytes(out)


def gsm7_septets(data, nseptets):
    """把 7-bit 打包流拆成 septet 列表（只拆，不转字符）。

    UDH 存在时正文不是从字节边界开始的，必须先把整段 UD 拆开再按位丢分片头，
    所以拆包和转字符分成两步。
    """
    septets = []
    acc = 0
    bits = 0
    for b in data:
        acc |= b << bits
        bits += 8
        while bits >= 7 and len(septets) < nseptets:
            septets.append(acc & 0x7F)
            acc >>= 7
            bits -= 7
    return septets


def gsm7_septets_text(septets):
    chars = []
    esc = False
    for s in septets:
        if esc:
            ch = None
            for k, v in GSM7_EXT.items():
                if v == s:
                    ch = k
                    break
            chars.append(ch if ch is not None else " ")
            esc = False
        elif s == 0x1B:
            esc = True
        else:
            chars.append(GSM7_BASIC[s] if s < len(GSM7_BASIC) else " ")
    return "".join(chars)


def gsm7_unpack(data, nseptets):
    return gsm7_septets_text(gsm7_septets(data, nseptets))


# ------------------------------------------------------------------- 号码

def encode_number(num):
    """返回 (toa, bcd_bytes, ndigits_str)。"""
    plus = num.startswith("+")
    digits = num.lstrip("+").replace(" ", "").replace("-", "")
    if not digits.isdigit():
        raise ValueError("号码里有非数字字符: %r" % num)
    toa = 0x91 if plus else 0x81
    if len(digits) % 2:
        digits += "F"
    bcd = bytearray()
    for i in range(0, len(digits), 2):
        lo = digits[i]
        hi = digits[i + 1]
        bcd.append(int(hi, 16) << 4 | int(lo, 16))
    return toa, bytes(bcd), digits.rstrip("F")


def decode_number(toa, data):
    digits = []
    for b in data:
        for nib in (b & 0x0F, b >> 4):
            digits.append("0123456789*#abcF"[nib] if nib < 16 else "?")
    s = "".join(digits).rstrip("F")
    if toa & 0x70 == 0x10:
        s = "+" + s
    return s


# ------------------------------------------------------------------- PDU 编码

def encode_smsc(num):
    """短信中心号码 -> PDU 的 SMSC 字段（TOA + BCD，不含前面的长度字节）。"""
    toa, bcd, _ = encode_number(num)
    return bytes([toa]) + bcd


def build_submit(num, text, smsc=None):
    """SMS-SUBMIT。smsc 为空表示用 SIM 里的默认短信中心（PDU 里写 00）。

    smsc 传 "+8613001099850" 这类字符串时，直接把地址写进 PDU，
    绕开 SIM 的 EF_SMSP —— lmi 这张卡的 EF_SMSP 里多存了一位尾 0，
    走默认路径会被网络以 +CMS ERROR: 500 拒掉（M359）。
    """
    toa, bcd, _ = encode_number(num)

    try:
        septets, udl = gsm7_encode(text)
        dcs = 0x00
        ud = gsm7_pack(septets)
        udl_field = udl
    except ValueError:
        dcs = 0x08
        ud = text.encode("utf-16-be")
        udl_field = len(ud)

    tpdu = bytearray([0x01, 0x00])   # SMS-SUBMIT（无 VP、无 UDH）+ TP-MR
    tpdu.append(len(bcd) * 2)        # TP-DA 长度 = 半字节数（含填充的 F）
    tpdu.append(toa)
    tpdu += bcd
    tpdu.append(0x00)                # TP-PID
    tpdu.append(dcs)
    tpdu.append(udl_field & 0xFF)
    tpdu += ud

    smsc_field = encode_smsc(smsc) if smsc else b""
    pdu = bytes([len(smsc_field)]) + smsc_field + bytes(tpdu)
    return pdu, len(tpdu)


def parse_udh(udh):
    """拆 UDH 里的信息元素（IE），返回 [(iei, data), ...]。

    只关心 0x00（8-bit 引用）和 0x08（16-bit 引用）两种拼接 IE，
    其余原样返回由调用方忽略。
    """
    ies = []
    i = 1                      # 跳过 UDHL
    while i + 1 < len(udh):
        iei = udh[i]
        ielen = udh[i + 1]
        data = udh[i + 2:i + 2 + ielen]
        if len(data) < ielen:
            break
        ies.append((iei, data))
        i += 2 + ielen
    return ies


def concat_info(udh):
    """从 UDH 取拼接信息：返回 (ref, total, seq)，非分片返回 None。"""
    for iei, d in parse_udh(udh):
        if iei == 0x00 and len(d) >= 3:
            return (d[0], d[1], d[2])
        if iei == 0x08 and len(d) >= 4:
            return ((d[0] << 8) | d[1], d[2], d[3])
    return None


def parse_deliver(pdu_hex):
    """解析 SMS-DELIVER，返回 dict。"""
    b = bytes.fromhex(pdu_hex)
    i = 0
    smsc_len = b[i]; i += 1 + smsc_len
    first = b[i]; i += 1
    if first & 0x03 != 0:
        raise ValueError("不是 SMS-DELIVER（first octet 0x%02x）" % first)
    oa_len = b[i]; i += 1
    toa = b[i]; i += 1
    nbytes = (oa_len + 1) // 2
    peer = decode_number(toa, b[i:i + nbytes]); i += nbytes
    pid = b[i]; i += 1
    dcs = b[i]; i += 1
    scts_raw = b[i:i + 7]; i += 7
    udl = b[i]; i += 1
    ud = b[i:]

    # SCTS: 年 月 日 时 分 秒 时区，半字节交换
    def bcd(bts):
        return "".join("%X%X" % (x & 0x0F, x >> 4) for x in bts)
    s = bcd(scts_raw)
    ts = "20%s-%s-%s %s:%s:%s" % (s[0:2], s[2:4], s[4:6], s[6:8], s[8:10], s[10:12])

    udh = None
    ud_full = ud
    if first & 0x40 and ud:
        udhl = ud[0]
        udh = ud[:udhl + 1]
        ud = ud[udhl + 1:]

    if dcs & 0x0C == 0x08:
        text = ud.decode("utf-16-be", "replace")
    elif dcs & 0x0C == 0x00:
        # 7-bit + UDH：UDH 不按 septet 对齐（6 字节 = 48 位，落在 7 个 septet
        # 里还多 1 个填充位），必须拿含 UDH 的整段 UD 一起拆，拆完再丢掉前面
        # ceil(udh_bits/7) 个 septet。先切字节再拆会位偏移一格，正文全乱码。
        septets = gsm7_septets(ud_full, udl)
        if udh:
            skip = ((len(udh) * 8) + 6) // 7
            septets = septets[skip:]
        text = gsm7_septets_text(septets)
    else:
        text = ud.decode("latin-1", "replace")

    return {
        "peer": peer, "text": text, "ts": ts, "dcs": dcs,
        "pid": pid, "udh": udh.hex() if udh else None,
        "concat": concat_info(udh) if udh else None,
        "first": first, "pdu": pdu_hex,
    }


# --------------------------------------------------------------- AT 传输层

class AtPort:
    def __init__(self, dev=AT_DEV):
        self.dev = dev
        self.fd = None

    def open(self, timeout=120):
        end = time.time() + timeout
        while time.time() < end:
            try:
                self.fd = os.open(self.dev, os.O_RDWR | os.O_NONBLOCK)
            except OSError:
                time.sleep(1)
                continue
            time.sleep(0.1)
            self.drain(0.1)
            if b"OK" in self.cmd("AT"):
                return True
            self.close()
            time.sleep(1)
        return False

    def close(self):
        if self.fd is not None:
            try:
                os.close(self.fd)
            except OSError:
                pass
            self.fd = None

    def alive(self):
        return self.fd is not None

    def drain(self, t):
        out = b""
        end = time.time() + t
        while time.time() < end and self.fd is not None:
            r, _, _ = select.select([self.fd], [], [], 0.05)
            if not r:
                continue
            try:
                d = os.read(self.fd, 4096)
            except OSError as e:
                if e.errno in (errno.EAGAIN, errno.EWOULDBLOCK):
                    continue
                self.close()
                return out
            if not d:
                self.close()
                break
            out += d
        return out

    def write(self, data):
        if self.fd is None:
            raise IOError("AT 口没打开")
        os.write(self.fd, data)

    def cmd(self, line, wait=2.0):
        self.write(line.encode() + b"\r")
        return self.drain(wait)

    def cmd_ok(self, line, wait=3.0):
        r = self.cmd(line, wait)
        return b"OK" in r, r

    def send_pdu(self, pdu_hex, tpdu_len, wait=40.0):
        self.write(("AT+CMGS=%d\r" % tpdu_len).encode())
        r = self.drain(4.0)
        if b">" not in r:
            return None, r
        self.write(pdu_hex.encode() + b"\x1a")
        r2 = self.drain(wait)
        return r2, r + r2

    def send_text(self, num, body, wait=200.0):
        """文本模式提交：body 已经按当前字符集编码好（GSM 原文或 UCS2 十六进制）。"""
        self.write(('AT+CMGS="%s"\r' % num).encode())
        r = self.drain(5.0)
        if b">" not in r:
            return None, r
        self.write(body.encode() + b"\x1a")
        r2 = self.drain(wait)
        return r2, r + r2

    def submit_sms(self, charset, num_arg, body, dcs, wait=200.0):
        """整套提交（直连版）：设字符集/模式/CSMP，发，再恢复。"""
        self.cmd_ok('AT+CSCS="%s"' % charset)
        self.cmd_ok("AT+CMGF=1")
        self.cmd_ok("AT+CSMP=17,167,0,%d" % dcs)
        r = b""
        full = b""
        try:
            r, full = self.send_text(num_arg, body, wait)
        finally:
            # 回到 PDU 模式：接收侧靠 parse_deliver 解 DELIVER，比文本模式可靠
            self.cmd_ok("AT+CMGF=0")
            self.cmd_ok('AT+CSCS="GSM"')
            self.cmd_ok("AT+CSMP=17,167,0,0")
        full = full or b""
        return bool(r and b"+CMGS:" in r), full, None


class AtClient:
    """AT 中继（lmi-atd）的客户端。

    接口和 AtPort 保持一致，调用点不用改。区别是命令/响应配对、URC 分流、
    超时自愈都在 lmi-atd 里；这里只发一行 JSON。发送走 batch，保证
    CSCS/CMGF/CSMP 到 CMGS 之间不会被别的客户端插进来。
    """

    def __init__(self, sock=AT_SOCK):
        self.sock = sock
        self.dev = AT_SOCK
        self._alive = False
        self._alive_at = 0.0

    def _rpc(self, req, timeout=60.0):
        s = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        s.settimeout(timeout)
        try:
            s.connect(self.sock)
            s.sendall((json.dumps(req) + "\n").encode())
            buf = b""
            while not buf.endswith(b"\n"):
                d = s.recv(65536)
                if not d:
                    break
                buf += d
            return json.loads(buf.decode())
        finally:
            s.close()

    @staticmethod
    def _to_bytes(res):
        lines = res.get("lines")
        if lines is None:
            lines = []
            for r in res.get("results") or []:
                lines.extend(r.get("lines") or [])
        return ("\r\n".join(lines) + "\r\n").encode()

    def alive(self):
        now = time.time()
        if now - self._alive_at < 2.0:
            return self._alive
        self._alive_at = now
        try:
            st = self._rpc({"op": "status"}, 3)
        except (OSError, ValueError):
            self._alive = False
            return False
        self.dev = st.get("dev") or self.dev
        self._alive = bool(st.get("alive"))
        return self._alive

    def close(self):
        # 端口归 lmi-atd 管，客户端没有可关的东西；保留方法是为了接口一致。
        self._alive = False

    def cmd(self, line, wait=2.0):
        try:
            r = self._rpc({"op": "at", "cmd": line, "timeout": wait}, wait + 15)
        except (OSError, ValueError) as e:
            return ("ERROR: %s" % e).encode()
        return self._to_bytes(r)

    def cmd_ok(self, line, wait=3.0):
        r = self.cmd(line, wait)
        return b"OK" in r, r

    def submit_sms(self, charset, num_arg, body, dcs, wait=200.0):
        steps = [
            {"cmd": 'AT+CSCS="%s"' % charset, "timeout": 3},
            {"cmd": "AT+CMGF=1", "timeout": 3},
            {"cmd": "AT+CSMP=17,167,0,%d" % dcs, "timeout": 3},
            {"cmd": 'AT+CMGS="%s"' % num_arg, "body": body + "\x1a",
             "timeout": wait},
        ]
        restore = [{"cmd": "AT+CMGF=0"}, {"cmd": 'AT+CSCS="GSM"'},
                   {"cmd": "AT+CSMP=17,167,0,0"}]
        try:
            res = self._rpc({"op": "batch", "steps": steps, "restore": restore},
                            wait + 60)
        except (OSError, ValueError) as e:
            return False, b"", str(e)
        raw = self._to_bytes(res)
        return bool(res.get("ok")) and b"+CMGS:" in raw, raw, res.get("error")


# ------------------------------------------------------------------- 存储

def ensure_store():
    d = os.path.dirname(STORE)
    if d and not os.path.isdir(d):
        os.makedirs(d, exist_ok=True)


def _new_id():
    """本地记录的短 id。删除靠它定位——行号会随追加/重写变化，不能当主键。"""
    return binascii.hexlify(os.urandom(4)).decode()


def store_ids_fix():
    """给老记录补 id（只补一次，写回）。没有 id 的记录界面删不掉。"""
    if not os.path.exists(STORE):
        return 0
    recs = store_read_all()
    n = 0
    for r in recs:
        if not r.get("id"):
            r["id"] = _new_id()
            n += 1
    if n:
        store_rewrite(recs)
    return n


def store_delete(ids=None, peer=None):
    """删本地记录：ids 给一组 id，peer 给号码（连它还没拼完的分片一起删）。

    只动本地库，不碰模组存储——模组里那条早就 CMGD 掉了，剩下的历史全在这。
    """
    ids = set(ids or ())
    recs = store_read_all()
    keep = []
    removed = 0
    for r in recs:
        hit = bool(ids) and r.get("id") in ids
        if peer is not None and (r.get("peer") or "").strip() == peer:
            hit = True
        if hit:
            removed += 1
        else:
            keep.append(r)
    if removed:
        store_rewrite(keep)
        if peer is not None:
            for k in [k for k in CONCAT if k[0] == peer]:
                CONCAT.pop(k, None)
    return removed


def store_add(rec):
    ensure_store()
    rec = dict(rec)
    rec.setdefault("id", _new_id())
    if not rec.get("ts_local"):
        rec["ts_local"] = time.strftime("%Y-%m-%d %H:%M:%S")
    with open(STORE, "a", encoding="utf-8") as f:
        f.write(json.dumps(rec, ensure_ascii=False) + "\n")


# ------------------------------------------------------------ 桌面通知

# daemon 是 root（system service），桌面是另一个 uid 的会话总线。不引 dbus 库：
# 找到 /run/user/<uid>/bus，以该 uid 跑 notify-send，通知就落在 Plasma 的
# 通知服务（org.freedesktop.Notifications）上。
NOTIFY_UID = None      # 上一次成功的 uid，优先复用，省得每条都试一遍
NOTIFY_LOCK = threading.Lock()


def _session_uids():
    """有会话总线（/run/user/<uid>/bus）的普通用户，升序。"""
    out = []
    try:
        names = os.listdir("/run/user")
    except OSError:
        return out
    for n in names:
        if not n.isdigit() or n == "0":
            continue
        if os.path.exists("/run/user/%s/bus" % n):
            out.append(int(n))
    return sorted(out)


def notify_new(rec):
    """新短信入库后弹一条桌面通知；不阻塞 AT 主循环。"""
    if CONF_D.get("notify", "1").strip().lower() in ("0", "no", "false", "off"):
        return
    threading.Thread(target=_notify_worker, args=(dict(rec),), daemon=True).start()


def _notify_worker(rec):
    global NOTIFY_UID
    peer = (rec.get("peer") or "").strip() or "未知号码"
    body = (rec.get("text") or "").strip() or "（空短信）"
    if len(body) > 240:
        body = body[:240] + "…"

    with NOTIFY_LOCK:
        uids = ([NOTIFY_UID] if NOTIFY_UID else []) + \
               [u for u in _session_uids() if u != NOTIFY_UID]
        for uid in uids:
            try:
                pw = pwd.getpwuid(uid)
            except KeyError:
                continue
            # 只给需要的环境：LANG 必须是 UTF-8，否则 glib 在 C locale 下
            # 直接把中文参数判成 "Invalid byte sequence" 并失败。
            env = {
                "PATH": "/usr/local/bin:/usr/bin:/bin",
                "LANG": "C.UTF-8",
                "HOME": pw.pw_dir,
                "XDG_RUNTIME_DIR": "/run/user/%d" % uid,
                "DBUS_SESSION_BUS_ADDRESS": "unix:path=/run/user/%d/bus" % uid,
            }
            try:
                p = subprocess.run(
                    ["notify-send", "-a", "短信", "-i", "mail-message-new",
                     "-t", "8000", "--", peer, body],
                    env=env, timeout=15,
                    stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                    user=uid, group=pw.pw_gid, extra_groups=[])
            except (OSError, subprocess.SubprocessError) as e:
                log("通知失败（uid %d）: %r" % (uid, e))
                continue
            if p.returncode == 0:
                NOTIFY_UID = uid
                return
            # 桌面通知服务卡住时 notify-send 会等到 timeout 才返回，rc 非 0
            log("通知失败（uid %d）: rc=%d" % (uid, p.returncode))


def store_list(n=20):
    """列出最近 n 条。还在等其余分片的长短信先不显示，免得前端闪出半句话。"""
    if not os.path.exists(STORE):
        return []
    with open(STORE, encoding="utf-8") as f:
        lines = f.readlines()
    out = []
    for ln in lines:
        try:
            rec = json.loads(ln)
        except ValueError:
            continue
        if rec.get("pending"):
            continue
        out.append(rec)
    return out[-n:]


def store_pdus():
    """已入库的全部 PDU，用来给轮询去重。"""
    seen = set()
    if not os.path.exists(STORE):
        return seen
    with open(STORE, encoding="utf-8") as f:
        for ln in f:
            try:
                rec = json.loads(ln)
            except ValueError:
                continue
            if rec.get("pdu"):
                seen.add(rec["pdu"].upper())
            for p in rec.get("pdus") or []:
                seen.add(p.upper())
    return seen


def store_read_all():
    out = []
    if not os.path.exists(STORE):
        return out
    with open(STORE, encoding="utf-8") as f:
        for ln in f:
            ln = ln.strip()
            if not ln:
                continue
            try:
                out.append(json.loads(ln))
            except ValueError:
                continue
    return out


def store_rewrite(recs):
    """整份重写存储（原子替换）。长短信拼接完成时要删掉几个分片记录。"""
    ensure_store()
    tmp = STORE + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        for r in recs:
            f.write(json.dumps(r, ensure_ascii=False) + "\n")
    os.replace(tmp, STORE)


# ------------------------------------------------------- 长短信（UDH 拼接）

CONCAT = {}     # (peer, ref, total) -> {seq: rec}
# 分片凑不齐时等这么久（秒）就按分片放出，别让消息凭空消失。
CONCAT_TIMEOUT = float(os.environ.get("LMI_SMS_CONCAT_TIMEOUT", "120"))


def _concat_key(m):
    """分片的归组键。ref 只有 1 字节，会和别的发送方撞号，
    所以连同号码和总片数一起做键。"""
    ref, total, seq = m["concat"]
    return (m.get("peer") or "", ref, total), seq


def concat_match(r, peer, ref, total):
    return (r.get("pending") and r.get("concat_ref") == ref
            and r.get("concat_total") == total
            and (r.get("peer") or "") == (peer or ""))


def concat_merge(peer, ref, total, grp):
    """把一组齐全的分片合并成一条记录写回存储。"""
    recs = store_read_all()
    keep = []
    pdus = []
    for r in recs:
        if concat_match(r, peer, ref, total):
            if r.get("pdu"):
                pdus.append(r["pdu"])
        else:
            keep.append(r)
    parts = [grp[s] for s in sorted(grp)]
    merged = {
        "dir": "in",
        "peer": peer,
        "text": "".join(p.get("text") or "" for p in parts),
        "ts": parts[0].get("ts"),
        "ts_local": (parts[0].get("ts_local")
                     or parts[0].get("ts")
                     or time.strftime("%Y-%m-%d %H:%M:%S")),
        "dcs": parts[0].get("dcs"),
        "pid": parts[0].get("pid"),
        "udh": None,
        "concat_ref": ref,
        "concat_total": total,
        "parts": total,
        "pdu": pdus[0] if pdus else None,
        "pdus": pdus,
        "first": parts[0].get("first"),
    }
    keep.append(merged)
    store_rewrite(keep)
    return merged


def concat_absorb(m):
    """收下一个分片。返回 ('waiting', None) 或 ('done', 合并后的记录)。

    分片先按 pending 入库再等齐：模组里的槽位收下就删了，只放内存的话
    daemon 一重启就永久丢半个长短信。
    """
    key, seq = _concat_key(m)
    ref, total, _ = m["concat"]
    m = dict(m)
    m["concat_ref"] = ref
    m["concat_total"] = total
    m["concat_seq"] = seq
    m["pending"] = True
    store_add({k: v for k, v in m.items() if not k.startswith("_")})
    m["_at"] = time.time()
    grp = CONCAT.setdefault(key, {})
    if seq not in grp:
        grp[seq] = m
    if len(grp) < total:
        return "waiting", None
    merged = concat_merge(key[0], ref, total, grp)
    CONCAT.pop(key, None)
    return "done", merged


def concat_expire():
    """凑不齐的分片超时后就当独立短信留下，别一直挂 pending。"""
    now = time.time()
    for key in list(CONCAT):
        grp = CONCAT.get(key) or {}
        stamp = min((p.get("_at", now) for p in grp.values()), default=now)
        if now - stamp < CONCAT_TIMEOUT:
            continue
        recs = store_read_all()
        changed = False
        for r in recs:
            if r.get("pending") and r.get("concat_ref") == key[1] \
                    and r.get("concat_total") == key[2] \
                    and (r.get("peer") or "") == key[0]:
                r.pop("pending", None)
                r["concat_incomplete"] = True
                changed = True
        if changed:
            store_rewrite(recs)
            log("长短信 %s/%s 只到了 %d/%d 片，按分片保留" %
                (key[0], key[1], len(grp), key[2]))
        CONCAT.pop(key, None)


def concat_restore():
    """daemon 启动时把上次没拼完的分片捡回来，齐了的直接补一次合并。"""
    now = time.time()
    for r in store_read_all():
        if not r.get("pending"):
            continue
        seq = r.get("concat_seq")
        if seq is None:
            continue
        key = ((r.get("peer") or ""), r.get("concat_ref"), r.get("concat_total"))
        r["_at"] = now
        CONCAT.setdefault(key, {})[seq] = r
    for key in list(CONCAT):
        grp = CONCAT[key]
        if len(grp) >= key[2]:
            concat_merge(key[0], key[1], key[2], grp)
            CONCAT.pop(key, None)
    return len(CONCAT)


def migrate_old_fragments():
    """把旧版本按分片存下的记录（没有 pending 标记）折进拼接流程。

    旧版把每个分片当独立短信写库，库里就是几条半截话。这里按 UDH 重新分组：
    齐的直接合并成一条；不齐的补上 pending/concat_* 标记，交给 concat_restore
    继续等（超时后由 concat_expire 放出来按分片保留）。
    """
    rows = store_read_all()
    groups = {}
    changed = False
    for r in rows:
        if r.get("pending") or r.get("concat_total") or not r.get("udh"):
            continue
        if r.get("concat_incomplete"):
            continue        # 上次已经认过「凑不齐」，别再藏起来等一遍
        try:
            info = concat_info(bytes.fromhex(r["udh"]))
        except ValueError:
            continue
        if not info:
            continue
        ref, total, seq = info
        r["concat_ref"] = ref
        r["concat_total"] = total
        r["concat_seq"] = seq
        r["pending"] = True
        changed = True
        groups.setdefault(((r.get("peer") or ""), ref, total), {})[seq] = r
    if not changed:
        return 0
    store_rewrite(rows)
    done = 0
    for key, grp in groups.items():
        if len(grp) >= key[2]:
            concat_merge(key[0], key[1], key[2], grp)
            done += 1
    return done


# ------------------------------------------------------------------- 命令

def do_init(at):
    # CSCS 固定 GSM：复位后默认 UCS2，会让 AT+CSCA? 返回插了零的号码、
    # 也让文本模式 AT+CMGS 的号码字符串解析失败（M359）。
    at.cmd_ok('AT+CSCS="GSM"')
    ok1, _ = at.cmd_ok("AT+CMGF=0")
    ok2, _ = at.cmd_ok("AT+CNMI=2,1,0,0,0")
    at.cmd_ok('AT+CPMS="ME","ME","ME"')
    return ok1 and ok2


def cnmi_intact(at):
    """`+CNMI` 还是 2,1,0,0,0 吗？

    模组复位（换卡、看护的 CFUN 循环、固件重推）会把它冲回 `0,0,0,0,0`，
    这时收到的短信既不通知也不进存储：2026-12-05 换移动卡后给 10086 发的
    两次查询，第一次的回信就是这么丢的（`AT+CPMS?` 的 ME 一直是 0，重设
    CNMI 后再发一次才收到）。daemon 只在启动时设一次，所以运行期要复查。
    """
    out = at.cmd("AT+CNMI?", 3.0)
    return "+CNMI: 2,1,0,0,0" in out.decode(errors="replace")


def cs_registered(at):
    """CS 域注册状态（短信的承载域）。返回 True/False，读不到时返回 None。

    M413：模组重刷固件后只做了 EPS-only attach，`+CREG` 停在 `2,3`（denied），
    而短信走 CS 域，于是 RP-DATA 收不到回执，模组重试 3 次约 135 s 后回
    `+CMS ERROR: 500`。这里只在**明确被拒**时拦截，避免误伤其他状态。
    """
    r = at.cmd("AT+CREG?", 3.0)
    for line in r.decode(errors="replace").splitlines():
        line = line.strip()
        if not line.startswith("+CREG:"):
            continue
        fields = [f.strip() for f in line[6:].split(",")]
        if len(fields) >= 2 and fields[1].isdigit():
            return int(fields[1]) != 3
    return None


def do_recover(at):
    """CS 域被拒时把注册拿回来：去注册 → 自动选网，强制一次 combined attach。

    M417（2026-11-28）：`AT+CFUN=0` → `AT+CFUN=1` 在**已经 EPS 附着过**的模组上
    不一定重新做 combined attach，`+CREG` 会一直停在 `0,3`，连做两次、甚至把
    固件重新喂一遍都不行；`AT+COPS=2`（去注册）→ 12 s → `AT+COPS=0`（自动选网）
    每次都能拿回 `0,1`。代价是数据呼叫会被拆掉，恢复后要 `lmi-data on`。
    """
    before = cs_registered(at)
    if before:
        # 已经注册就别拆了：这一步会连数据呼叫一起拆掉
        return {"ok": True, "before": before, "note": "CS 已注册，不用恢复"}
    at.cmd_ok("AT+COPS=2", 10.0)
    time.sleep(12)
    at.cmd_ok("AT+COPS=0", 20.0)
    for _ in range(10):
        time.sleep(6)
        if cs_registered(at):
            return {"ok": True, "before": before}
    return {"ok": False, "before": before,
            "error": "CS 仍未注册（+CREG 不是 1/5），可能是网络侧不给 SGs"}


def do_send(at, num, text, dry=False, smsc=None):
    smsc = resolve_smsc(smsc)
    pdu, tpdu_len = build_submit(num, text, smsc=smsc)
    pdu_hex = pdu.hex().upper()
    if dry:
        return {"ok": True, "dry": True, "pdu": pdu_hex, "tpdu_len": tpdu_len}

    # 提交走**文本模式**（M359）：这个固件的 PDU 模式 AT+CMGS 在 PDU 被接受后
    # 既不回 +CMGS 也不回错误码，等 45–60 s 后模组 assert、主机被看门狗复位。
    # 文本模式本身没问题，但必须先切 CSCS —— 复位后默认 UCS2，模组会把
    # AT+CMGS 里的号码字符串当 UCS2 十六进制解释，"13800138000" 是奇数长度，
    # 直接回 ERROR。同一个 bug 也让 AT+CSCA? 在 UCS2 下多插一位 0。
    try:
        gsm7_encode(text)
        charset, body = "GSM", text
        num_arg = num
    except ValueError:
        # UCS2 模式下**号码也要转**：模组按当前字符集解释 CMGS 里的字符串，
        # 直接给 "13800138000"（11 位，奇数长度）会被当成非法 UCS2 十六进制 → ERROR。
        charset = "UCS2"
        body = text.encode("utf-16-be").hex().upper()
        num_arg = num.encode("utf-16-be").hex().upper()

    # 发送前先探一下解析器：这个固件在提交卡住之后 AT 口会整个失联，
    # 不先探就会白等 200 s（M359）。走中继时探活由 lmi-atd 自己做。
    if not at.alive():
        return {"ok": False,
                "error": "模组未就绪（AT 口没打开），等模组枚举后重试"}
    if isinstance(at, AtPort) and not at.cmd_ok("AT", 3.0)[0]:
        at.close()   # 让主循环去重开端口，模组复位后能自己接上
        return {"ok": False,
                "error": "AT 解析器无响应，模组需要复位（scripts/m300-up.sh）"}

    # 提交前先看 CS 域：被拒时 CMGS 只会空等 135 s 再回 +CMS ERROR: 500。
    if cs_registered(at) is False:
        return {"ok": False,
                "error": "CS 域注册被拒（+CREG 状态 3），短信发不出去；"
                         "先跑 lmi-sms recover（去注册+自动选网，约 1 分钟）"}

    # CSCS/CMGF/CSMP 到 CMGS 必须原子：走中继时是一整个 batch，中间不会
    # 被别的客户端（比如 ModemManager）插进来改字符集。
    ok, full, err = at.submit_sms(charset, num_arg, body,
                                  8 if charset == "UCS2" else 0)

    _absorb_cmti(at, full)
    if ok:
        ref = full.split(b"+CMGS:")[1].strip().split(b"\r")[0].decode(errors="replace")
        store_add({"dir": "out", "peer": num, "text": text, "ref": ref,
                   "pdu": pdu_hex})
        return {"ok": True, "ref": ref, "mode": "text", "charset": charset}
    if err and err != "timeout":
        return {"ok": False, "error": "AT 中继错误: %s" % err,
                "raw": full.decode(errors="replace") if full else ""}
    if err == "timeout" or not full:
        if isinstance(at, AtPort):
            at.close()   # 同上：把端口交回主循环，等模组复位后重连
        return {"ok": False,
                "error": "提交后无结果码，模组 AT 解析器大概率已卡死，需要复位（scripts/m300-up.sh）",
                "raw": full.decode(errors="replace") if full else ""}
    return {"ok": False, "raw": full.decode(errors="replace") if full else ""}


def do_read(at, idx):
    r = at.cmd("AT+CMGR=%d" % idx, 4.0)
    txt = r.decode(errors="replace")
    lines = [ln.strip() for ln in txt.splitlines()]
    for i, line in enumerate(lines):
        if not line.startswith("+CMGR:"):
            continue
        # 头部是 +CMGR: <stat>,[<alpha>],<length>，PDU 在下一行（M359 实测）。
        # 之前的写法把头部第 2 个逗号字段当 PDU，DELIVER 时那里是空串，
        # 于是永远解不出来。
        for nxt in lines[i + 1:]:
            if not nxt:
                continue
            if len(nxt) >= 10 and all(c in "0123456789ABCDEFabcdef" for c in nxt):
                try:
                    return parse_deliver(nxt)
                except ValueError as e:
                    return {"error": str(e), "pdu": nxt}
            break
        return {"error": "no PDU line", "raw": txt}
    return {"error": "no +CMGR", "raw": txt}


SEEN = set()
INBOX_LOCK = threading.Lock()


def _cpms(at):
    """从 AT+CPMS? 取 (mem1, [有短信的存储...])。

    mem1 才是 CMGL / CMGR / CMGD 作用的那个存储，另外两个只是配额。
    """
    r = at.cmd("AT+CPMS?", 3.0).decode(errors="replace")
    mem1 = None
    pending = []
    for line in r.splitlines():
        line = line.strip()
        if not line.startswith("+CPMS:"):
            continue
        f = [x.strip().strip('"') for x in line[6:].split(",")]
        for i in range(0, len(f) - 2, 3):
            mem, used = f[i], f[i + 1]
            if not mem:
                continue
            if mem1 is None:
                mem1 = mem
            if used.isdigit() and int(used) > 0 and mem not in pending:
                pending.append(mem)
    return mem1, pending


def _sweep(at):
    """把当前 mem1 里的 DELIVER 全部入库并删槽位，返回新增条数。"""
    r = at.cmd("AT+CMGL=4", 8.0)
    if not r:
        return 0
    lines = [ln.strip() for ln in r.decode(errors="replace").splitlines()]
    got = 0
    for i, line in enumerate(lines):
        if not line.startswith("+CMGL:"):
            continue
        idx = line[6:].split(",")[0].strip()
        pdu = ""
        for nxt in lines[i + 1:]:
            if not nxt:
                continue
            if len(nxt) >= 10 and all(c in "0123456789ABCDEFabcdef" for c in nxt):
                pdu = nxt.upper()
            break
        if not pdu:
            continue
        if pdu in SEEN:
            if idx.isdigit():
                at.cmd_ok("AT+CMGD=%s" % idx)   # 已入库但上次没删掉，补删
            continue
        try:
            m = parse_deliver(pdu)
        except ValueError:
            continue
        m["dir"] = "in"
        m["pdu"] = pdu
        # 收到的时刻在这里定一次。以前只有 store_add 的 setdefault 会补，
        # 而长短信是先把分片丢进 CONCAT、最后由 concat_merge 用
        # parts[0].get("ts_local") 拼回去——那份内存副本从来没经过 store_add，
        # 于是合并出来的记录 ts_local=None：界面上按时间排序时它排到最后、
        # 未读数也不算，表现就是「通知弹了，界面里找不到」。
        m["ts_local"] = time.strftime("%Y-%m-%d %H:%M:%S")
        SEEN.add(pdu)
        got += 1
        if m.get("concat"):
            state, merged = concat_absorb(m)
            if state == "done":
                log("收到长短信 %s: %s" % (merged.get("peer"), merged.get("text")))
                notify_new(merged)
            else:
                log("长短信分片 %s %d/%d" % (m.get("peer"),
                                          m["concat"][2], m["concat"][1]))
        else:
            store_add(m)
            log("收到 %s: %s" % (m.get("peer"), m.get("text")))
            notify_new(m)
        if idx.isdigit():
            at.cmd_ok("AT+CMGD=%s" % idx)
    return got


def poll_inbox(at):
    """主动扫一遍模组存储，把没入过库的 DELIVER 收下来。

    M359 实测：这个固件有时把短信直接写进 ME 存储却**不发 +CMTI**
    （00:04:46 那条就是），只靠 URC 会漏。按 PDU 去重，入完就删槽位。

    M414：CMGL / CMGR / CMGD **只作用于 AT+CPMS 选中的 mem1**，而开机后 mem1
    是 SIM（SR，0 条），短信却存在 ME 里——于是永远扫到 0 条，用户在等的那条
    回复在 ME 索引 0 躺了几个小时。现在按 AT+CPMS? 报的用量逐个存储扫一遍，
    扫完把 mem1 还原，免得影响别的客户端（ModemManager 也会读这个口）。

    AT 口现在由 lmi-atd 共享，别的客户端（ModemManager、minicom）可能把
    CMGF 留在文本模式，那样 CMGL 返回的是文本而不是 PDU。每次扫之前显式
    切回 PDU 模式，代价只是一条命令。
    """
    with INBOX_LOCK:
        at.cmd_ok("AT+CMGF=0", 3.0)
        mem1, pending = _cpms(at)
        targets = ([mem1] if mem1 else []) + [m for m in pending if m != mem1]
        got = 0
        for mem in targets:
            at.cmd_ok('AT+CPMS="%s"' % mem, 3.0)
            got += _sweep(at)
        if mem1:
            at.cmd_ok('AT+CPMS="%s"' % mem1, 3.0)
        return got


def publish_signal(at):
    """把 AT+CSQ 的结果写到 SIGNAL_FILE，给状态栏的蜂窝指示器读。

    Plasma Mobile 的 `SignalStrengthInfo` 走 ModemManager，而 MM 初始化时要占
    AT 口，口被本 daemon 独占 → MM 的 modem 停在 disabled、signal 恒为 0，
    状态栏就是一个空格子。这里把模组自己报的值吐出来，指示器在那条路走不通时回退。
    文件格式：`<rssi> <ber>`，rssi 0–31，99 = 未知。
    """
    r = at.cmd("AT+CSQ", 3.0)
    m = re.search(rb"\+CSQ:\s*(\d+)\s*,\s*(\d+)", r)
    if not m:
        return
    try:
        tmp = SIGNAL_FILE + ".tmp"
        with open(tmp, "w") as f:
            f.write("%s %s\n" % (m.group(1).decode(), m.group(2).decode()))
        os.replace(tmp, SIGNAL_FILE)
    except OSError:
        pass


def urc_loop(at):
    """订阅 lmi-atd 的 URC 通道：+CMTI 一到就处理，不用等 30 s 轮询。"""
    while True:
        s = None
        try:
            s = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
            s.settimeout(90)
            s.connect(AT_SOCK)
            s.sendall(b'{"op":"subscribe"}\n')
            for line in s.makefile("r"):
                try:
                    msg = json.loads(line)
                except ValueError:
                    continue
                urc = msg.get("urc")
                if urc:
                    _absorb_cmti(at, (urc + "\r\n").encode())
        except (OSError, ValueError):
            time.sleep(2)
        finally:
            if s is not None:
                try:
                    s.close()
                except OSError:
                    pass


def do_daemon():
    """常驻：通过 lmi-atd 用 AT 口（或直连），收 +CMTI，解码入库，提供 socket。"""
    if os.path.exists(SOCK):
        try:
            os.unlink(SOCK)
        except OSError:
            pass
    srv = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    srv.bind(SOCK)
    os.chmod(SOCK, 0o666)
    srv.listen(16)
    srv.setblocking(False)

    at = AtPort() if DIRECT else AtClient()
    n_fold = migrate_old_fragments()
    if n_fold:
        log("把 %d 组旧版分片记录折叠成整条" % n_fold)
    n_id = store_ids_fix()
    if n_id:
        log("给 %d 条老记录补了 id" % n_id)
    n_wait = concat_restore()
    SEEN.update(store_pdus())
    log("daemon 启动（%s %s），已入库 %d 条，待拼接 %d 组" % (
        "直连" if DIRECT else "中继", AT_DEV if DIRECT else AT_SOCK,
        len(SEEN), n_wait))
    if not DIRECT:
        threading.Thread(target=urc_loop, args=(at,), daemon=True).start()
    next_poll = 0.0
    next_open = 0.0
    next_cnmi = 0.0
    while True:
        # 模组没枚举/AT 口打不开时**不能挡住 socket**：list/status 只读本地存储，
        # 图形前端要能在模组挂掉的时候照常显示历史消息并报「模组离线」。
        # 直连时每次只给 2 s 预算去开，失败后退避 10 s，期间照常 select。
        if DIRECT and not at.alive() and time.time() >= next_open:
            log("打开 AT 口…")
            if at.open(timeout=2):
                log("AT 就绪，初始化")
                do_init(at)
                at.cmd_ok("AT+CNMI=2,1,0,0,0")
                next_poll = 0.0
            else:
                log("AT 口打不开，10 s 后重试")
                next_open = time.time() + 10
                try:
                    os.unlink(SIGNAL_FILE)   # 别让状态栏继续显示旧信号
                except OSError:
                    pass

        fd = getattr(at, "fd", None)
        watch = [srv] if fd is None else [srv, fd]
        r, _, _ = select.select(watch, [], [], 0.5)
        for s in r:
            if s is srv:
                # 一次把排队的连接全收掉：handle_client 里 do_send 会占住
                # 60–95 s，期间后来的连接只能排队，backlog 满了 connect 会
                # 直接 EAGAIN（图形前端就是这么被卡住的）。
                while True:
                    try:
                        conn, _ = srv.accept()
                    except BlockingIOError:
                        break
                    handle_client(conn, at)
            elif fd is not None and s == fd:
                data = at.drain(0.05)
                if data:
                    on_at_data(at, data)

        # +CMTI 不可靠，每 30 s 主动扫一次存储兜底；顺手刷新信号给状态栏
        if time.time() >= next_poll and at.alive():
            try:
                poll_inbox(at)
                publish_signal(at)
            except (OSError, IOError):
                at.close()
            next_poll = time.time() + 30

        # 模组复位会把 CNMI 冲回 0,0,0,0,0，此后来信全部静默丢弃（见
        # cnmi_intact）。5 min 校一次，只在跑偏时才写，顺便留一行日志。
        if time.time() >= next_cnmi and at.alive():
            try:
                if not cnmi_intact(at):
                    log("CNMI 被复位了，重新设为 2,1,0,0,0")
                    at.cmd_ok("AT+CNMI=2,1,0,0,0")
                next_cnmi = time.time() + 300
            except (OSError, IOError):
                at.close()

        # 缺片的长短信不能无限等着：超时就按分片留在库里
        if CONCAT:
            try:
                concat_expire()
            except OSError:
                pass


def _absorb_cmti(at, data):
    """把一段 AT 流里的 +CMTI 处理掉。

    发送期间到达的新短信会混在 +CMGS 的响应里，不走主循环的 on_at_data，
    不在这里捞一遍就丢了（M359）。走中继时 CMTI 还会从订阅通道再来一次，
    所以入库前按 PDU 去重。

    URC 里那个存储名不单独用了：这个固件会把短信存进 ME 却不发 +CMTI，
    而 CMGR / CMGD 只认当前 mem1，按索引逐条读很容易读错存储（M414）。
    统一交给 poll_inbox 扫全部存储。
    """
    if "+CMTI:" in data.decode(errors="replace"):
        log("新短信指示")
        poll_inbox(at)


def on_at_data(at, data):
    _absorb_cmti(at, data)


def handle_client(conn, at):
    try:
        conn.settimeout(5)
        buf = b""
        while not buf.endswith(b"\n"):
            d = conn.recv(4096)
            if not d:
                return
            buf += d
        req = json.loads(buf.decode())
        cmd = req.get("cmd")
        if cmd == "send":
            res = do_send(at, req["to"], req["text"], smsc=req.get("smsc"))
        elif cmd == "list":
            res = {"ok": True, "messages": store_list(int(req.get("n", 20)))}
        elif cmd == "read":
            res = do_read(at, int(req["idx"]))
        elif cmd == "status":
            res = {"ok": True, "at": at.dev, "alive": at.alive(),
                   # present 区分「模组没枚举」和「枚举了但 AT 不通」——
                   # 前者要重新 bring-up，后者只需复位模组。
                   "present": os.path.exists(at.dev)}
        elif cmd == "delete":
            peer = (req.get("peer") or "").strip() or None
            ids = req.get("ids") or ([req["id"]] if req.get("id") else [])
            res = {"ok": True, "removed": store_delete(ids=ids, peer=peer)}
        elif cmd == "delete-slot":
            idx = str(int(req["idx"]))
            ok = at.cmd_ok("AT+CMGD=%s" % idx)
            res = {"ok": ok, "removed": 1 if ok else 0}
        elif cmd == "recover":
            res = do_recover(at)
        else:
            res = {"ok": False, "error": "unknown cmd"}
        conn.sendall((json.dumps(res, ensure_ascii=False) + "\n").encode())
    except Exception as e:
        try:
            conn.sendall((json.dumps({"ok": False, "error": str(e)}) + "\n").encode())
        except OSError:
            pass
    finally:
        conn.close()


def log(msg):
    sys.stderr.write("%s %s\n" % (time.strftime("%H:%M:%S"), msg))
    sys.stderr.flush()


def client(req):
    s = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    s.settimeout(300)
    s.connect(SOCK)
    s.sendall((json.dumps(req) + "\n").encode())
    data = b""
    while not data.endswith(b"\n"):
        d = s.recv(4096)
        if not d:
            break
        data += d
    s.close()
    return json.loads(data.decode())


def _split_smsc(args):
    """从参数里摘出 --smsc=...，返回 (剩下的位置参数, 最终 smsc 或 None)。"""
    pos, smsc = [], None
    for a in args:
        if a.startswith("--smsc="):
            smsc = a.split("=", 1)[1]
        else:
            pos.append(a)
    return pos, resolve_smsc(smsc)


def _delete_req(args):
    """把 delete 的参数翻成 socket 请求。"""
    if not args:
        return None
    a = args[0]
    if a in ("--peer", "--id") and len(args) > 1:
        return {"cmd": "delete", "peer": args[1]} if a == "--peer" \
            else {"cmd": "delete", "id": args[1]}
    if a == "--modem" and len(args) > 1 and args[1].isdigit():
        return {"cmd": "delete-slot", "idx": int(args[1])}
    if a.isdigit():                      # 老写法 delete <索引>：模组槽位
        return {"cmd": "delete-slot", "idx": int(a)}
    return None


def main(argv):
    if len(argv) < 2:
        print(__doc__)
        return 1
    cmd = argv[1]

    if cmd == "daemon":
        do_daemon()
        return 0

    if cmd in ("send", "list", "status", "read", "recover", "delete"):
        if os.path.exists(SOCK):
            if cmd == "send":
                pos, smsc = _split_smsc(argv[2:])
                if len(pos) < 2:
                    print("用法: lmi-sms send <号码> <文本> [--smsc=+86...]")
                    return 1
                req = {"cmd": "send", "to": pos[0], "text": pos[1]}
                if smsc:
                    req["smsc"] = smsc
                print(json.dumps(client(req), ensure_ascii=False, indent=2))
            elif cmd == "list":
                n = int(argv[2]) if len(argv) > 2 and argv[2].isdigit() else 20
                show_id = "--ids" in argv
                r = client({"cmd": "list", "n": n})
                for m in r.get("messages", []):
                    prefix = "%-8s " % (m.get("id") or "--------") if show_id else ""
                    print("%s%s  %-4s %-18s %s" % (prefix, m.get("ts_local", "?"),
                                                   m.get("dir", "?"),
                                                   m.get("peer", "?"), m.get("text", "")))
            elif cmd == "read":
                print(json.dumps(client({"cmd": "read", "idx": int(argv[2])}),
                                 ensure_ascii=False, indent=2))
            elif cmd == "delete":
                req = _delete_req(argv[2:])
                if req is None:
                    print("用法: lmi-sms delete --peer <号码> | --id <id> | --modem <索引>")
                    return 1
                print(json.dumps(client(req), ensure_ascii=False, indent=2))
            elif cmd == "recover":
                print(json.dumps(client({"cmd": "recover"}),
                                 ensure_ascii=False, indent=2))
            else:
                print(json.dumps(client({"cmd": "status"}), ensure_ascii=False))
            return 0

        # 没有 daemon：优先走中继（lmi-atd），它不在才自己开串口（离线排障）。
        # 自己开串口时**必须**没有 lmi-atd 在跑，否则两边抢同一个 rx 队列。
        if not DIRECT and os.path.exists(AT_SOCK):
            at = AtClient()
            if not at.alive():
                print("lmi-atd 不可用: %s" % AT_SOCK)
                return 1
        else:
            at = AtPort()
            if not at.open():
                print("AT 口打不开: %s" % AT_DEV)
                return 1
            do_init(at)
        if cmd == "send":
            pos, smsc = _split_smsc(argv[2:])
            if len(pos) < 2:
                print("用法: lmi-sms send <号码> <文本> [--smsc=+86...]")
                return 1
            print(json.dumps(do_send(at, pos[0], pos[1], smsc=smsc), ensure_ascii=False, indent=2))
        elif cmd == "list":
            show_id = "--ids" in argv
            for m in store_list(int(argv[2]) if len(argv) > 2 and argv[2].isdigit() else 20):
                prefix = "%-8s " % (m.get("id") or "--------") if show_id else ""
                print("%s%s  %-4s %-18s %s" % (prefix, m.get("ts_local", "?"),
                                               m.get("dir", "?"), m.get("peer", "?"),
                                               m.get("text", "")))
        elif cmd == "delete":
            req = _delete_req(argv[2:])
            if req is None:
                print("用法: lmi-sms delete --peer <号码> | --id <id> | --modem <索引>")
                return 1
            if "idx" in req:
                ok = at.cmd_ok("AT+CMGD=%s" % req["idx"])
                print(json.dumps({"ok": ok}, ensure_ascii=False, indent=2))
            else:
                n = store_delete(ids=req.get("ids"), peer=req.get("peer"))
                print(json.dumps({"ok": True, "removed": n}, ensure_ascii=False, indent=2))
        elif cmd == "read":
            print(json.dumps(do_read(at, int(argv[2])), ensure_ascii=False, indent=2))
        elif cmd == "recover":
            print(json.dumps(do_recover(at), ensure_ascii=False, indent=2))
        else:
            print("at=%s alive=%s" % (at.dev, at.alive()))
        return 0

    if cmd == "pdu":
        # 离线自测：lmi-sms pdu <号码> <文本> [--smsc=+86...]
        pos, smsc = _split_smsc(argv[2:])
        pdu, n = build_submit(pos[0], pos[1], smsc=smsc)
        print("PDU=%s  TPDU_LEN=%d" % (pdu.hex().upper(), n))
        return 0
    if cmd == "decode":
        print(json.dumps(parse_deliver(argv[2]), ensure_ascii=False, indent=2))
        return 0

    print(__doc__)
    return 1


if __name__ == "__main__":
    sys.exit(main(sys.argv))
