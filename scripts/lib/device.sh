#!/bin/bash
# 设备档案加载器 —— 通用脚本读写设备的唯一入口。
#
#   . "$HERE/../lib/device.sh"                  # 用 devices/.default
#   SM_DEV=lmi2 . "$HERE/../lib/device.sh"      # 指定设备
#
# 注意：source 时不要传位置参数——bash 会把调用者的 $@ 透传进来，
# 脚本自己的第一个参数（比如 m300-up.sh 的 tag）会被当成设备名。
# 选设备请用 SM_DEV。
#
# 加载后可用：
#   DEV_NAME SSH_TARGET SOC
#   MODEM MODEM_PCI MODEM_RP MHI_CTRL NETDEV AT_PORT ESOC_ATTR
#   APN PROFILE MUX MTU DNS
#   DEV_ROOT KERNEL_SRC FW_DIR LOG_DIR
#
# 做 A/B 时不必改档案，用 SM_ 前缀临时覆盖：
#   SM_NETDEV=mhi_hwip1 ./m300-up.sh x
#
# 约定：脚本自己保留 SSH 变量作为 ssh *命令*（含 -o 选项），
#       SSH_TARGET 只是目标，两者不要混。

_sm_here=$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)
SM_ROOT=${SM_ROOT:-$(cd "$_sm_here/../.." && pwd)}

# 没有 SM_DEV 时读 devices/.default（一行，设备目录名）。这样通用层不用写死任何设备名。
sm_default_dev() {
    local f=$SM_ROOT/devices/.default
    [ -r "$f" ] && head -1 "$f" | tr -d '[:space:]'
}

sm_load_device() {
    local name=${1:-${SM_DEV:-$(sm_default_dev)}}
    local conf=${SM_DEV_CONF:-$SM_ROOT/devices/$name/device.conf}

    if [ -z "$name" ]; then
        echo "device.sh: 未指定设备（SM_DEV），且没有 devices/.default" >&2
        echo "device.sh: 已有设备：$(ls -1 "$SM_ROOT/devices" 2>/dev/null | grep -v '^\.' | tr '\n' ' ')" >&2
        return 1
    fi

    if [ ! -r "$conf" ]; then
        echo "device.sh: 找不到设备档案 $conf" >&2
        echo "device.sh: 已有设备：$(ls -1 "$SM_ROOT/devices" 2>/dev/null | grep -v '^\.' | tr '\n' ' ')" >&2
        return 1
    fi

    set -a
    # shellcheck disable=SC1090
    . "$conf"
    set +a

    if [ -n "${SM_SSH_TARGET:-}" ]; then SSH_TARGET=$SM_SSH_TARGET; fi
    if [ -n "${SM_NETDEV:-}" ];     then NETDEV=$SM_NETDEV; fi
    if [ -n "${SM_AT_PORT:-}" ];    then AT_PORT=$SM_AT_PORT; fi
    if [ -n "${SM_MODEM_PCI:-}" ];  then MODEM_PCI=$SM_MODEM_PCI; fi

    export DEV_NAME SOC SSH_TARGET MODEM MODEM_PCI MODEM_RP MHI_CTRL \
           NETDEV AT_PORT ESOC_ATTR APN PROFILE MUX MTU DNS \
           DEV_ROOT KERNEL_SRC FW_DIR LOG_DIR
    return 0
}

# 直接执行时打印解析结果，用来检查档案有没有漏键。
sm_show_device() {
    printf '%-12s %s\n' \
        DEV_NAME "$DEV_NAME" SOC "$SOC" SSH_TARGET "$SSH_TARGET" \
        MODEM "$MODEM" MODEM_PCI "$MODEM_PCI" MODEM_RP "$MODEM_RP" \
        MHI_CTRL "$MHI_CTRL" NETDEV "$NETDEV" AT_PORT "$AT_PORT" \
        ESOC_ATTR "$ESOC_ATTR" APN "$APN" MTU "$MTU" DNS "$DNS" \
        DEV_ROOT "$DEV_ROOT" KERNEL_SRC "$KERNEL_SRC" FW_DIR "$FW_DIR" LOG_DIR "$LOG_DIR"
}

if [ "${BASH_SOURCE[0]}" = "$0" ]; then
    sm_load_device "${1:-${SM_DEV:-}}" || exit 1
    sm_show_device
    exit 0
fi

sm_load_device "${SM_DEV:-}" || return 1
