#!/bin/sh
# Create a virtual USB tty pair for ModemManager.
#
# ModemManager only enumerates tty devices that udev knows about, so the pty
# lmi-atd normally exposes is invisible to it.  dummy_hcd gives us a virtual
# UDC; an ACM function bound to it shows up as /dev/ttyGS* on the gadget side
# and /dev/ttyACM* on the (virtual) host side.  lmi-atd bridges the ttyGS side,
# ModemManager opens the ttyACM side.
#
# Idempotent: running it again is a no-op.
set -e

MODDIR=/lib/modules/$(uname -r)
insmod_quiet() {
    modprobe "$1" 2>/dev/null && return 0
    for p in $(find "$MODDIR" -name "$1.ko" 2>/dev/null); do
        insmod "$p" 2>/dev/null && return 0
    done
    return 1
}

insmod_quiet dummy_hcd || { echo "跳过：内核没有 CONFIG_USB_DUMMY_HCD"; exit 0; }
insmod_quiet cdc_acm || true

G=/sys/kernel/config/usb_gadget/lmi-at
if [ -d "$G" ] && [ -n "$(cat "$G/UDC" 2>/dev/null)" ]; then
    echo "gadget 已存在"
else
    mkdir -p "$G"
    echo 0x1d6b > "$G/idVendor"
    echo 0x0104 > "$G/idProduct"
    echo 0x0100 > "$G/bcdDevice"
    mkdir -p "$G/strings/0x409"
    echo lmi-at-0001 > "$G/strings/0x409/serialnumber"
    echo lmi > "$G/strings/0x409/manufacturer"
    echo "AT relay" > "$G/strings/0x409/product"
    mkdir -p "$G/configs/c.1/strings/0x409"
    echo acm > "$G/configs/c.1/strings/0x409/configuration"
    mkdir -p "$G/functions/acm.LMIAT"
    [ -L "$G/configs/c.1/acm.LMIAT" ] || ln -s "$G/functions/acm.LMIAT" "$G/configs/c.1/"
    echo dummy_udc.0 > "$G/UDC"
fi

# ttyGS 编号由 configfs 在 bind 时分配，console gadget 和我们这个会互换
# （重启后我们的可能是 ttyGS0 也可能是 ttyGS1），只能按 acm 的 port_num 认，
# 不能靠猜“ttyGS0 是 console、下一个是我们的”。猜错时 getty 和 lmi-atd 会
# 各自抢到对方的 tty：MM 的 AT 探测打到 login shell，AT 流量进了串口控制台。
PN=$(cat "$G/functions/acm.LMIAT/port_num" 2>/dev/null)
NEW=/dev/ttyGS${PN}
for i in $(seq 1 30); do
    [ -e "$NEW" ] && break
    sleep 0.2
done
if [ -z "$PN" ] || [ ! -e "$NEW" ]; then
    echo "找不到 lmi-at 的 ttyGS 设备（port_num=${PN:-?}）"; exit 1
fi
ln -sf "$NEW" /dev/lmi-at-tty
echo "tty pair: $NEW <-> /dev/ttyACM0"

# ModemManager 只应该看到主机侧
cat > /etc/udev/rules.d/99-lmi-at.rules <<'EOF'
# AT 口由 lmi-atd 独占，MM 必须忽略真实端口
SUBSYSTEM=="wwan", KERNEL=="wwan0at0", ENV{ID_MM_DEVICE_IGNORE}="1"
# 只让 MM 看到主机侧（ttyACM），gadget 侧（ttyGS）是 lmi-atd 在读写
SUBSYSTEM=="tty", KERNEL=="ttyGS*", ENV{ID_MM_DEVICE_IGNORE}="1"
# dummy_hcd 是虚拟 UDC，MM 1.24 的 strict 过滤器默认 "virtual devices
# forbidden"，ID_MM_CANDIDATE 不够；只有 ID_MM_DEVICE_PROCESS（显式白名单）
# 能短路掉 virtual 规则，让 MM 去探这个 tty。
SUBSYSTEM=="tty", KERNEL=="ttyACM*", ENV{ID_MM_DEVICE_PROCESS}="1", ENV{ID_MM_CANDIDATE}="1"
EOF
udevadm control --reload-rules
udevadm trigger --subsystem-match=wwan --subsystem-match=tty || true
