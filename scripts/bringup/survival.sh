#!/bin/bash
# How long does AMSS survive after reaching mission mode, with no stimulus at all?
#
# The 2026-11-20 06:47 run answered nine QMI queries over one socket and sat at
# MISSION MODE / ERRFATAL=0, then was back in SECONDARY BOOTLOADER a minute later
# without anything touching it. A fixed timeout would point at a watchdog; a
# random one points at a fault. Sample every 5 s and print the timeline.
set -u
N=${1:-4}
SECS=${2:-300}
cd /home/jin/lmi/scripts || exit 1
SSH="ssh -o ConnectTimeout=5 -o StrictHostKeyChecking=no -o UserKnownHostsFile=/dev/null -o LogLevel=ERROR"
DEV=root@192.168.7.2

export SKIP_RESET_IF_SBL=0
export POST_SECS=6
for i in $(seq 1 "$N"); do
    tag="s$(printf '%02d' "$i")"
    ./run_reset.sh "$tag" > "/tmp/$tag.out" 2>&1
    bytes=$(grep -o 'bytes_sent=[0-9]*' "/tmp/$tag.out" | tail -1 | cut -d= -f2)
    echo "=== round $i ($tag) bytes=${bytes:-?} $(date +%H:%M:%S)"
    st=$($SSH $DEV 'cat /sys/bus/pci/devices/*/sdx55m_esoc_diag_state 2>/dev/null | head -1')
    case "$st" in *"cached_ee=MISSION MODE"*) break ;; esac
    # Never skip the reset here. The "false SBL" trap (EE says SECONDARY
    # BOOTLOADER, /dev/mhi_sahara0 exists, SBL never answers HELLO) is exactly
    # what a skipped reset preserves, and it burned rounds s02..s05.
done
case "$st" in *"cached_ee=MISSION MODE"*) ;; *) echo "=== never reached mission mode"; exit 1 ;; esac

echo "=== survival watch (max ${SECS}s, 5s samples)"
t0=$(date +%s)
while :; do
    now=$(date +%s); d=$((now - t0))
    [ "$d" -gt "$SECS" ] && { echo "T+${d}s still alive (limit reached)"; break; }
    st=$($SSH $DEV 'cat /sys/bus/pci/devices/*/sdx55m_esoc_diag_state 2>/dev/null | head -1')
    ee=$(echo "$st" | grep -o 'cached_ee=[A-Z ]*' | cut -d= -f2)
    st2=$(echo "$st" | grep -o 'MDM2AP_STATUS=[0-9]\|MDM2AP_ERRFATAL=[0-9]' | tr '\n' ' ')
    echo "T+${d}s ee=${ee:-?} ${st2}"
    case "$ee" in
        "MISSION MODE") ;;
        *) echo "=== modem left mission mode at T+${d}s (uptime $(uptime -p 2>/dev/null))"; break ;;
    esac
    sleep 5
done
