#!/bin/bash
# 把新内核刷进 boot_b（enuma，A/B 双系统，_b 是 Linux）。
#
#   ./reflash-bootb.sh <Image.gz> [dtb]
#
# 关键点（2026-12-06 踩过两次）：
#
#   1. 这个 boot 的 kernel 段是 **gzip(Image) + DTB 拼接**，不是裸 Image
#      也不是纯 gz。Android v0 boot 把设备树直接跟在压缩内核后面，bootloader
#      不单独加载 DTB。只换 gz 而丢掉尾部 DTB，内核找不到设备树，开机停住
#      直接进 fastboot。本脚本用 rebootimg.py 自动保留原 DTB（或换新 dtb）。
#
#   2. cmdline 必须从 boot 头继承，不能用 /proc/cmdline。那边是 bootloader
#      注入 androidboot.* 之后的串，写回 boot 头会叠加一层，同样起不来。
#
#   3. 打包好先解回来逐项比对（kernel 段、dtb、ramdisk、cmdline），再写；
#      写之前把整块 boot_b 备份到 /root。
#
# 用法（在平板上，root）：
#   /root/reflash-bootb.sh /root/Image.new.gz
#   /root/reflash-bootb.sh /root/Image.new.gz /root/enuma.dtb
set -e

SRC=${1:?用法: $0 <Image.gz> [dtb]}
DTB=${2:-}
TOOLS=$(dirname "$0")
W=/tmp/reflash
DEV=/dev/disk/by-partlabel/boot_b

[ -f "$SRC" ] || { echo "missing $SRC"; exit 1; }
head -c2 "$SRC" | od -An -tx1 | grep -q "1f 8b" || {
    echo "ABORT: $SRC 不是 gzip（要 Image.gz，不是裸 Image）"; exit 1; }

rm -rf "$W"; mkdir -p "$W"

# 新内核必须带 link_down_recover（本次刷机的目的）；解出来查字符串
zcat "$SRC" > "$W/Image.raw" 2>/dev/null || { echo "ABORT: $SRC 解压失败"; exit 1; }
strings "$W/Image.raw" | grep -q link_down_recover || {
    echo "ABORT: 内核里没有 link_down_recover"; exit 1; }
echo "kernel: $(stat -c%s "$SRC") gz -> $(stat -c%s "$W/Image.raw") raw, has link_down_recover"

dd if=$DEV of=$W/old.img bs=1M status=none

if [ -n "$DTB" ]; then
    python3 "$TOOLS/rebootimg.py" "$W/old.img" "$SRC" "$W/new.img" "$DTB"
else
    python3 "$TOOLS/rebootimg.py" "$W/old.img" "$SRC" "$W/new.img"
fi

# rebootimg.py 内部已断言 kernel/dtb/ramdisk/cmdline 一致；这里再补总大小检查
sz=$(stat -c%s $W/new.img)
part=$(blockdev --getsize64 $DEV)
[ "$sz" -le "$part" ] || { echo "ABORT: image $sz > partition $part"; exit 1; }
echo "image $sz bytes <= partition $part"

cp $W/old.img /root/boot_b.prev-$(date +%Y%m%d%H%M%S).img
dd if=$W/new.img of=$DEV bs=1M conv=fsync status=none
sync
echo "written. md5 of new image: $(md5sum $W/new.img | cut -d' ' -f1)"
echo "backup: /root/boot_b.prev-*.img"
echo "reboot to test"
