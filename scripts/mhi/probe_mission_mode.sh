#!/bin/bash
# Talk to the SDX55M after it reaches Mission mode.
#
# Background (M151): the Sahara chain completes, the SBL hands over to AMSS, the
# MHI EE flips to MISSION MODE ~15 s later and the AMSS channel set appears
# (QMI0/QMI1/DIAG/IPCR/IP_HW0/...). Nothing binds to those channels though,
# because qcom_mhi_qrtr probed IPCR at 44.5 s - while the modem was still in the
# SBL - and gave up with -EIO instead of retrying.
#
# So this does two things: record what the host sees, then try to get a client
# driver onto the channels and see whether the modem answers.
#
# Usage: probe_mission_mode.sh [tag]
set -u
TAG="${1:-mm}"
DEV=root@192.168.7.2
LOGDIR=/home/jin/lmi/logs
OUT="$LOGDIR/lmi-mission-$TAG-20261115.log"
SSH="ssh -o ConnectTimeout=5 -o ServerAliveInterval=5 -o ServerAliveCountMax=3 \
     -o StrictHostKeyChecking=no -o UserKnownHostsFile=/dev/null -o LogLevel=ERROR"

run() { $SSH $DEV "$1" 2>&1; }

{
    echo "############ EE and MHI controller"
    run 'cat /sys/bus/pci/devices/*/sdx55m_esoc_diag_state'

    echo
    echo "############ PCI function"
    run 'for d in /sys/bus/pci/devices/0002:01:00.0; do echo "$d $(cat $d/vendor):$(cat $d/device) driver=$(basename $(readlink -f $d/driver))"; done'

    echo
    echo "############ MHI channels (name ee state)"
    run 'for c in /sys/bus/mhi/devices/*/channels/*; do
            printf "%-28s %-22s ee=%-6s state=%s\n" \
                "$(basename $c)" "$(cat $c/name 2>/dev/null)" \
                "$(cat $c/ee 2>/dev/null)" "$(cat $c/state 2>/dev/null)"
         done 2>&1'

    echo
    echo "############ client drivers bound to channels"
    run 'for c in /sys/bus/mhi/devices/*/channels/*; do
            d=$(readlink -f $c/driver 2>/dev/null); [ -n "$d" ] && echo "$(basename $c) -> $(basename $d)"
         done 2>&1'

    echo
    echo "############ chardevs and netdevs"
    run 'ls -l /dev/mhi* 2>&1; echo ---; ls /sys/class/net/ 2>&1; echo ---; ip -br link 2>&1'

    echo
    echo "############ qrtr / qmi tooling present?"
    run 'for t in qrtr-lookup qmicli mbimcli ModemManager mmcli; do command -v $t >/dev/null && echo "yes $t" || echo "no  $t"; done; \
         lsmod 2>/dev/null | grep -iE "qrtr|mhi|qmi|wwan" '

    echo
    echo "############ dmesg: what the AMSS transition looked like"
    run "dmesg | grep -Ei 'mhi|qrtr|qmi|wwan|sdx55|esoc|pcie' | grep -v 'DL TRE' | tail -60"

    echo
    echo "############ retry the IPCR client driver"
    # Mission mode is up now, so a fresh probe should succeed where the boot-time
    # one raced with the SBL. Reload the module rather than unbind/bind so the
    # whole client is re-registered.
    run 'dmesg -C; modprobe -r qcom_mhi_qrtr 2>&1; modprobe qcom_mhi_qrtr 2>&1; echo "rc=$?"; sleep 3; \
         for c in /sys/bus/mhi/devices/*/channels/*; do d=$(readlink -f $c/driver 2>/dev/null); [ -n "$d" ] && echo "$(basename $c) -> $(basename $d)"; done; \
         echo ---; dmesg | grep -Ei "qrtr|mhi" | tail -20'

    echo
    echo "############ qrtr bus, if it came up"
    run 'ls -l /sys/bus/qrtr/devices/ 2>&1; echo ---; qrtr-lookup 2>&1 | head -20'

    echo
    echo "############ dmesg: tail"
    run "dmesg | tail -30"
} > "$OUT" 2>&1

echo "wrote $OUT ($(wc -l < "$OUT") lines)"
echo
sed -n '1,40p' "$OUT"
