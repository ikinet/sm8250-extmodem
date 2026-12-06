#!/bin/bash
# 可移植性自检。
#
# 通用层（脚本入口、守护进程）必须从设备档案取设备相关值；设备专属字面量
# 只允许出现在 devices/<name>/ 和一次性探针里。
#
#   scripts/lib/check-portability.sh            # 用 devices/.default
#   scripts/lib/check-portability.sh example    # 用模板档案
#
# 退出码：0 全部通过；1 有硬错误；2 只有警告。
set -u
HERE=$(cd "$(dirname "$(readlink -f "$0")")" && pwd)
ROOT=$(cd "$HERE/../.." && pwd)
DEV=${1:-}

# 1. 档案能加载，必填键齐全 ------------------------------------------------
DEV=${1:-}
if [ -n "$DEV" ]; then export SM_DEV=$DEV; fi
# shellcheck disable=SC1090
. "$HERE/device.sh" || exit 1

REQUIRED="DEV_NAME SOC SSH_TARGET MODEM MODEM_PCI MODEM_RP MHI_CTRL NETDEV AT_PORT ESOC_ATTR APN MUX MTU DEV_ROOT KERNEL_SRC LOG_DIR"
err=0
for k in $REQUIRED; do
    if [ -z "${!k:-}" ]; then
        echo "FAIL 档案缺键：$k（设备 ${DEV_NAME:-?}）"
        err=1
    fi
done
if [ "$(basename "$(dirname "${SM_DEV_CONF:-$ROOT/devices/$DEV_NAME/device.conf}")")" != "$DEV_NAME" ]; then
    echo "WARN DEV_NAME=$DEV_NAME 与档案所在目录不一致"
fi
echo "ok   档案 $DEV_NAME：$MODEM_PCI / $MHI_CTRL / $NETDEV / $AT_PORT"

# 2. 通用入口必须走档案，不能自己写 ssh/网卡/AT 口 -------------------------
# 这些是长期使用的入口：换设备后它们必须原样工作。
ENTRY=(
    scripts/bringup/m300-up.sh
    scripts/bringup/run_reset.sh
    scripts/bringup/run_sahara.sh
    userspace/modemd/lmi-modemd
    userspace/modemd/m300-hold.py
    userspace/atd/lmi-atd
    userspace/sms/daemon/lmi-sms.py
)
for f in "${ENTRY[@]}"; do
    p="$ROOT/$f"
    [ -f "$p" ] || { echo "FAIL 缺文件：$f"; err=1; continue; }
    if grep -q 'lib/device.sh' "$p"; then
        continue
    fi
    # Python 守护进程读 /etc/sm-modem.device（install.sh 装进去的那份），
    # 子进程（m300-hold.py）从父进程继承 SM_MODEM_IFACE / SM_MHI_CTRL
    if grep -q 'sm-modem.device\|SM_DEVICE_CONF\|SM_MODEM_IFACE' "$p"; then
        continue
    fi
    # lmi-atd / lmi-sms 用各自 /etc/*.conf，由 install.sh 从档案生成
    if grep -q 'lmi-atd.conf\|lmi-sms.conf' "$p"; then
        continue
    fi
    echo "FAIL $f 既没读设备档案，也没有自己的配置文件入口"
    err=1
done
[ $err = 0 ] && echo "ok   通用入口都从档案/配置取设备值"

# 3. 一次性探针里还剩多少字面量（只报告，不判失败）--------------------------
# at/ diag/ f3/ mhi/ qmi/ 下是当时针对 lmi 的考古工具，保留原样：
# 它们记录的是「当时在哪个地址上看到了什么」，改写成参数反而失去证据价值。
n=$(grep -rl '192\.168\.7\.2\|/dev/wwan0at0\|mhi_hwip0' \
        "$ROOT/scripts/at" "$ROOT/scripts/diag" "$ROOT/scripts/f3" \
        "$ROOT/scripts/mhi" "$ROOT/scripts/qmi" 2>/dev/null | wc -l)
echo "info 探针目录里仍有 $n 个文件写死设备值（at/diag/f3/mhi/qmi，按设计保留）"

# 4. devices/.default 必须指向存在的设备 -----------------------------------
d=$(head -1 "$ROOT/devices/.default" 2>/dev/null | tr -d '[:space:]')
if [ -z "$d" ]; then
    echo "FAIL devices/.default 缺失或为空"
    err=1
elif [ ! -r "$ROOT/devices/$d/device.conf" ]; then
    echo "FAIL devices/.default 指向不存在的设备：$d"
    err=1
else
    echo "ok   devices/.default = $d"
fi

exit $err
