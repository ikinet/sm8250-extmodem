#!/bin/sh
# MHI channel diagnosis for a modem that is already up in mission mode.
#
# Read-only on purpose: the one thing that reliably kills this modem is poking
# at it (remove/rescan, QMI on a half-booted AMSS), so this only reads sysfs and
# debugfs. The channel dump lives in debugfs, not sysfs: this kernel has no
# per-channel sysfs attributes, only /sys/kernel/debug/mhi/mhi0/channels.
set -u
DBG=/sys/kernel/debug/mhi/mhi0
PCI=/sys/bus/pci/devices/0002:01:00.0

echo "=== esoc ==="
cat "$PCI"/sdx55m_esoc_diag_state 2>/dev/null | head -1
echo "power_state=$(cat "$PCI"/power_state 2>/dev/null)"
echo "link=$(cat "$PCI"/current_link_speed 2>/dev/null) x$(cat "$PCI"/current_link_width 2>/dev/null)"
echo "timeout_ms=$(cat "$DBG"/timeout_ms 2>/dev/null)"

echo
echo "=== /dev nodes ==="
ls /dev/mhi* 2>/dev/null

echo
echo "=== mhi states ==="
cat "$DBG"/states 2>/dev/null

echo
echo "=== mhi channels ==="
cat "$DBG"/channels 2>/dev/null

echo
echo "=== mhi events ==="
cat "$DBG"/events 2>/dev/null

echo
echo "=== mhi devices ==="
cat "$DBG"/devices 2>/dev/null

echo
echo "=== channel summary (state != disabled) ==="
awk 'NR>1 && $NF!="disabled" {print}' "$DBG"/channels 2>/dev/null | head -60

echo
echo "=== mhi_raw ==="
lsmod 2>/dev/null | grep mhi_raw || echo "not loaded"

echo
echo "=== qrtr services ==="
timeout 12 python3 -u /root/qrtr-probe.py 4 0 2>/dev/null | grep -c NEW_SERVER
