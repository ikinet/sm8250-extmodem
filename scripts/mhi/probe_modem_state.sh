#!/bin/bash
# Dump everything the host can see about the SDX55M after a Sahara run.
#
# The interesting moment is the one after `end_of_image: image=6 status=0`: the
# SBL jumps to AMSS and the MHI device vanishes (the loader gets ENODEV). What
# happens next - PCIe link bounce, re-enumeration, a new MHI instance with real
# channels - is what decides whether the modem reached Mission mode, and it is
# gone from the ring buffer if we do not grab it right away.
#
# Usage: probe_modem_state.sh [tag]     (tag only labels the output file)
set -u
TAG="${1:-probe}"
DEV=root@192.168.7.2
LOGDIR=/home/jin/lmi/logs
OUT="$LOGDIR/lmi-probe-$TAG-20261115.log"
SSH="ssh -o ConnectTimeout=5 -o StrictHostKeyChecking=no -o UserKnownHostsFile=/dev/null -o LogLevel=ERROR"

{
    echo "### uptime"; $SSH $DEV 'cat /proc/uptime'
    echo "### lspci"; $SSH $DEV 'lspci -nn'
    echo "### pci devices"; $SSH $DEV 'ls -l /sys/bus/pci/devices/'
    echo "### mhi devices"; $SSH $DEV 'ls -l /sys/bus/mhi/devices/ 2>&1'
    echo "### mhi chardevs"; $SSH $DEV 'ls -l /dev/mhi* 2>&1'
    echo "### mhi controllers"; $SSH $DEV 'for d in /sys/class/mhi/*; do echo "== $d"; cat $d/name 2>/dev/null; ls $d 2>/dev/null | tr "\n" " "; echo; done'
    echo "### mhi channels"; $SSH $DEV 'for c in /sys/bus/mhi/devices/*/channels/*; do echo "$c $(cat $c/name 2>/dev/null)"; done 2>&1'
    echo "### esoc diag"; $SSH $DEV 'cat /sys/bus/pci/devices/*/sdx55m_esoc_diag_state 2>&1'
    echo "### esoc"; $SSH $DEV 'ls -l /sys/class/esoc/ 2>&1; for d in /sys/class/esoc/*; do echo "== $d"; cat $d/* 2>/dev/null | head -20; done 2>&1'
    echo "### dmesg"; $SSH $DEV "dmesg | grep -Ei 'mhi|pci|sdx55|esoc|qcom|modem' | tail -100"
} > "$OUT" 2>&1

echo "wrote $OUT ($(wc -l < "$OUT") lines)"
echo "--- highlights"
grep -E "^[0-9a-f]{4}:[0-9a-f]{2}:|mhi_[A-Za-z0-9_]+|esoc_diag_state|MDM2AP_STATUS" "$OUT" | head -40
