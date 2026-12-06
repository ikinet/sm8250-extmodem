#!/bin/bash
# Build the current out/m1 Image into an MBKP boot image and flash it to lmi.
# Usage: flash-modem-kernel.sh <tag>
#        FAST=1 flash-modem-kernel.sh <tag>   实验镜像：普通 boot（无 shim/菜单）+ 屏蔽无关服务
# 设备在 fastboot 时直接走 fastboot flash，否则走 ssh+dd。
set -euo pipefail
TAG="${1:?用法: flash-modem-kernel.sh <tag>}"
HERE=$(cd "$(dirname "$(readlink -f "$0")")" && pwd)
SM_ROOT=$(cd "$HERE/../../.." && pwd)
# shellcheck disable=SC1090
. "$SM_ROOT/scripts/lib/device.sh" || exit 1
DEV=$SSH_TARGET
PACK=/tmp/lmi-sbl/pack
PACKER=/home/jin/CodeBuddy/home/jin/y700/armadaos-freedom/devices/lenovo-tb323fu/boot/MultiBootKernelPatcher/output/MultiBootKernelPatcher
IMAGE=$KERNEL_SRC/out/m1/arch/arm64/boot/Image
OUT=$DEV_ROOT/images/dualboot/boot-$DEV_NAME-modem-$TAG.img
SSH="ssh -o ConnectTimeout=5 -o StrictHostKeyChecking=no -o UserKnownHostsFile=/dev/null -o LogLevel=ERROR"

# Boot is 91 s of userspace and none of it is needed to run the Sahara loader:
#   dev-zram0.swap       34 s  waits for a /dev/zram0 that never appears
#   lmi-wifi-mac.service 30 s  sets the WiFi MAC
# Masking them on the kernel command line leaves the rootfs untouched, so a
# normal boot image still behaves exactly as before. lmi-serial-getty stays: it
# is the only way in if USB networking ever fails to come up.
FAST_CMDLINE="androidboot.hardware=qcom androidboot.usbcontroller=a600000.dwc3 cgroup.memory=nokmem,nosocket earlycon=msm_geni_serial,0xa90000 kpti=off reboot=panic_warm swiotlb=2048 console=ttyGS0 loglevel=7 quiet systemd.unit=multi-user.target systemd.mask=dev-zram0.swap systemd.mask=lmi-wifi-mac.service"

# 精简 initramfs v3（无菜单，按 UUID 找 root 后 switch_root，约 1 s）和构建出的 dtb。
FAST_INITRD=$PACK/Image-03-Blob
FAST_DTB=$PACK/Image-02-DTB

# The pack's dtb is a snapshot from 2026-11-22; every dtb change since then
# (e.g. the IPA node) would silently not reach the device.  Prefer the dtb this
# tree just built when it exists -- it is the same DTS, only newer.
BUILT_DTB=$KERNEL_SRC/out/m1/arch/arm64/boot/dts/qcom/sm8250-xiaomi-lmi.dtb
[ -f "$BUILT_DTB" ] && FAST_DTB=$BUILT_DTB

[ -f "$IMAGE" ] || { echo "找不到 $IMAGE"; exit 1; }
cp "$IMAGE" "$PACK/Image-01-Linux"

if [ "${FAST:-0}" = "1" ]; then
    # 普通 boot 镜像：没有 MBKP shim，内核拿到的就是下面这条 cmdline，
    # 所以 systemd.mask= 这类只在本次启动生效的开关才有地方放，也没有菜单要等。
    # 参数照抄 installer 镜像（mkbootimg + 同样的 offsets/os_version），不补齐分区。
    gzip -9 -n -c "$IMAGE" > /tmp/lmi-sbl/fast-kernel.gz
    mkbootimg --kernel /tmp/lmi-sbl/fast-kernel.gz \
        --ramdisk "$FAST_INITRD" --dtb "$FAST_DTB" \
        --base 0x00000000 --kernel_offset 0x00008000 \
        --ramdisk_offset 0x01000000 --second_offset 0x00000000 \
        --tags_offset 0x00000100 --dtb_offset 0x01f00000 \
        --pagesize 4096 --header_version 2 \
        --os_version 16.0.0 --os_patch_level 2026-06 \
        --cmdline "$FAST_CMDLINE" -o "$OUT"
    echo "== FAST: 普通 boot 镜像 $(stat -c %s "$OUT") 字节（无 shim/菜单）"
else
    ( cd "$PACK" && "$PACKER" modem-sbl.cfg >/dev/null )
    python3 "$DEV_ROOT/scripts/repack-mbkp-boot.py" "$PACK/modem-sbl-container" "$OUT" | tail -4
fi

SHA=$(sha256sum "$OUT" | cut -d' ' -f1)
echo "== $OUT sha256=$SHA"

if timeout 5 fastboot devices 2>/dev/null | grep -q fastboot; then
    echo "== 设备在 fastboot：fastboot flash boot"
    timeout 180 fastboot flash boot "$OUT"
    echo "== fastboot reboot"
    timeout 30 fastboot reboot || true
    exit 0
fi

scp -o ConnectTimeout=5 -o LogLevel=ERROR "$OUT" $DEV:/tmp/boot-flash.img
REMOTE=$($SSH $DEV 'sha256sum /tmp/boot-flash.img' | cut -d' ' -f1)
[ "$REMOTE" = "$SHA" ] || { echo "传输校验失败: $REMOTE"; exit 2; }
echo "== 传输校验通过，写入 boot 分区"
$SSH $DEV 'dd if=/tmp/boot-flash.img of=/dev/disk/by-partlabel/boot bs=4M conv=fsync 2>&1 | tail -1; sync; rm -f /tmp/boot-flash.img'
SIZE=$(stat -c %s "$OUT")
if [ "${FAST:-0}" = "1" ]; then
    # 普通镜像不补到分区大小，只能回读前 SIZE 字节来比。
    BACK=$($SSH $DEV "dd if=/dev/disk/by-partlabel/boot bs=4096 count=$(( (SIZE + 4095) / 4096 )) 2>/dev/null | head -c $SIZE | sha256sum | cut -d' ' -f1")
else
    BACK=$($SSH $DEV 'sha256sum /dev/disk/by-partlabel/boot' | cut -d' ' -f1)
fi
[ "$BACK" = "$SHA" ] || { echo "回读校验失败: $BACK"; exit 3; }
echo "== 回读校验通过 ($BACK)"
