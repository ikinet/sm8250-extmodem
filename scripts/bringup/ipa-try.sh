#!/bin/bash
# Load the experimental IPA module and keep a crash-proof copy of dmesg.
#
# The kernel log ring is lost when the APSS watchdog reboots a wedged SoC, so
# rewrite the whole ring to /root/kmsg-ipa.log once a second and fsync it.  On
# a hang at most one second of log is lost, and the file always starts at the
# beginning of the boot.
#
# Usage: ipa-try.sh [module args...]     e.g. ipa-try.sh skip_comp=1 stage=105
set -u

LOG=/root/kmsg-ipa.log
TAG=${TAG:-m305}

# Silence the framebuffer console: with console=tty0 + loglevel=7 the DPU
# error storm starves RCU and makes the box unreachable even after recovery.
dmesg -n 1

PIDF=/run/kmsg-snap.pid
if ! { [ -f $PIDF ] && kill -0 "$(cat $PIDF)" 2>/dev/null; }; then
    setsid bash -c 'while :; do dmesg >'"$LOG"'.tmp; sync '"$LOG"'.tmp; mv '"$LOG"'.tmp '"$LOG"'; sleep 1; done' \
        </dev/null >/dev/null 2>&1 &
    echo $! >$PIDF
    echo "kmsg snapshooter started (pid $!)"
fi
sleep 1

echo "=== $(date -Is) loading ipa.ko $* ===" | tee -a /root/ipa-try.hist
modprobe -r ipa 2>/dev/null
if [ $# -gt 0 ]; then
    insmod /root/ipa.ko "$@"
else
    insmod /root/ipa.ko
fi
rc=$?
echo "=== insmod rc=$rc ==="
sleep 2
dmesg | grep -E "ipa|IPA|gsi|GSI" | tail -40
echo
echo "--- full tail ---"
dmesg | tail -25
exit $rc
