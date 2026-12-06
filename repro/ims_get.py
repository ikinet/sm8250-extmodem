#!/usr/bin/env python3
"""repro/ims_get.py - 复现「该 SDX55M 固件 IMS 服务返回 InvalidOperation(70)」的坑。

不需要 qmicli，直接对 /dev/wwan0qmi1 发 QMUX 帧。只做两件事：
  1. CTL Allocate CID 拿到 IMS(0x12) 的 client id；
  2. 发 IMS Get IMS Services Enabled Setting (0x0090)。

期望输出（就是本文档记录的现象）：
    ims cid = ..
    ims 0x0090 -> res=1 err=70 (InvalidOperation)

如果某天这里变成 res=0，说明固件/MBN 变了，得回头查 Linux 侧调用方式。

帧格式（逐字节对齐 qmicli --verbose 的 RAW 抓包，见 docs/ims-qmi-sdx55m.md §2）：

    共同前缀： 01 | u16 len(=总长-1) | u8 qmux_flags | u8 svc | u8 cid
    CTL      ： 之后 txn(u16) msg(u16) tlvl(u16) TLVs           ← 无 qmi_flags
    其它服务 ： 之后 qmi_flags(1) txn(u16) msg(u16) tlvl(u16) TLVs

注意两个容易错的点：
  * CTL 的 txn 放高字节（0x0100 有应答，0x0001 无）；其它服务用普通 1,2,3。
  * Allocate 应答的 TLV 0x01 是两个字节 [svc, cid]，不是小端 u16。

用法：
    sudo python3 repro/ims_get.py [--dev /dev/wwan0qmi1] [--timeout 6]
"""

import argparse
import os
import select
import struct
import sys
import time

CTL = 0x00
IMS = 0x12          # qrtr-lookup: 18 = IMS settings service
MSG_ALLOC = 0x0022  # CTL Allocate CID
MSG_IMS_GET = 0x0090  # IMS Get IMS Services Enabled Setting

QMI_ERR_NAMES = {
    0: "Success",
    70: "InvalidOperation",
}


def log(*a):
    print(time.strftime("%H:%M:%S"), *a, flush=True)


def build_ctl(txn, msg, tlvs):
    body = b"".join(struct.pack("<BH", t, len(v)) + v for t, v in tlvs)
    qmi = struct.pack("<HHH", txn, msg, len(body)) + body
    return b"\x01" + struct.pack("<H", 5 + len(qmi)) + bytes([0x00, CTL, 0x00]) + qmi


def build_svc(svc, cid, txn, msg, tlvs):
    body = b"".join(struct.pack("<BH", t, len(v)) + v for t, v in tlvs)
    qmi = struct.pack("<BHHH", 0x00, txn, msg, len(body)) + body
    return b"\x01" + struct.pack("<H", 5 + len(qmi)) + bytes([0x00, svc, cid]) + qmi


def read_pkt(fd, timeout):
    end = time.time() + timeout
    while time.time() < end:
        r, _, _ = select.select([fd], [], [], 0.3)
        if not r:
            continue
        d = os.read(fd, 65536)
        if not d or d[0] != 0x01 or len(d) < 12:
            continue
        cflags, svc, cid = d[3], d[4], d[5]
        if svc == CTL:
            txn, msg, tl = struct.unpack("<HHH", d[6:12])
            off = 12
        else:
            txn, msg, tl = struct.unpack("<HHH", d[7:13])
            off = 13
        out = []
        while off + 3 <= len(d) and off + 3 <= (12 if svc == CTL else 13) + tl:
            t = d[off]
            ln = struct.unpack("<H", d[off + 1:off + 3])[0]
            out.append((t, d[off + 3:off + 3 + ln]))
            off += 3 + ln
        return txn, msg, svc, cid, out
    return None


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--dev", default="/dev/wwan0qmi1")
    ap.add_argument("--timeout", type=float, default=6.0)
    args = ap.parse_args()

    fd = os.open(args.dev, os.O_RDWR | os.O_EXCL | os.O_NOCTTY | os.O_NONBLOCK)
    try:
        # 1) Allocate CID for IMS, txn in high byte for CTL
        os.write(fd, build_ctl(0x0100, MSG_ALLOC, [(0x01, bytes([IMS]))]))
        p = read_pkt(fd, args.timeout)
        if not p:
            log("alloc ims: no response (device not in mission? wrong node?)")
            return 2
        cid = None
        for t, v in p[4]:
            if t == 0x01 and len(v) >= 2:
                cid = v[1]            # [svc, cid]
            if t == 0x02 and len(v) >= 4:
                res, err = struct.unpack("<HH", v[:4])
                if res != 0:
                    log("alloc ims failed: res=%d err=%d" % (res, err))
                    return 2
        if cid is None:
            log("alloc ims: no cid in response: %r" % (p,))
            return 2
        log("ims cid = %d" % cid)

        # 2) Get IMS Services Enabled Setting
        os.write(fd, build_svc(IMS, cid, 0x0001, MSG_IMS_GET, []))
        p = read_pkt(fd, args.timeout)
        if not p:
            log("ims 0x0090: no response")
            return 2
        res = err = None
        for t, v in p[4]:
            if t == 0x02 and len(v) >= 4:
                res, err = struct.unpack("<HH", v[:4])
        name = QMI_ERR_NAMES.get(err, "0x%04x" % (err or 0))
        log("ims 0x0090 -> res=%s err=%s (%s)" % (res, err, name))
        return 0 if (res, err) == (1, 70) else 1
    finally:
        os.close(fd)


if __name__ == "__main__":
    sys.exit(main())
