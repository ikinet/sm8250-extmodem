#!/bin/bash
# Power-cycle the modem through its own PMIC, run the chain, and probe DMS the
# instant the EE flips to MISSION MODE - then again at +10/+30/+60 s.
#
# Why: every earlier round pulled the loader log and queried minutes later, by
# which time AMSS had already asserted and the modem was back in SBL. The
# question "what does DMS say while AMSS is still alive" was never actually
# answered on a modem that had just been power-cycled.
#
# The power cycle is the one downstream does and we never did: esoc-mdm-4x's
# sdx55m_toggle_soft_reset() -> qpnp_pon_modem_pwr_off(WARM_RESET) on the
# modem's own PMIC (pmxprairie, SPMI USID 8 on the AP bus). lmi-pon-reset.ko
# issues the same six PON register writes from mainline.
#
# Do NOT pass DONE_RESTART=0: without --unsafe-done-restart the loader never
# sends the SAHARA_RESET the SBL expects after each image, so the chain dies at
# the first one (mdmddr, 1636 bytes). Verified 2026-11-20 with p1/c1.
#
# Usage: power-chain.sh <tag>
set -u
TAG=${1:-p1}
cd /home/jin/lmi/scripts || exit 1
SSH="ssh -o ConnectTimeout=5 -o ServerAliveInterval=5 -o ServerAliveCountMax=3 -o StrictHostKeyChecking=no -o UserKnownHostsFile=/dev/null -o LogLevel=ERROR"
SCP="scp -o ConnectTimeout=5 -o StrictHostKeyChecking=no -o UserKnownHostsFile=/dev/null -o LogLevel=ERROR"
DEV=root@192.168.7.2
KO=/home/jin/lmi/kernel/lmi-kernel-upgrade/src/lmi/pon-reset/lmi-pon-reset.ko
OUT=/tmp/$TAG.log
: >"$OUT"
rm -f "/tmp/$TAG.p"*

say() { echo "$@" | tee -a "$OUT"; }
ee() { $SSH $DEV 'cat /sys/bus/pci/devices/*/sdx55m_esoc_diag_state 2>/dev/null | head -1' 2>/dev/null; }
fld() { echo "$1" | grep -o "$2=[^ ]*" | head -1 | cut -d= -f2; }

probe() {
    say "--- probe $1 at $(date +%H:%M:%S)"
    # DMS does not answer until AMSS has announced its QRTR services, which can
    # be tens of seconds after the EE flip. Retry instead of recording "no
    # remote server" as if it were the answer. 15 s is enough on a healthy
    # boot (p1/p2 answered in 1 s); p3 died early and each of the three probes
    # burned the full 60 s, turning a 90 s round into 6 min 40 s.
    local n
    for n in $(seq 1 15); do
        if $SSH $DEV '/root/qmiq 0x02 0x002d' 2>&1 | grep -q "reply #1"; then break; fi
        sleep 1
    done
    say "    dms up after ${n}s"
    $SSH $DEV '/root/qmiq 0x02 0x002d; echo "    --- caps"; /root/qmiq 0x02 0x0020' 2>&1 \
        | grep -v "^looking up\|NEW_SERVER" | sed 's/^/    /' | tee -a "$OUT"
}

say "=== [$TAG] start $(date +%H:%M:%S) pre=$(fld "$(ee)" cached_ee)/$(fld "$(ee)" cached_state)"

# --- power cycle ---------------------------------------------------------
$SSH $DEV 'rmmod rmtfs_map 2>/dev/null; rmmod smmu_patch 2>/dev/null; rmmod mhi_raw 2>/dev/null; true' >/dev/null 2>&1
$SSH $DEV 'echo 1 > /sys/bus/pci/devices/0002:01:00.0/remove' >/dev/null 2>&1
sleep 1
$SCP "$KO" "$DEV:/root/lmi-pon-reset.ko" >/dev/null 2>&1
$SSH $DEV 'rmmod lmi_pon_reset 2>/dev/null; insmod /root/lmi-pon-reset.ko' >/dev/null 2>&1
sleep 3
$SSH $DEV 'echo 1 > /sys/bus/pci/rescan' >/dev/null 2>&1

