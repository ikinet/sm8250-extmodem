#!/bin/bash
# Chain the modem, then run at_sms.py on it. Repeat until the SMS is submitted.
#
# Why a loop: after `AT+CFUN=1` the AMSS sometimes drops back to SBL within a few
# seconds and sometimes stays long enough to register (+CREG: 0,1) and take an
# SMS. Each attempt costs one 94 MB chain (~2 min).
#
# Usage: sms-attempt.sh [tries] [at_sms.py args...]
#   sms-attempt.sh 3 --to 13700137000 --send "hello" --fast
set -u
TRIES=${1:-3}
shift || true
cd /home/jin/lmi/scripts || exit 1
SSH="ssh -o ConnectTimeout=5 -o StrictHostKeyChecking=no -o UserKnownHostsFile=/dev/null -o LogLevel=ERROR -o ServerAliveInterval=5 -o ServerAliveCountMax=3"
DEV=root@192.168.7.2
LOG=/tmp/sms-attempt.log
: >"$LOG"

wait_ssh() {
    for _ in $(seq 1 90); do
        $SSH $DEV true >/dev/null 2>&1 && return 0
        sleep 2
    done
    return 1
}

for i in $(seq 1 "$TRIES"); do
    echo "=== attempt $i $(date +%H:%M:%S)" | tee -a "$LOG"
    wait_ssh || { echo "    ssh never came back" | tee -a "$LOG"; exit 1; }
    $SSH $DEV 'grep -o "cached_ee=[^ ]*" /sys/bus/pci/devices/*/sdx55m_esoc_diag_state' 2>&1 | sed 's/^/    pre /' | tee -a "$LOG"
    SMMU_EARLY=1 MISSION_RESET_CMD=0 ./run_reset.sh "sms$i" >"/tmp/sms$i.chain.log" 2>&1
    rc=$?
    echo "    chain rc=$rc" | tee -a "$LOG"
    [ "$rc" != 0 ] && { wait_ssh; continue; }
    # printf %q keeps `--send "two words"` intact across the ssh hop
    $SSH $DEV "python3 /root/at_sms.py /dev/wwan0at0 $(printf '%q ' "$@")" 2>&1 | tee -a "$LOG"
    if grep -q "SMS submitted" "$LOG"; then
        echo "=== SMS submitted on attempt $i" | tee -a "$LOG"
        exit 0
    fi
    wait_ssh
done
echo "=== no submission after $TRIES attempts" | tee -a "$LOG"
exit 1
