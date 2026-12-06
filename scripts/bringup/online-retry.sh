#!/bin/bash
# online-retry.sh <tag> [attempts]
#
# Mirror what Android actually does, as measured on this device (crDroid dmesg,
# 2026-11-20 20:30):
#
#   10.51  __subsystem_get() esoc0
#   10.72  enabling device, sbl1.mbn via sysfs
#   12.77  MISSION MODE, rmnet_mhi0 registered
#   12.88  ssctl_new_server -> QMI answers
#   14.67  ext-mdm: mdm_errfatal: mdm sent errfatal interrupt
#   14.67  [E][mhi_control_error] mhi:esoc0 sfr:
#   15.27  unexpected reset external modem -> subsys-restart SSR
#   18.62  Powering up esoc0, sbl1.mbn again
#   21.21  second MISSION MODE
#   21.33  ssctl_new_server
#   21.88  Restart sequence for esoc0 completed      <- stays up from here
#
# The first AMSS boot always asserts ~1.8 s after QMI comes up, and the modem is
# only usable after the reload. m1424 reproduced the first half from the Linux
# side (online -> FAILURE -> MDM2AP_ERRFATAL=1 -> back to SBL) and m1425 stopped
# one check too early: it looked at the modem 6 s after the request, before the
# assert had landed, decided "still alive, mode is still 03", and exited.
#
# So: never judge on "is it alive", judge on "is the mode 00". And give the
# assert time to happen - Android's took 1.8 s from QMI, ours has taken up to
# ~10 s. Each attempt reloads the chain if the modem is not in mission mode.
set -u
TAG=${1:-m1426}
TRIES=${2:-4}
SETTLE=${SETTLE:-0}
cd /home/jin/lmi/scripts || exit 1
SSH="ssh -o ConnectTimeout=5 -o ServerAliveInterval=5 -o ServerAliveCountMax=3 -o StrictHostKeyChecking=no -o UserKnownHostsFile=/dev/null -o LogLevel=ERROR"
DEV=root@192.168.7.2

ee() { $SSH $DEV 'cat /sys/bus/pci/devices/*/sdx55m_esoc_diag_state 2>/dev/null | head -1' \
        | grep -o 'cached_ee=[A-Z ]*\|MDM2AP_STATUS=[0-9]\|MDM2AP_ERRFATAL=[0-9]' | tr '\n' ' '; }

in_mission() { case "$(ee)" in *"cached_ee=MISSION MODE"*) return 0 ;; *) return 1 ;; esac; }

# Echo the operating mode byte, or "gone" when DMS cannot be reached.
read_mode() {
    out=$($SSH $DEV "timeout -k 3 10 /root/qmiq 0x02 0x002d '' 2 2>/dev/null" 2>/dev/null \
          | grep -o 'TLV 0x01 len=1 ..' | awk '{print $NF}')
    echo "${out:-gone}"
}

wait_dms() {
    for n in $(seq 1 40); do
        [ "$(read_mode)" != gone ] && return 0
        sleep 2
    done
    return 1
}

chain() {
    local tag=$1
    echo "=== wake SBL via soc_reset"
    $SSH $DEV 'echo 1 > /sys/bus/mhi/devices/mhi0/soc_reset' 2>/dev/null
    for n in $(seq 1 20); do
        sleep 1
        case "$(ee)" in
            *"cached_ee=SECONDARY BOOTLOADER"*)
                $SSH $DEV '[ -e /dev/mhi_sahara0 ]' 2>/dev/null && break ;;
        esac
    done
    echo "=== chain $tag"
    MISSION_RESET_CMD=0 MHI_RAW_CHANS=none POST_SECS=8 SKIP_RESET_IF_SBL=1 \
        ./run_reset.sh "$tag" >"/tmp/$tag.out" 2>&1
    grep -E "bytes_sent|summary:" "/tmp/$tag.out" | tail -2
}

echo "=== preflight"
$SSH $DEV 'uptime' || exit 1
echo "    $(ee)"

echo "=== settle (uptime >= 90 s)"
for n in $(seq 1 40); do
    up=$($SSH $DEV 'cut -d. -f1 /proc/uptime' 2>/dev/null)
    [ -n "${up:-}" ] && [ "$up" -ge 90 ] 2>/dev/null && break
    sleep 5
done
echo "    uptime=${up:-?}s"

for a in $(seq 1 "$TRIES"); do
    tag="${TAG}a$a"
    echo
    echo "########## attempt $a/$TRIES  tag=$tag  $(date +%H:%M:%S)"

    if in_mission; then
        echo "=== already in mission mode"
    else
        chain "$tag"
        in_mission || { echo "    chain did not reach mission mode: $(ee)"; continue; }
    fi

    echo "=== wait for DMS"
    wait_dms || { echo "    no DMS: $(ee)"; continue; }

    [ "$SETTLE" -gt 0 ] && { echo "=== settle ${SETTLE}s"; sleep "$SETTLE"; }

    before=$(read_mode)
    echo "    mode before: $before"
    if [ "$before" = 00 ]; then
        echo "=== already ONLINE"; exit 0
    fi

    echo "=== set-operating-mode online"
    timeout 40 $SSH $DEV "timeout -k 5 25 /root/qmiq 0x02 0x002e 010100 10 2>&1" \
        | grep -E 'TLV 0x02|no reply' || echo "    (no reply captured)"

    # Give the assert room. Android's came 1.8 s after QMI, ours has taken ~10 s,
    # so watch the mode for 30 s instead of sampling once.
    echo "=== watching mode for 30 s"
    for n in $(seq 1 6); do
        sleep 5
        m=$(read_mode)
        echo "    +$((n * 5))s mode=$m  $(ee)"
        if [ "$m" = 00 ]; then
            echo "=== ONLINE after $((n * 5))s"
            echo "=== serving system"
            timeout 40 $SSH $DEV "timeout -k 5 30 /root/qmiq 0x03 0x0024 '' 3 2>&1" \
                | grep -E 'TLV|reply|no reply'
            exit 0
        fi
        in_mission || { echo "    modem dropped (assert landed) - will reload"; break; }
    done
done

echo
echo "########## still not online after $TRIES attempts"
exit 1