say "=== [$TAG] wait for SBL"
st=""
for n in $(seq 1 40); do
    st=$(ee)
    case "$st" in
        *"cached_ee=SECONDARY BOOTLOADER"*) $SSH $DEV '[ -e /dev/mhi_sahara0 ]' 2>/dev/null && break ;;
    esac
    sleep 1
done
say "    $(fld "$st" cached_ee)/$(fld "$st" cached_state) after ${n}s"

# --- chain ---------------------------------------------------------------
say "=== [$TAG] chain"
MISSION_RESET_CMD=0 MHI_RAW_CHANS=none POST_SECS=8 SKIP_RESET_IF_SBL=1 \
    ./run_reset.sh "$TAG" >>"$OUT" 2>&1 &
RPID=$!

PROBE_MODE=${PROBE_MODE:-dms}
AT_SCRIPT=${AT_SCRIPT:-/tmp/at2.py}
AT_CMDS=${AT_CMDS-'"AT\r" "AT+CGMR\r" "AT+CFUN=?\r" "AT+COPS?\r" "AT+CREG?\r" "AT+CEREG?\r" "AT+CSQ\r"'}
flip=""
at_done=""
while :; do
    sleep 0.3
    # One round trip per iteration: AT port presence and EE together. Each ssh
    # costs ~0.5 s, and the AT window can be only a few seconds, so two separate
    # calls would eat the window.
    line=$($SSH $DEV 'test -c /dev/wwan0at0 && echo AT=1 || echo AT=0; cat /sys/bus/pci/devices/*/sdx55m_esoc_diag_state 2>/dev/null | head -1' 2>/dev/null)
    st=$(echo "$line" | tail -1)

    if [ "$PROBE_MODE" = "at" ] && [ -z "$at_done" ]; then
        case "$line" in
            *AT=1*)
                at_done=1
                say "=== [$TAG] AT port up at $(date +%H:%M:%S)"
                $SSH $DEV "python3 $AT_SCRIPT /dev/wwan0at0 $AT_CMDS" 2>&1 \
                    | sed 's/^/    /' | tee -a "$OUT"
                ;;
        esac
    fi

    if [ "$PROBE_MODE" = "dms" ] && [ -n "$st" ]; then
        case "$st" in
            *"cached_ee=MISSION MODE"*)
                if [ -z "$flip" ]; then
                    flip=$SECONDS
                    say "=== [$TAG] MISSION MODE at $(date +%H:%M:%S)"
                    probe "T+0"
                fi
                ;;
        esac
    fi
    case "$st" in
        *"cached_ee=MISSION MODE"*) [ -z "$flip" ] && { flip=$SECONDS; say "=== [$TAG] MISSION MODE at $(date +%H:%M:%S)"; } ;;
    esac
    if [ -n "$flip" ]; then
        el=$((SECONDS - flip))
        if [ "$PROBE_MODE" = "dms" ]; then
            for m in 10 30 60; do
                if [ "$el" -ge "$m" ] && [ ! -e "/tmp/$TAG.p$m" ]; then
                    touch "/tmp/$TAG.p$m"
                    probe "T+${m}s"
                fi
            done
            [ "$el" -ge 90 ] && break
        else
            # AT mode: the window is short, so stop as soon as the EE drops back.
            case "$st" in
                *"cached_ee=MISSION MODE"*) ;;
                *) [ "$el" -ge 5 ] && { say "=== [$TAG] modem left mission mode at +${el}s"; break; } ;;
            esac
            [ "$el" -ge 120 ] && break
        fi
    fi
    if ! kill -0 "$RPID" 2>/dev/null; then
        if [ -z "$flip" ] && [ -n "$at_done" ]; then break; fi
        if [ -z "$flip" ]; then say "=== [$TAG] round ended without MISSION MODE"; break; fi
        [ $((SECONDS - flip)) -ge 30 ] && break
    fi
done

wait "$RPID" 2>/dev/null
say "=== [$TAG] final $(fld "$(ee)" cached_ee)/$(fld "$(ee)" cached_state) errfatal=$(fld "$(ee)" MDM2AP_ERRFATAL)"
