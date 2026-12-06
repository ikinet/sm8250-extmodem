#!/bin/bash
# Get to MISSION MODE, then watch the modem settle before touching NAS/UIM.
#
# Two things this separates that a single query cannot:
#   * does the QRTR service list keep growing after mission mode, i.e. are the
#     subsystems still coming up when we normally fire the first query at T+5s?
#   * does a NAS/UIM request succeed once the modem has had time to finish?
#
# Everything is timed off mission-mode detection, not off wall clock.
set -u
N=${1:-4}
WAIT=${2:-120}
cd /home/jin/lmi/scripts || exit 1
SSH="ssh -o ConnectTimeout=5 -o StrictHostKeyChecking=no -o UserKnownHostsFile=/dev/null -o LogLevel=ERROR"
DEV=root@192.168.7.2

svc() { $SSH $DEV "timeout 12 python3 -u /root/qrtr-probe.py 4 0 2>/dev/null | grep -c NEW_SERVER"; }
ee()  { $SSH $DEV 'cat /sys/bus/pci/devices/*/sdx55m_esoc_diag_state 2>/dev/null | head -1' \
        | grep -o 'cached_ee=[A-Z ]*\|MDM2AP_STATUS=[0-9]\|MDM2AP_ERRFATAL=[0-9]' | tr '\n' ' '; }

export SKIP_RESET_IF_SBL=0
# Keep the round's own post-run short: with the default 45 s the modem has
# already asserted (or been probed to death) by the time this script looks at
# it, which is exactly how w03 got scored as a miss after a full 188 MB chain.
export POST_SECS=8
reached=0
for i in $(seq 1 "$N"); do
    tag="w$(printf '%02d' "$i")"
    echo "=== round $i ($tag) $(date +%H:%M:%S)"
    ./run_reset.sh "$tag" > "/tmp/$tag.out" 2>&1
    pkts=$(grep -o 'summary: packets=[0-9]*' "/tmp/$tag.out" | tail -1 | cut -d= -f2)
    bytes=$(grep -o 'bytes_sent=[0-9]*' "/tmp/$tag.out" | tail -1 | cut -d= -f2)
    echo "    packets=${pkts:-?} bytes=${bytes:-?}"
    if [ "${pkts:-0}" = 0 ]; then export SKIP_RESET_IF_SBL=0; else export SKIP_RESET_IF_SBL=1; fi
    case "$(ee)" in
        *"cached_ee=MISSION MODE"*) echo "=== MISSION MODE after round $i"; reached=1; break ;;
    esac
done
[ "$reached" = 1 ] || { echo "=== never reached mission mode"; exit 1; }

echo "=== settle watch (0..${WAIT}s)"
t0=$(date +%s)
for t in 0 10 30 60 90 120 180 240; do
    [ "$t" -gt "$WAIT" ] && break
    now=$(date +%s); d=$((t0 + t - now))
    [ "$d" -gt 0 ] && sleep "$d"
    echo "T+${t}s services=$(svc) $(ee)"
done

echo "=== rmtfs log"
$SSH $DEV 'wc -l < /var/log/rmtfs.log; tail -20 /var/log/rmtfs.log'

echo "=== QMI sweep over ONE socket (DMS identity/NV + WDS)"
# One socket, one process. A fresh process per query churns QRTR client ports,
# and the modem asserts a few requests into that churn - which is how the
# 2026-11-20 06:41 run scored get-manufacturer OK then died on get-model.
SEQ="dms get-manufacturer,dms get-model,dms get-ids,dms get-software-version"
SEQ="$SEQ,dms get-hardware-revision,dms get-msisdn,dms get-power-state"
SEQ="$SEQ,wds get-packet-service-status,wds get-data-bearer-technology"
$SSH $DEV "timeout 90 python3 -u /root/qmi-probe.py --seq '$SEQ' --gap 0.3 2>&1" | grep -E '^\s+(=|!|~|-|\?)' 
echo "--- state: $(ee)"
