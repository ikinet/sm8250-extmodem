#!/bin/sh
# Install the enuma mobile-data stack.  Run as root on the tablet.
#
#   lmi-modemd        -> /usr/local/sbin/           (数据面看护，native 后端)
#   lmi-data          -> /usr/local/bin/            (control socket + status)
#   qrtr.py           -> /usr/local/lib/lmi-modem/  (QRTR 端口发现 + QMI 客户端)
#   backends.py       -> /usr/local/lib/lmi-modem/  (m300 / native 两个后端)
#   lmi-modem-settings-> /usr/local/lib + /usr/local/bin  (Qt5 GUI)
#   systemd units     -> /etc/systemd/system/
#   GNOME extension   -> /usr/share/gnome-shell/extensions/
#
# 2026-12-06：数据面收口到 lmi-modemd。以前这里是 wds-up.py + lmi-data serve
# 两个进程、两套实现；现在同一个 daemon，只是 DATA_BACKEND=native。前端
# （Qt5 设置页、GNOME 扩展）协议没变，不用改。
#
# The Qt5 flavour of the settings app lives in userspace/settings/qt5 (lmi runs
# the Qt6 one from userspace/settings/app); this device only has Qt 5.15.
set -e

PREFIX=${PREFIX:-/usr/local}
HERE=$(cd "$(dirname "$0")" && pwd)
GUI=$HERE/../../userspace/settings/qt5
MODEMD=$HERE/../../userspace/modemd

install -d "$PREFIX/lib/lmi-modem" "$PREFIX/sbin" "$PREFIX/bin"
install -m755 "$MODEMD/lmi-modemd" "$PREFIX/sbin/lmi-modemd"
install -m755 "$MODEMD/lmi-data" "$PREFIX/bin/lmi-data"
install -m644 "$MODEMD/qrtr.py" "$PREFIX/lib/lmi-modem/qrtr.py"
install -m644 "$MODEMD/backends.py" "$PREFIX/lib/lmi-modem/backends.py"

install -d "$PREFIX/lib/lmi-modem-settings/ui"
install -m644 "$GUI/backend.py" "$PREFIX/lib/lmi-modem-settings/backend.py"
install -m644 "$GUI/main.py" "$PREFIX/lib/lmi-modem-settings/main.py"
install -m644 "$GUI/ui/main.qml" "$PREFIX/lib/lmi-modem-settings/ui/main.qml"
install -m755 "$GUI/lmi-modem-settings" "$PREFIX/bin/lmi-modem-settings"

install -d /usr/share/applications
install -m644 "$GUI/lmi-modem-settings.desktop" /usr/share/applications/

install -d /etc/systemd/system
install -m644 "$HERE/systemd/lmi-modemd.service" /etc/systemd/system/lmi-modemd.service

# 设备级配置：DATA_BACKEND=native、NETDEV/MHI_CTRL、MODEM_BOOT_SERVICE= 这些
# 都在这里。不装的话 daemon 用 lmi 的默认值（m300），会去找不存在的
# m300-hold.py，DATA_BACKEND 之外还有 MHI_CTRL 之类也跟着错。
install -m644 "$HERE/device.conf" /etc/sm-modem.device

# 退休的两个单元：不清掉的话它们会和 lmi-modemd 抢同一条承载。
for old in wds-up.service lmi-data.service; do
    systemctl disable --now "$old" 2>/dev/null || true
    rm -f "/etc/systemd/system/$old"
done
rm -f /usr/local/sbin/wds-up.py /usr/local/lib/lmi-modem/lmi-bands.py

# 移动数据现在是一个普通有线网口（lmi-modemd 建 PDP，NM 持有 mhi_hwip0），
# 桌面「移动网络」那一套已经没有意义：ModemManager 看不到这条链路（它只认
# ttyACM），而为了让它看见而造的 dummy_hcd + acm 虚拟 tty 对还占着一条 AT
# 前端的口子。lmi 保留这套（Plasma 的状态栏走 MM），enuma 不再需要。
#
# 一起退休的还有：
#   lmi-at-tty.service   造上面那个 tty 对，开机时 ttyGS 还没出现就退出 2，
#                        所以它一直是 failed；
#   lmi-mm-enable.service 只是把 MM 里的 modem 打开；
#   99-lmi-at.rules      MM 的白/黑名单，MM 没了就是废规则。
# lmi-atd 不依赖它们：tty 不存在时它退回 pty（lmi-atd 的 open_pty fallback）。
for old in lmi-at-tty.service lmi-mm-enable.service ModemManager.service; do
    systemctl disable --now "$old" 2>/dev/null || true
