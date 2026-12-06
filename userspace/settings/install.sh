#!/bin/sh
# Install lmi-modem-settings.  Run as root on the device.
set -e

PREFIX=${PREFIX:-/usr/local}
HERE=$(cd "$(dirname "$0")" && pwd)

install -d "$PREFIX/lib/lmi-modem-settings/ui"
install -m644 "$HERE/app/backend.py" "$PREFIX/lib/lmi-modem-settings/backend.py"
install -m644 "$HERE/app/main.py" "$PREFIX/lib/lmi-modem-settings/main.py"
install -m644 "$HERE/app/ui/main.qml" "$PREFIX/lib/lmi-modem-settings/ui/main.qml"
install -m755 "$HERE/app/lmi-modem-settings" "$PREFIX/bin/lmi-modem-settings"

install -d /usr/share/applications
install -m644 "$HERE/app/lmi-modem-settings.desktop" /usr/share/applications/

echo "installed: $PREFIX/bin/lmi-modem-settings"
echo "requires lmi-modemd (userspace/modemd in sm8250-extmodem)"
