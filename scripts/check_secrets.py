#!/usr/bin/env python3
"""发布前的脱敏检查：真实手机号 / IMEI / IMSI / ICCID / MAC / 私钥 / token。

允许的替换值（见 AGENTS.md）：
    手机号  13800138000 / 13900139000 / 13700137000
    IMEI    866212000000000（lmi）/ 860536000000000（enuma）
    IMSI    460000000000000
    ICCID   89860000000000000000
    MAC     本地管理位为 1 的地址（02:00:00:00:00:01 这种），不是真实设备

运营商短信中心号码不查：它是公开的运营商数据，而且
devices/<dev>/device.conf 里需要真实值才能发短信。

用法：scripts/check_secrets.py [文件...]（默认 git ls-files）
"""
import re
import subprocess
import sys

PHONE = re.compile(r"(?<!\d)1[3-9]\d{9}(?!\d)")
IMSI = re.compile(r"(?<!\d)460\d{12,14}(?!\d)")
# IMEI 是 15 位纯数字，TAC 前两位基本都是 8x / 9x。只认这种开头，
# 免得把时间戳、寄存器值这类 15 位数字当成号码。
IMEI = re.compile(r"(?<!\d)(?:8\d|9\d)\d{13}(?!\d)")
ICCID = re.compile(r"(?<!\d)89\d{17,19}(?!\d)")
MAC = re.compile(r"\b[0-9a-fA-F]{2}(?::[0-9a-fA-F]{2}){5}\b")
KEY = re.compile(r"BEGIN (?:[A-Z]+ )?PRIVATE KEY")
SECRET = re.compile(r"(?:token|api[_-]?key|secret)\s*[:=]\s*[A-Za-z0-9_/-]{16,}",
                    re.IGNORECASE)

OK_PHONE = {"13800138000", "13900139000", "13700137000"}
OK_IMSI = {"460000000000000"}
OK_IMEI = {"866212000000000", "860536000000000", "860000000000000"}
OK_ICCID = {"89860000000000000000"}
OK_MAC = {
    "00:00:00:00:00:00",        # 全零 = 未设置，不是设备地址
    "01:00:00:00:00:02",        # 02:00:00:00:00:01 按小端反转得到的蓝牙地址，
                                # 文档里用来说明「地址是 WLAN MAC 的字节反转」
}

# 长串十六进制是 PDU / 寄存器 dump，里面的数字是编码不是号码。
HEX_RUN = re.compile(r"[0-9A-Fa-f]{40,}")


def is_local_mac(mac: str) -> bool:
    """本地管理位（第一个字节的 bit1）为 1 -> 不是真实设备地址。"""
    return bool(int(mac.split(":")[0], 16) & 0x02)


def files_from_git() -> list:
    out = subprocess.run(["git", "ls-files"], capture_output=True, text=True)
    return [line for line in out.stdout.splitlines() if line]


def scan(paths):
    problems = []
    for path in paths:
        try:
            with open(path, "rb") as f:
                blob = f.read()
        except OSError:
            continue
        if b"\0" in blob[:4096]:        # 二进制，跳过
            continue
        text = blob.decode("utf-8", errors="replace")
        for lineno, line in enumerate(text.splitlines(), 1):
            where = "%s:%d" % (path, lineno)
            if not HEX_RUN.search(line):        # 十六进制 dump 只查私钥/凭据
                for m in PHONE.finditer(line):
                    if m.group() not in OK_PHONE:
                        problems.append((where, "手机号", m.group()))
                for m in IMSI.finditer(line):
                    if m.group() not in OK_IMSI:
                        problems.append((where, "IMSI", m.group()))
                for m in IMEI.finditer(line):
                    if m.group() not in OK_IMEI:
                        problems.append((where, "IMEI", m.group()))
                for m in ICCID.finditer(line):
                    if m.group() not in OK_ICCID:
                        problems.append((where, "ICCID", m.group()))
            for m in MAC.finditer(line):
                if m.group() not in OK_MAC and not is_local_mac(m.group()):
                    problems.append((where, "MAC", m.group()))
            if KEY.search(line):
                problems.append((where, "私钥", KEY.search(line).group()))
            if SECRET.search(line):
                problems.append((where, "凭据", SECRET.search(line).group()[:24] + "…"))
    return problems


def main(argv):
    paths = argv[1:] or files_from_git()
    problems = scan(paths)
    if not problems:
        print("check-secrets: ok（%d 个文件）" % len(paths))
        return 0
    for where, kind, value in problems:
        print("  [%s] %s  %s" % (kind, where, value), file=sys.stderr)
    print("", file=sys.stderr)
    print("替换值：手机号 13800138000 / IMEI 866212000000000 / IMSI 460000000000000 / "
          "ICCID 89860000000000000000 / MAC 02:00:00:00:00:01", file=sys.stderr)
    return 1


if __name__ == "__main__":
    sys.exit(main(sys.argv))
