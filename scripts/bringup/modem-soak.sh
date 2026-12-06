#!/bin/bash
# Keep the modem in MISSION MODE for N minutes with the Sahara responder
# running, and poll AT the whole time.
#
# Why: e41/e42 proved that answering the 90 s remotefs_sahara hello keeps the
# modem from asserting (M273/M274).  That was measured inside an F3 capture,
# which floods DIAG with 3000 msg/s and drags 160 MB off the device.  This is
# the same experiment without the F3 mask: only the EFS responder plus an AT
# poll once a minute, so the question becomes "is the modem actually usable
# for a long time" instead of "does it survive the capture rig".
#
# Usage: modem-soak.sh <tag> [minutes] [at_cmd] [warmup_cmd]
#   warmup_cmd is sent once before the poll loop.  Without AT+CFUN=1 the modem
#   sits at CFUN=0 and answers "+CSQ: 99,99" forever (s1 did exactly that for
#   459 s), so the RF half of the soak needs the warmup.
set -u
TAG=${1:-s1}
MINS=${2:-6}
ATCMD=${3:-'AT+CSQ\r'}
WARMUP=${4:-}
cd /home/jin/lmi/scripts || exit 1
SSH="timeout 60 ssh -o ConnectTimeout=5 -o ServerAliveInterval=5 -o ServerAliveCountMax=3 -o StrictHostKeyChecking=no -o UserKnownHostsFile=/dev/null -o LogLevel=ERROR"
SCP="scp -o ConnectTimeout=5 -o StrictHostKeyChecking=no -o UserKnownHostsFile=/dev/null -o LogLevel=ERROR"
DEV=root@192.168.7.2
MHI=/home/jin/lmi/kernel/mhi_raw/mhi_raw.ko
OUT=/tmp/$TAG.log
CHANS=DIAG,EFS
: >"$OUT"

say() { echo "$@" | tee -a "$OUT"; }
ee() { timeout 10 $SSH $DEV 'timeout 4 cat /sys/bus/pci/devices/*/sdx55m_esoc_diag_state 2>/dev/null | head -1' 2>/dev/null; }
fld() { echo "$1" | tr ' ' '\n' | sed -n "s/^$2=//p" | head -1; }

say "=== [$TAG] soak start $(date '+%F %T') for ${MINS} min"

$SCP "$MHI" "$DEV:/root/mhi_raw.ko" >/dev/null 2>&1
$SCP efs-respond.py "$DEV:/root/efs-respond.py" >/dev/null 2>&1
$SCP at_one.py "$DEV:/root/at_one.py" >/dev/null 2>&1

# --- boot retry ---------------------------------------------------------
BOOT_TRIES=${BOOT_TRIES:-6}
BOOT_SETTLE=${BOOT_SETTLE:-8}
flip=""
try=1
while [ $try -le "$BOOT_TRIES" ]; do
    say "=== [$TAG] chain (boot $try/$BOOT_TRIES)"
    MISSION_RESET_CMD=0 MHI_RAW_CHANS=none POST_SECS=8 SKIP_RESET_IF_SBL=1 \
        ./run_reset.sh "$TAG" >>"$OUT" 2>&1 &
    RPID=$!
    while :; do
        sleep 0.3
        st=$(ee)
        case "$st" in
            *"cached_ee=MISSION MODE"*) flip=1; say "=== [$TAG] MISSION MODE at $(date +%H:%M:%S)"; break ;;
        esac
        kill -0 "$RPID" 2>/dev/null || break
        [ $SECONDS -ge 600 ] && break
    done
    wait "$RPID" 2>/dev/null
    [ -z "$flip" ] && break
    sleep "$BOOT_SETTLE"
    st=$(ee)
    case "$st" in
        *"cached_ee=MISSION MODE"*) break ;;
    esac
    say "=== [$TAG] early boot death: $(fld "$st" cached_ee) - retry"
    flip=""
    try=$((try + 1))
    sleep 10
done
[ -z "$flip" ] && { say "=== [$TAG] no healthy boot after $BOOT_TRIES tries"; exit 1; }
MISSION_T=$(date +%s)
say "=== [$TAG] healthy boot, mission clock started"

# --- claim EFS and start the responder -----------------------------------
# Same channel set as the proven e41/e42 rounds: claiming DIAG too keeps
# mhi_raw from spraying "Failed to reset channel" at every unclaimed one.
OLDIFS=$IFS; IFS=,
for ch in $CHANS; do
    $SSH $DEV "echo mhi0_$ch > /sys/bus/mhi/drivers/mhi_wwan_ctrl/unbind 2>/dev/null" >/dev/null 2>&1
done
IFS=$OLDIFS
$SSH $DEV "rmmod mhi_raw 2>/dev/null; insmod /root/mhi_raw.ko chans=$CHANS; sleep 2; ls /sys/kernel/debug/mhi_raw/" 2>&1 \
    | sed 's/^/    /' | tee -a "$OUT"
$SSH $DEV "nohup python3 /root/efs-respond.py --node EFS --secs 0 --mode ${EFS_MODE:-escape} \
    --raw /var/tmp/$TAG.efs.raw --log /tmp/$TAG.EFS.cap.log >/dev/null 2>&1 &" >/dev/null 2>&1
say "=== [$TAG] responder armed (mode ${EFS_MODE:-escape})"

# --- AT poll ------------------------------------------------------------
if [ -n "$WARMUP" ]; then
    say "=== [$TAG] warmup: $WARMUP"
    timeout 40 $SSH $DEV "python3 -u /root/at_one.py /dev/wwan0at0 '$WARMUP' 8" 2>&1 \
        | tr -d '\r' | sed 's/^/    AT: /' | tee -a "$OUT"
fi
n=0
while [ $(( $(date +%s) - MISSION_T )) -lt $(( MINS * 60 )) ]; do
    n=$((n + 1))
    rel=$(( $(date +%s) - MISSION_T ))
    st=$(ee)
    crash=$($SSH $DEV "dmesg | grep -c 'SFR (ERRFATAL)'" 2>/dev/null)
    say "--- [$TAG] poll $n at mission+${rel}s: $(fld "$st" cached_ee)/$(fld "$st" cached_state) sfr=$crash"
    [ "$(fld "$st" cached_ee)" = "MISSION" ] || { say "    modem left MISSION MODE - stopping"; break; }
    timeout 30 $SSH $DEV "python3 -u /root/at_one.py /dev/wwan0at0 '$ATCMD' 5" 2>&1 \
        | tr -d '\r' | sed 's/^/    AT: /' | tee -a "$OUT"
    sleep 50
done

# --- summary -----------------------------------------------------------
say "=== [$TAG] responder log"
$SSH $DEV "grep -E 'hello #|rx 16|done|read:' /tmp/$TAG.EFS.cap.log 2>/dev/null" 2>&1 \
    | sed 's/^/    /' | tee -a "$OUT"
$SSH $DEV "pkill -f '[e]fs-respond'" >/dev/null 2>&1
say "=== [$TAG] final $(fld "$(ee)" cached_ee)/$(fld "$(ee)" cached_state)"
say "=== [$TAG] done $(date '+%F %T')"
