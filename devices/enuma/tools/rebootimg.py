#!/usr/bin/env python3
"""只替换 Android boot 镜像（header v0）里的内核，其余原样保留。

这个 boot 的 kernel 段不是一个裸 gz，而是 **gzip(Image) + DTB 拼接**：
Android v0 boot 把设备树直接跟在压缩内核后面，bootloader 不单独加载 DTB。
2026-12-06 第一次重刷只换了 gz、把后面的 DTB 丢了，内核找不到设备树，
开机停住进了 fastboot——这是关键。

    ./rebootimg.py old_boot.img new_Image.gz out_boot.img [new.dtb]

- 新 gz 必须是 gzip。
- DTB 默认从 old_boot.img 的 kernel 段尾部原样搬过来（这台机器本地编出来的
  和原镜像里的 md5 相同）；也可以传第 4 个参数用新 dtb。
- ramdisk、cmdline、地址、header、boot id 全部照抄。
- 新 kernel 段 = gz + dtb，整体按 4096 对齐补零。
"""
import hashlib
import struct
import sys
import zlib

PAGE = 4096
FDT_MAGIC = b"\xd0\x0d\xfe\xed"


def split_kernel_segment(seg):
    """kernel 段 -> (gz_bytes, dtb_bytes_or_b''). 按 gzip 流边界切。"""
    dec = zlib.decompressobj(16 + zlib.MAX_WBITS)
    dec.decompress(seg)
    gz_len = len(seg) - len(dec.unused_data)
    gz = seg[:gz_len]
    tail = seg[gz_len:]
    if tail and tail[:4] != FDT_MAGIC:
        raise SystemExit("kernel 段 gz 之后不是 FDT（%s）" % tail[:4].hex())
    return gz, tail


def main():
    if len(sys.argv) not in (4, 5):
        print("usage: rebootimg.py old_boot.img Image.gz out_boot.img [new.dtb]")
        return 2
    old_p, kern_p, out_p = sys.argv[1:4]
    dtb_p = sys.argv[4] if len(sys.argv) == 5 else None

    old = open(old_p, "rb").read()
    kern = open(kern_p, "rb").read()
    if old[:8] != b"ANDROID!":
        raise SystemExit("old is not an Android boot image")
    if kern[:2] != b"\x1f\x8b":
        raise SystemExit("new kernel is not gzip")

    (ksz, kaddr, rsz, raddr, ssz, saddr, tags, page) = struct.unpack(
        "<IIIIIIII", old[8:40])
    if page != PAGE:
        raise SystemExit("unexpected page size %d" % page)

    def sb(n):
        return (n + PAGE - 1) // PAGE * PAGE

    # 原 kernel 段：gz + 可能的 DTB
    old_kseg = old[PAGE:PAGE + ksz]
    old_gz, old_dtb = split_kernel_segment(old_kseg)

    dtb = open(dtb_p, "rb").read() if dtb_p else old_dtb
    if dtb and dtb[:4] != FDT_MAGIC:
        raise SystemExit("dtb is not FDT")
    print("old gz %d + dtb %d" % (len(old_gz), len(old_dtb)))
    print("new gz %d + dtb %d (%s)" % (
        len(kern), len(dtb),
        "from arg" if dtb_p else "kept from old boot"))

    new_seg = kern + dtb
    new_ksz = len(new_seg)

    r_old_len = sb(rsz)
    ramdisk = old[PAGE + sb(ksz):PAGE + sb(ksz) + r_old_len]
    rest = old[PAGE + sb(ksz) + r_old_len:]

    new_k = new_seg + b"\0" * (sb(new_ksz) - new_ksz)

    hdr = bytearray(old[:PAGE])
    struct.pack_into("<I", hdr, 8, new_ksz)

    out = bytes(hdr) + new_k + ramdisk + rest
    open(out_p, "wb").write(out)

    # ---- 自检 ----
    back = open(out_p, "rb").read()
    bk_ksz = struct.unpack("<I", back[8:12])[0]
    assert bk_ksz == new_ksz, (bk_ksz, new_ksz)
    bk_seg = back[PAGE:PAGE + new_ksz]
    bk_gz, bk_dtb = split_kernel_segment(bk_seg)
    assert bk_gz == kern, "gz mismatch"
    assert bk_dtb == dtb, "dtb mismatch"
    assert back[64:64 + 512] == old[64:64 + 512], "cmdline changed"
    assert back[PAGE + len(new_k):PAGE + len(new_k) + r_old_len] == ramdisk, \
        "ramdisk changed"

    # dtb 解出来要能被识别（total_size 字段自洽）
    if dtb:
        total = struct.unpack(">I", dtb[4:8])[0]
        assert total == len(dtb), "dtb total_size %d != %d" % (total, len(dtb))

    print("kernel seg %d -> %d bytes" % (ksz, new_ksz))
    print("gz md5 %s" % hashlib.md5(kern).hexdigest())
    print("dtb md5 %s" % hashlib.md5(dtb).hexdigest())
    print("cmdline kept: %r"
          % old[64:64 + 512].split(b"\0")[0].decode("latin1"))
    print("image %d -> %s" % (len(out), out_p))
    return 0


if __name__ == "__main__":
    sys.exit(main())
