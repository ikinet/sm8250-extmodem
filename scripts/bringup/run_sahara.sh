#!/bin/bash
# One-reboot Sahara experiment runner.
# Usage: run_sahara.sh <tag> <bad_tre_complete Y|N> <loader extra args...>
set -u
TAG="$1"; shift
BADTRE="$1"; shift
HERE=$(cd "$(dirname "$(readlink -f "$0")")" && pwd)
# shellcheck disable=SC1090
. "$HERE/../lib/device.sh" || exit 1
DEV=$SSH_TARGET
LOGDIR=$LOG_DIR
SLOG="$LOGDIR/lmi-sahara-$TAG-20261115.log"
KLOG="$LOGDIR/lmi-kmsg-$TAG-20261115.log"
SSH="ssh -o ConnectTimeout=5 -o StrictHostKeyChecking=no -o UserKnownHostsFile=/dev/null -o LogLevel=ERROR"

echo "=== [$TAG] reboot"
$SSH $DEV 'sync; systemctl reboot' >/dev/null 2>&1
sleep 5

echo "=== [$TAG] wait for ssh"
for i in $(seq 1 90); do
    if $SSH $DEV 'true' >/dev/null 2>&1; then echo "up after ~$((i*5))s"; break; fi
    sleep 5
done
sleep 5

echo "=== [$TAG] params"
PARAM_CMDS=""
for kv in ${SAHARA_PARAMS:-}; do
    name="${kv%%=*}"; val="${kv#*=}"
    PARAM_CMDS="$PARAM_CMDS echo $val > /sys/module/mhi_sahara_diag/parameters/$name;"
done
$SSH $DEV "dmesg -C; echo $BADTRE > /sys/module/mhi/parameters/sbl_bad_tre_complete; $PARAM_CMDS \
  echo -n 'bad_tre_complete='; cat /sys/module/mhi/parameters/sbl_bad_tre_complete; \
  echo -n 'multi_tre='; cat /sys/module/mhi/parameters/sbl_accept_multi_tre_completion; \
  echo -n 'restart_after_ul='; cat /sys/module/mhi_sahara_diag/parameters/restart_after_ul_completion; \
  echo -n 'restart_after_ul_delay_ms='; cat /sys/module/mhi_sahara_diag/parameters/restart_after_ul_delay_ms; \
  echo -n 'restart_resync_db_val='; cat /sys/module/mhi_sahara_diag/parameters/restart_resync_db_val; \
  echo -n 'keep_prepared='; cat /sys/module/mhi_sahara_diag/parameters/keep_prepared_on_release" 2>&1

echo "=== [$TAG] loader: $*"
$SSH $DEV "timeout 400 /root/lmi-sahara-loader.py $*" 2>&1 | tee "$SLOG"

echo "=== [$TAG] dmesg"
$SSH $DEV 'dmesg | grep -Ei "mhi|sahara|smmu|sdx55|esoc"' > "$KLOG" 2>&1
echo "kmsg lines: $(wc -l < "$KLOG")  SBL RX TRE: $(grep -c 'SBL RX TRE' "$KLOG")"
grep -E "BAD_TRE|SAHARA RX packet" "$KLOG" | tail -25
