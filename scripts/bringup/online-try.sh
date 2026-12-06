#!/bin/bash
# online-try.sh <tag>
#
# Two questions in one round, both of which need the modem actually up:
#
#   1. Is tools/qmiq safe? It was run once against a healthy modem and the modem
#      dropped to SBL seconds later. Its request bytes are byte-identical to
#      qmi-probe.py's (00 01 00 2d 00 00 00), so a malformed request is the least
#      likely explanation - but it has to be ruled out before qmiq is trusted on
#      Android, where there is no python fallback to compare against.
#
#   2. What does set-operating-mode online really answer once the modem has been
#      up and answering for a while? Every previous attempt fired it immediately
#      after the handover, and DEVICE_NOT_READY (error 0x34) is exactly what a
#      modem says while it is still initialising. Android's own RIL waits ~2 s
#      after QMI comes up, gets an assert on the first boot, then succeeds after
#      the SSR reload. We have never retried.
#
# Order is deliberate: reads first (harmless), then qmiq reads, then the single
# write. If the write kills it, everything before it is already on disk.
set -u
TAG=${1:-m1424}
cd /home/jin/lmi/scripts || exit 1
SSH="ssh -o ConnectTimeout=5 -o ServerAliveInterval=5 -o ServerAliveCountMax=3 -o StrictHostKeyChecking=no -o UserKnownHostsFile=/dev/null -o LogLevel=ERROR"
DEV=root@192.168.7.2

ee() { $SSH $DEV 'cat /sys/bus/pci/devices/*/sdx55m_esoc_diag_state 2>/dev/null | head -1' \
        | grep -o 'cached_ee=[A-Z ]*\|MDM2AP_STATUS=[0-9]\|MDM2AP_ERRFATAL=[0-9]' | tr '\n' ' '; }

echo "=== preflight"
$SSH $DEV 'uptime; ls -l /root/qmiq 2>/dev/null | cut -d" " -f5-' || exit 1
echo "    $(ee)"

echo "=== settle (uptime >= 90 s)"
up=0
for n in $(seq 1 40); do
    up=$($SSH $DEV 'cut -d. -f1 /proc/uptime' 2>/dev/null)
    [ -n "${up:-}" ] && [ "$up" -ge 90 ] 2>/dev/null && break
    sleep 5
done
echo "    uptime=${up:-?}s"

echo "=== wake SBL via soc_reset"
$SSH $DEV 'echo 1 > /sys/bus/mhi/devices/mhi0/soc_reset' 2>/dev/null
for n in $(seq 1 20); do
    sleep 1
    case "$(ee)" in
        *"cached_ee=SECONDARY BOOTLOADER"*)
            $SSH $DEV '[ -e /dev/mhi_sahara0 ]' 2>/dev/null && break ;;
    esac
done
echo "    $(ee)"

echo "=== round $TAG (handover-safe, no writes)"
MISSION_RESET_CMD=0 MHI_RAW_CHANS=none POST_SECS=8 SKIP_RESET_IF_SBL=1 \
    ./run_reset.sh "$TAG" >"/tmp/$TAG.out" 2>&1
grep -E "end_of_image|bytes_sent|summary:" "/tmp/$TAG.out" | tail -4

st=$(ee)
echo "=== state after round: $st"
case "$st" in
    *"cached_ee=MISSION MODE"*) ;;
    *) echo "=== not in mission mode; stopping"; exit 1 ;;
esac

echo "=== wait for DMS server"
for n in $(seq 1 30); do
    $SSH $DEV "timeout -k 3 8 /root/qmiq 0x02 0x002d '' 1 2>/dev/null | grep -q 'TLV 0x01'" && { echo "    up after ~$((n*2))s"; break; }
    sleep 2
done

echo "=== 1a. python read-only baseline"
timeout 90 $SSH $DEV "timeout -k 5 70 python3 -u /root/qmi-probe.py --seq 'dms get-operating-mode,dms get-power-state' --gap 0.5 2>&1" \
    | grep -E 'TLV 0x01|result|server'

echo "=== 1b. qmiq read-only (same query, C client)"
timeout 40 $SSH $DEV "timeout -k 5 30 /root/qmiq 0x02 0x002d '' 3 2>&1" | tail -8
echo "    state after qmiq: $(ee)"

echo "=== 2. settle 30 s, then set-operating-mode online"
sleep 30
echo "    before: $(ee)"
timeout 60 $SSH $DEV "timeout -k 5 45 /root/qmiq 0x02 0x002e 010100 20 2>&1" | tail -12
echo "    after:  $(ee)"

echo "=== 3. post-check"
sleep 10
st2=$(ee)
echo "    $st2"
case "$st2" in
    *"cached_ee=MISSION MODE"*)
        timeout 60 $SSH $DEV "timeout -k 5 45 /root/qmiq 0x02 0x002d '' 3 2>&1" | tail -8
        ;;
    *)
        echo "=== modem left mission mode after the online request"
        ;;
esac
