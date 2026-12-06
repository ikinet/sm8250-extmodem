#!/bin/sh
# lmi-sms 安装脚本（在设备上直接跑，或从主机 scp 整个目录过去再跑）
#
#   ./install.sh              安装并启用 lmi-sms.service
#   ./install.sh --no-service 只装文件，不碰 systemd
#   PREFIX=/usr ./install.sh  改安装前缀（默认 /usr/local）
set -e

PREFIX=${PREFIX:-/usr/local}
LIBDIR="$PREFIX/lib/lmi-sms-mobile"
HERE=$(cd "$(dirname "$0")" && pwd)
WITH_SERVICE=1

for a in "$@"; do
    case "$a" in
        --no-service) WITH_SERVICE=0 ;;
        *) echo "未知参数: $a" >&2; exit 2 ;;
    esac
done

need() {
    command -v "$1" >/dev/null 2>&1 || { echo "缺少 $1" >&2; exit 1; }
}
need python3

echo "==> daemon"
install -D -m 755 "$HERE/daemon/lmi-sms.py" "$PREFIX/bin/lmi-sms"

echo "==> 前端"
# enuma 的 Armbian(Ubuntu noble) 只有 Qt5；lmi 的 Plasma 是 Qt6。
# 两边的 QML 不能共用（Qt6 不接受 import QtQuick 2.x），所以本目录的 app/
# 是 Qt5 版。缺依赖时只警告，daemon 仍可用。
if ! python3 -c "import PySide2" 2>/dev/null; then
    echo "    警告: 未找到 PySide2，图形前端跑不起来。" >&2
    echo "    apt install python3-pyside2.qtqml python3-pyside2.qtquick \" >&2
    echo "                qml-module-qtquick-controls2 qml-module-qtquick-layouts \" >&2
    echo "                qml-module-org-kde-kirigami2" >&2
fi
install -d -m 755 "$LIBDIR/ui"
install -m 644 "$HERE/app/main.py" "$HERE/app/backend.py" "$LIBDIR/"
install -m 644 "$HERE/app/ui/"*.qml "$LIBDIR/ui/"
install -D -m 755 "$HERE/app/lmi-sms-mobile" "$PREFIX/bin/lmi-sms-mobile"

echo "==> 信号工具"
install -D -m 755 "$HERE/tools/lmi-sms-signal.sh" "$PREFIX/bin/lmi-sms-signal"

echo "==> 桌面项"
if [ -d /usr/share/applications ]; then
    install -D -m 644 "$HERE/app/lmi-sms.desktop" /usr/share/applications/lmi-sms.desktop
fi

echo "==> 配置"
if [ -f /etc/lmi-sms.conf ]; then
    echo "    /etc/lmi-sms.conf 已存在，保留不动"
else
    install -D -m 644 "$HERE/config/lmi-sms.conf.example" /etc/lmi-sms.conf
    echo "    已生成 /etc/lmi-sms.conf，请把 smsc= 改成你运营商的短信中心号码"
fi

if [ "$WITH_SERVICE" = 1 ] && [ -d /run/systemd/system ]; then
    echo "==> systemd"
    install -D -m 644 "$HERE/systemd/lmi-sms.service" /etc/systemd/system/lmi-sms.service
    systemctl daemon-reload
    systemctl enable --now lmi-sms
    systemctl --no-pager --lines=0 status lmi-sms || true
fi

echo
echo "完成。命令行：lmi-sms status | lmi-sms send <号码> <文本> | lmi-sms list"
echo "图形界面：lmi-sms-mobile（需要 Qt5 + PySide2 + Kirigami2）"
