#!/bin/sh
# Install the lmi mobile-data stack.  Run as root on the phone.
#
#   lmi-modemd        -> /usr/local/sbin/           (数据面看护，m300 后端)
#   lmi-data          -> /usr/local/bin/            (control socket + status)
#   qrtr.py           -> /usr/local/lib/lmi-modem/  (QRTR 端口发现 + QMI 客户端)
#   backends.py       -> /usr/local/lib/lmi-modem/  (m300 / native 两个后端)
#   m300-hold.py      -> /usr/local/lib/lmi-modem/  (m300 后端的子进程)
#   qmi_raw.py qmi2.py wda-fmt2.py at_one.py dns-udp.py efs-respond.py
#                     -> /usr/local/lib/lmi-modem/  (m300 路径与看护的依赖)
#   device.conf       -> /etc/sm-modem.device       (DATA_BACKEND / NETDEV / EP …)
#   lmi-modemd.service-> /etc/systemd/system/
#
# 和 enuma 的 install.sh 是同一套布局：userspace/modemd 一份代码，设备差异只走
# device.conf。这台机器默认 DATA_BACKEND=m300（子进程持有 WDS 呼叫，带 IP_HW0
# 环兜底）；切 native 只需改 /etc/sm-modem.device 再 restart，代码不用动。
#
# rmnet_ctl_probe.ko 是内核模块，不进 git。要从 DEV_ROOT 里拷的话用
# devices/lmi/install-modem-boot.sh（它管 /root 下那批构建产物）。
set -e

PREFIX=${PREFIX:-/usr/local}
HERE=$(cd "$(dirname "$0")" && pwd)
MODEMD=$HERE/../../userspace/modemd
QMI=$HERE/../../scripts/qmi

install -d "$PREFIX/lib/lmi-modem" "$PREFIX/sbin" "$PREFIX/bin"
install -m755 "$MODEMD/lmi-modemd" "$PREFIX/sbin/lmi-modemd"
install -m755 "$MODEMD/lmi-data" "$PREFIX/bin/lmi-data"

# 后端与共用层
install -m644 "$MODEMD/qrtr.py" "$PREFIX/lib/lmi-modem/qrtr.py"
install -m644 "$MODEMD/backends.py" "$PREFIX/lib/lmi-modem/backends.py"
install -m755 "$MODEMD/m300-hold.py" "$PREFIX/lib/lmi-modem/m300-hold.py"
install -m755 "$QMI/qmi_raw.py" "$PREFIX/lib/lmi-modem/qmi_raw.py"
install -m755 "$QMI/qmi2.py" "$PREFIX/lib/lmi-modem/qmi2.py"
install -m755 "$QMI/wda-fmt2.py" "$PREFIX/lib/lmi-modem/wda-fmt2.py"
install -m755 "$HERE/../../scripts/at/at_one.py" "$PREFIX/lib/lmi-modem/at_one.py"
install -m755 "$HERE/../../scripts/diag/dns-udp.py" "$PREFIX/lib/lmi-modem/dns-udp.py"
install -m755 "$HERE/../../scripts/bringup/efs-respond.py" "$PREFIX/lib/lmi-modem/efs-respond.py"

# 设备级配置：DATA_BACKEND、NETDEV/MHI_CTRL/AT_PORT、MODEM_BOOT_SERVICE 都在这份里。
# 已经存在就别覆盖——/etc/sm-modem.device 是这台机器的现场（A/B 时改的就是它）。
if [ ! -e /etc/sm-modem.device ]; then
    install -m644 "$HERE/device.conf" /etc/sm-modem.device
else
    echo "keep: /etc/sm-modem.device（已有，未覆盖）"
fi

install -d /etc/systemd/system
install -m644 "$MODEMD/lmi-modemd.service" /etc/systemd/system/lmi-modemd.service

# 模组侧参数（APN 等）。已存在就别动：里面可能是这张卡的运营商值。
if [ ! -e /etc/lmi-modem.conf ]; then
    cat > /etc/lmi-modem.conf <<'EOF'
# lmi-modem: written by lmi-modemd (edit with lmi-modem-settings)
apn=3gnet
profile=1
mux=3
metric=700
mtu=1400
dns=223.5.5.5 119.29.29.29
nm=1
nm_profile=lmi-modem
bands=auto
nrbands=auto
EOF
fi

systemctl daemon-reload
echo "installed: $PREFIX/sbin/lmi-modemd ($(sed -n 's/^DATA_BACKEND=//p' /etc/sm-modem.device 2>/dev/null || echo m300) 后端)"
echo "enable:    systemctl enable --now lmi-modemd.service"
