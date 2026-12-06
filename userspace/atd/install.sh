#!/bin/sh
# Install lmi-atd.  Run as root on the device.
set -e

PREFIX=${PREFIX:-/usr/local}
HERE=$(cd "$(dirname "$0")" && pwd)

install -d "$PREFIX/sbin" "$PREFIX/bin"
install -m755 "$HERE/lmi-atd" "$PREFIX/sbin/lmi-atd"
install -m755 "$HERE/lmi-at" "$PREFIX/bin/lmi-at"

install -m755 "$HERE/lmi-at-tty.sh" "$PREFIX/sbin/lmi-at-tty.sh"
# 串口 console 的 getty 也走 ttyGS，编号和 lmi-at 的会互换，装同一个解析器。
install -m755 "$HERE/lmi-console-getty.sh" "$PREFIX/sbin/lmi-console-getty.sh"
install -m644 "$HERE/lmi-atd.service" /etc/systemd/system/lmi-atd.service
install -m644 "$HERE/lmi-at-tty.service" /etc/systemd/system/lmi-at-tty.service
install -m644 "$HERE/lmi-mm-enable.service" /etc/systemd/system/lmi-mm-enable.service
if [ ! -f /etc/lmi-atd.conf ]; then
    install -m644 "$HERE/lmi-atd.conf.example" /etc/lmi-atd.conf
fi

systemctl daemon-reload
# The tty pair is only needed for ModemManager; the script exits 0 when the
# kernel has no dummy_hcd, and lmi-atd falls back to a pty in that case.
systemctl enable lmi-at-tty
systemctl enable lmi-atd
systemctl enable lmi-mm-enable

echo "installed: $PREFIX/sbin/lmi-atd, $PREFIX/bin/lmi-at"
echo "config:    /etc/lmi-atd.conf"
echo
echo "lmi-sms must be a client of the broker before it is started again;"
echo "otherwise both will open $DEV and steal each other's responses."
