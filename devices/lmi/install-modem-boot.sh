#!/bin/bash
# 安装「开机自动把模组从 SBL 喂到 MISSION MODE」的服务。在工作站上跑。
#
#   ./devices/lmi/install-modem-boot.sh
#
# 会做四件事：
#   1. 把 boot 脚本和 systemd unit 拷到设备
#   2. 把 loader / efs-respond / 三个内核模块 / rp-aer-off.py 拷到 /root（md5 不同才拷）
#   3. daemon-reload + enable --now lmi-modem-boot.timer
#   4. 打印 timer 状态
# 不做复位、不重启模组：timer 只会在下次开机时触发，现在要拉起来还是用 m300-up.sh。
set -eu
HERE=$(cd "$(dirname "$(readlink -f "$0")")" && pwd)
# shellcheck disable=SC1090
. "$HERE/../../scripts/lib/device.sh"

SSH="ssh -o ConnectTimeout=5 -o StrictHostKeyChecking=no -o LogLevel=ERROR"
SCP="scp -o ConnectTimeout=5 -o StrictHostKeyChecking=no -o LogLevel=ERROR"
DEV=$SSH_TARGET

push() { # push <local> <remote>
    local src=$1 dst=$2
    [ -f "$src" ] || { echo "  跳过（本机没有）：$src"; return 0; }
    local lmd5 rmd5
    lmd5=$(md5sum "$src" | cut -d' ' -f1)
    rmd5=$($SSH "$DEV" "md5sum $dst 2>/dev/null | cut -d' ' -f1" || true)
    if [ "$lmd5" = "$rmd5" ]; then
        echo "  不变：$dst"
    else
        $SCP "$src" "$DEV:$dst"
        echo "  更新：$dst"
    fi
}

echo "=== 脚本与 unit"
$SCP "$HERE/scripts/lmi-modem-boot.sh" "$DEV:/usr/local/sbin/lmi-modem-boot.sh"
$SSH "$DEV" 'chmod +x /usr/local/sbin/lmi-modem-boot.sh'
$SCP "$HERE/system/lmi-modem-boot.service" "$DEV:/etc/systemd/system/lmi-modem-boot.service"
$SCP "$HERE/system/lmi-modem-boot.timer"   "$DEV:/etc/systemd/system/lmi-modem-boot.timer"

echo "=== 设备侧依赖（/root）"
push "$KERNEL_SRC/lmi/scripts/lmi-sahara-loader.py" /root/lmi-sahara-loader.py
push "$HERE/../../scripts/bringup/efs-respond.py"   /root/efs-respond.py
push "$HERE/../../scripts/bringup/rp-aer-off.py"    /root/rp-aer-off.py
push "$DEV_ROOT/kernel/smmu_patch/smmu_patch.ko"    /root/smmu_patch.ko
push "$DEV_ROOT/kernel/rmtfs_map/rmtfs_map.ko"      /root/rmtfs_map.ko
push "$DEV_ROOT/kernel/mhi_raw/mhi_raw.ko"          /root/mhi_raw.ko

echo "=== 启用"
$SSH "$DEV" 'systemctl daemon-reload; systemctl enable lmi-modem-boot.timer 2>&1 | tail -1; systemctl list-timers lmi-modem-boot.timer --no-pager 2>&1 | head -3'
echo
echo "下次开机 1 s 后自动喂镜像；日志在设备 /var/tmp/lmi-modem-boot.log"
