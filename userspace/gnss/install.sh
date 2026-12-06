#!/bin/sh
# Install the GNSS service.  Run as root on the device.
set -e

PREFIX=${PREFIX:-/usr/local}
HERE=$(cd "$(dirname "$0")" && pwd)

install -d "$PREFIX/lib/lmi-modem" /usr/share/doc/sm8250-extmodem
install -m755 "$HERE/lmi-gnss.py" "$PREFIX/lib/lmi-modem/lmi-gnss.py"
install -m644 "$HERE/lmi-gnss.service" /etc/systemd/system/lmi-gnss.service

# The monitor is optional: it needs PySide6, which the desktop image has but a
# headless one may not.  Install it only when the toolkit is importable.
if python3 -c 'import PySide6' 2>/dev/null; then
    install -m755 "$HERE/gnss-gui.py" "$PREFIX/lib/lmi-modem/gnss-gui.py"
    install -d /usr/share/applications
    install -m644 "$HERE/lmi-gnss-gui.desktop" \
        /usr/share/applications/lmi-gnss-gui.desktop
    GUI_INSTALLED=1
else
    GUI_INSTALLED=0
fi

# Coarse position and the XTRA file list are per deployment, so they live in a
# separate file that an update will not overwrite.
if [ ! -f /etc/lmi-gnss.conf ]; then
    cat > /etc/lmi-gnss.conf <<'EOF'
# Coarse position injected into the GNSS engine so it can predict Doppler.
# The modem's own default (30.0N 104.0E, hunc 1633 km) is useless.  Set these
# to wherever the device actually sits; a wrong value only widens the search.
#GNSS_LAT=31.29527
#GNSS_LON=120.57314

# Assistance files fetched from path3.xtracloud.net before every session.
# xtra2.bin is the v2 file (GPS/GLONASS); xtra3Mgrbeji.bin is what the modem
# itself asks for and is the only way BeiDou entries ever appear.
GNSS_XTRA_FILES=xtra2.bin,xtra3Mgrbeji.bin

# 4 = standalone (default, works without a network).  2 = MSB needs a
# reachable SUPL server or the engine emits no NMEA at all.
#GNSS_MODE=4
EOF
    chmod 644 /etc/lmi-gnss.conf
fi

install -m644 "$HERE/../../docs/GNSS.md" /usr/share/doc/sm8250-extmodem/GNSS.md 2>/dev/null || true

# geoclue only finds this service if it is told where the socket is.  The
# avahi route (_nmea-0183._tcp) is not usable here: avahi-daemon is masked on
# this image and avahi-publish-service is not packaged, so the socket path in
# geoclue.conf is the only one that works without adding software.
if [ -f /etc/geoclue/geoclue.conf ] &&
   ! grep -q '^nmea-socket=/run/lmi-gnss/nmea.sock' /etc/geoclue/geoclue.conf; then
    sed -i 's|^# *nmea-socket=.*|nmea-socket=/run/lmi-gnss/nmea.sock|' /etc/geoclue/geoclue.conf
    grep -q '^nmea-socket=/run/lmi-gnss/nmea.sock' /etc/geoclue/geoclue.conf ||
        sed -i '/^\[network-nmea\]/a nmea-socket=/run/lmi-gnss/nmea.sock' /etc/geoclue/geoclue.conf
    echo "geoclue.conf: nmea-socket=/run/lmi-gnss/nmea.sock"
fi

systemctl daemon-reload
systemctl enable lmi-gnss

echo "installed: $PREFIX/lib/lmi-modem/lmi-gnss.py"
echo "unit:      /etc/systemd/system/lmi-gnss.service"
echo "config:    /etc/lmi-gnss.conf"
if [ "$GUI_INSTALLED" = 1 ]; then
    echo "monitor:   $PREFIX/lib/lmi-modem/gnss-gui.py (desktop entry installed)"
else
    echo "monitor:   skipped (PySide6 not installed)"
fi
echo
echo "Start it with:  systemctl start lmi-gnss"
echo "Then watch:     journalctl -u lmi-gnss -f"