done
rm -f /etc/systemd/system/lmi-at-tty.service \
      /etc/systemd/system/lmi-mm-enable.service \
      /usr/local/sbin/lmi-at-tty.sh \
      /etc/udev/rules.d/99-lmi-at.rules

# modem-linkdown-off.service 指向 /sys/kernel/debug/pcie@1c10000/link_down_recover，
# 那个节点是内核补丁里的调试开关。旧内核上它不存在，等 30 s 就正常退出（不再 failed），
# 新内核上照旧把自动恢复关掉。
install -m644 "$HERE/systemd/modem-linkdown-off.service" \
    /etc/systemd/system/modem-linkdown-off.service

# armbian-led-state 一直 failed，和模组无关，是 Armbian 自己的保存/恢复脚本打架：
# save 时若无 LED trigger 就写出一行 `trigger=`，而 restore 遇到空值直接 exit 1；
# /etc/armbian-leds.conf 里还留着上次开机才有的 input6/input10 键盘灯条目，这次
# 那些设备根本不存在。这份文件纯粹是缓存，删掉让开机时按当前设备重建即可。
# 已经能正常恢复（文件里无空值）就别动它。
LED_CONF=/etc/armbian-leds.conf
if [ -f "$LED_CONF" ] && grep -qE '=[[:space:]]*$' "$LED_CONF"; then
    mv -f "$LED_CONF" "$LED_CONF.stale-$(date +%Y%m%d%H%M%S)"
    echo "armbian-leds.conf 有空值行，已改名备份，下次关机按当前 LED 重建"
fi

# The extension is installed per user when run under sudo, because the
# running Shell looks in ~/.local/share first and a stale copy there shadows
# the system one (that is how this device is set up).
EXT_USER=${SUDO_USER:-}
if [ -n "$EXT_USER" ] && [ "$EXT_USER" != root ]; then
    EXT_HOME=$(getent passwd "$EXT_USER" | cut -d: -f6)
    EXT_DIR="$EXT_HOME/.local/share/gnome-shell/extensions/mobile-data@enuma"
else
    EXT_DIR=/usr/share/gnome-shell/extensions/mobile-data@enuma
fi
install -d "$EXT_DIR"
install -m644 "$HERE/gnome/mobile-data@enuma/metadata.json" "$EXT_DIR/metadata.json"
install -m644 "$HERE/gnome/mobile-data@enuma/extension.js" "$EXT_DIR/extension.js"
if [ -n "$EXT_USER" ] && [ "$EXT_USER" != root ]; then
    chown -R "$EXT_USER": "$EXT_HOME/.local/share/gnome-shell/extensions/mobile-data@enuma"
fi

# /etc/lmi-modem.conf 是 lmi-modemd、lmi-data 和设置页共用的；已有就别动，
# 里面的 APN 是运营商的，不是我们的。键名大小写都认（daemon 读时统一小写）。
#
# 不给 nm=：默认 1，也就是让 NetworkManager 持有 mhi_hwip0（udev 规则把它做成
# ARPHRD_ETHER，NM 才认得这个链路类型）。profile 建的时候 autoconnect=no，
# 开机不抢，由 daemon 在承载起来后 activate。
if [ ! -e /etc/lmi-modem.conf ]; then
    cat > /etc/lmi-modem.conf <<'EOF'
# SDX55M data link parameters (read by lmi-modemd, written by lmi-data)
# apn profile mux 是模组侧；metric mtu dns 是主机侧。
apn=3gnet
profile=1
mux=3
metric=700
mtu=1400
dns=223.5.5.5 119.29.29.29
bands=auto
nrbands=auto
EOF
fi

systemctl daemon-reload
udevadm control --reload-rules 2>/dev/null || true
echo "installed: $PREFIX/sbin/lmi-modemd, $PREFIX/bin/lmi-data, $PREFIX/bin/lmi-modem-settings"
echo "retired:   ModemManager / lmi-at-tty / lmi-mm-enable（移动数据是普通有线网口）"
echo "enable:    systemctl enable --now lmi-modemd.service"
echo "extension: gnome-extensions enable mobile-data@enuma  (needs a Shell restart)"
