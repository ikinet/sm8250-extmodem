#!/usr/bin/env bash
# After a full-chain hit, re-enumerate the modem's PCI function *without* resetting
# the modem, and see whether the AMSS re-announces its QRTR services.
#
# Why: the one time node 3 showed the full telephony set (40 services, DMS at
# port 75) was after the AP rebooted while AMSS was already running, i.e. after a
# second MHI enumeration. This tests that directly.
set -u

ROOT=$(cd "$(dirname "$0")/.." && pwd)
SSH="ssh -o ConnectTimeout=8 -o StrictHostKeyChecking=no -o UserKnownHostsFile=/dev/null -o LogLevel=ERROR"
DEV=root@192.168.7.2
ROUNDS=${ROUNDS:-40}
FIRST=${1:-8601}

hit=""
for i in $(seq 0 $((ROUNDS - 1))); do
    TAG="t$((FIRST + i))"
    POST_SECS=0 MISSION_RESET_CMD=0 MISSION_POLL=20 HIRES_US=500 ZERO_REREAD=0 \
        "$ROOT/scripts/run_reset.sh" "$TAG" > "/tmp/batch-$TAG.out" 2>&1
    chain=$(grep -oE 'end_of_image: image=[0-9]+ status=0' "/tmp/batch-$TAG.out" \
        | sed 's/.*image=//;s/ status.*//' | paste -sd'>' -)
    printf '%-8s %s\n' "$TAG" "${chain:-none}"
    if grep -q 'end_of_image: image=6 status=0' "/tmp/batch-$TAG.out" 2>/dev/null; then
        hit=$TAG
        break
    fi
done

if [ -z "$hit" ]; then
    echo "no hit in $ROUNDS rounds"
    exit 1
fi

echo "=== $hit hit, sampling before re-enumeration"
$SSH $DEV "timeout 10 python3 -u /root/qrtr-probe.py 4 0 2>/dev/null | grep -c NEW_SERVER" 2>&1

echo "=== re-enumerating 0002:01:00.0 (no modem reset)"
$SSH $DEV 'echo 1 > /sys/bus/pci/devices/0002:01:00.0/remove 2>/dev/null; sleep 2; \
            echo 1 > /sys/bus/pci/devices/0002:00:00.0/rescan 2>/dev/null; sleep 6; \
            cat /sys/bus/pci/devices/0002:01:00.0/power_state 2>/dev/null; \
            cat /sys/bus/pci/devices/*/sdx55m_esoc_diag_state 2>/dev/null | head -1' 2>&1 | tail -4

for k in 1 2 3 4 5 6; do
    sleep 10
    $SSH $DEV "printf 't+$((k*10))s '; timeout 10 python3 -u /root/qrtr-probe.py 4 0 2>/dev/null | grep -c NEW_SERVER; \
               timeout 10 python3 -u /root/qrtr-probe.py 4 0x0002 2>/dev/null | grep -qE 'node=[1-9]' && echo '  DMS UP'" 2>&1 | tr '\n' ' '
    echo
done
