#!/bin/sh
# agetty 的 ttyGS 编号由 configfs 在 bind 时分配，console gadget 和
# lmi-at gadget 的编号会互换（重启后可能一个 0 一个 1，也可能反过来），
# 所以不能写死 ttyGS0，按 armada gadget 的 acm port_num 认。
F=/sys/kernel/config/usb_gadget/armada/functions/acm.usb0/port_num
for i in $(seq 1 50); do
    [ -r "$F" ] && break
    sleep 0.2
done
PN=$(cat "$F" 2>/dev/null)
[ -n "$PN" ] || { echo "console gadget not bound" >&2; exit 1; }
exec /sbin/agetty --autologin root --noclear "ttyGS$PN" 115200 vt100
