#!/bin/bash
# One-reboot experiment: BAD_TRE completion + fast session turnover + mode3-follow.
# Usage: run_badtree.sh <tag> [bad_tre_complete]
set -u
TAG="${1:-badtree}"
BADTRE="${2:-Y}"
DEV=root@192.168.7.2
LOGDIR=/home/jin/lmi/logs
SLOG="$LOGDIR/lmi-sahara-$TAG-20261115.log"
KLOG="$LOGDIR/lmi-kmsg-$TAG-20261115.log"
SSH="ssh -o ConnectTimeout=5 -o StrictHostKeyChecking=no -o UserKnownHostsFile=/dev/null"

echo "=== [$TAG] reboot"
$SSH $DEV 'sync; systemctl reboot' >/dev/null 2>&1
sleep 5

echo "=== [$TAG] wait for ssh"
for i in $(seq 1 90); do
    if $SSH $DEV 'true' >/dev/null 2>&1; then echo "up after ${i}0s"; break; fi
    sleep 10
done
sleep 8

echo "=== [$TAG] set params bad_tre_complete=$BADTRE"
$SSH $DEV "dmesg -C; echo $BADTRE > /sys/module/mhi/parameters/sbl_bad_tre_complete; \
  echo -n 'bad_tre_complete='; cat /sys/module/mhi/parameters/sbl_bad_tre_complete; \
  echo -n 'multi_tre='; cat /sys/module/mhi/parameters/sbl_accept_multi_tre_completion; \
  echo -n 'keep_prepared='; cat /sys/module/mhi_sahara_diag/parameters/keep_prepared_on_release" 2>&1

echo "=== [$TAG] run loader"
$SSH $DEV "timeout 420 /root/lmi-sahara-loader.py \
  --sessions 300 --idle-timeout 20 --between-sessions 0.5 \
  --restart-after-packet-delay 0.5 --unsafe-done-restart --done-restart-delay 0.5 \
  --mode3-close-delay 0.5 --mode3-follow --after-mode3-delay 1.0 \
  --empty-limit 40 --ignore-unknown-rx --hello-mode 0" 2>&1 | tee "$SLOG"

echo "=== [$TAG] dmesg"
$SSH $DEV 'dmesg' > "$KLOG" 2>&1
echo "kmsg lines: $(wc -l < "$KLOG")"
grep -cE "SBL RX TRE" "$KLOG" | sed 's/^/SBL RX TRE count: /'
grep -E "BAD_TRE|SAHARA RX packet|SAHARA UL completion status" "$KLOG" | tail -30
