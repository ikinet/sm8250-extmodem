#!/bin/sh
# Poll the modem until it is PS-attached, then print the PDN parameters.
# Usage: gw-attach.sh <tag> [max_min]
TAG=${1:-g1}
MAX=${2:-10}
DEV=root@192.168.7.2
SSH="timeout 60 ssh -o ConnectTimeout=5 -o ServerAliveInterval=5 -o ServerAliveCountMax=3 -o StrictHostKeyChecking=no -o UserKnownHostsFile=/dev/null -o LogLevel=ERROR"
OUT=/tmp/$TAG.log
say() { echo "$*" | tee -a "$OUT"; }
at()  { $SSH $DEV "python3 -u /root/at_one.py /dev/wwan0at0 '$1' ${2:-8}" 2>&1 \
        | tr -d '\r' | sed 's/^/    AT: /' | tee -a "$OUT"; }
ee()  { $SSH $DEV 'timeout 4 cat /sys/bus/pci/devices/*/sdx55m_esoc_diag_state 2>/dev/null | head -1' 2>/dev/null; }
sfr() { $SSH $DEV "dmesg | grep -c 'SFR (ERRFATAL)'" 2>/dev/null; }

say "=== [$TAG] attach poll start $(date '+%F %T')"
n=0
while [ $n -lt $(( MAX * 4 )) ]; do
    n=$((n + 1))
    st=$(ee)
    case "$st" in
        *"cached_ee=MISSION MODE"*) ;;
        *) say "--- [$TAG] left mission mode: $st"; break ;;
    esac
    r=$($SSH $DEV "python3 -u /root/at_one.py /dev/wwan0at0 'AT+CGATT?\r' 6" 2>&1 | tr -d '\r' | tr '\n' ' ')
    say "--- [$TAG] poll $n $(date '+%T') sfr=$(sfr) | $r"
    case "$r" in
        *"+CGATT: 1"*) say "--- [$TAG] PS ATTACHED"; break ;;
    esac
    sleep 12
done

say "=== [$TAG] CGACT / CGCONTRDP"
at 'AT+CGACT?\r' 8
at 'AT+CGCONTRDP\r' 10
at 'AT+COPS?\r' 8
at 'AT+CSQ\r' 8
say "=== [$TAG] done $(date '+%F %T')"
