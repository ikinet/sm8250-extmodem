#!/bin/bash
# Repeat the fast Sahara experiment and summarise where each boot stopped.
#
# The device stops at a random point on every boot (M146: image 8, then 41,
# then 25, then 25 with an identical kernel and identical loader flags), so a
# single run cannot rank a change. This runs N boots back to back and prints one
# block per boot: the chain of images that completed, the last packet the device
# sent, and how many bytes went up.
#
# Usage: run_batch.sh [count] [first-index]
#        EXTRA="<loader args>" run_batch.sh ...   overrides the default flag set
set -u
COUNT="${1:-6}"
FIRST="${2:-1}"
LAST=$((FIRST + COUNT - 1))
EXTRA="${EXTRA:-}"
ROOT=/home/jin/lmi
LOGDIR=$ROOT/logs

report() {
    local tag="r$1" slog="$LOGDIR/lmi-sahara-r$1-20261115.log"
    [ -f "$slog" ] || { echo "  (no log)"; return; }
    local chain last bytes packets
    chain=$(grep -oE "end_of_image: image=[0-9]+ status=0" "$slog" |
            sed 's/.*image=//;s/ status.*//' | paste -sd'>' -)
    last=$(grep -E "read_data: image=|end_of_image:|done_resp:" "$slog" | tail -1 |
           sed 's/^\[[^]]*\] //')
    packets=$(grep -oE "summary: packets=[0-9]+" "$slog" | tail -1 | sed 's/.*=//')
    bytes=$(grep -oE "bytes_sent=[0-9]+" "$slog" | tail -1 | sed 's/.*=//')
    echo "  done:    ${chain:-none}"
    echo "  last:    ${last:-none}"
    echo "  totals:  packets=${packets:-0} bytes=${bytes:-0}"
    # The metric the hrtimer experiment is judged on: how long the device takes
    # to answer a packet we just wrote. Median over the round, in ms.
    local lat
    lat=$(python3 - "$slog" <<'PY'
import re, statistics, sys
ev = []
for line in open(sys.argv[1], errors='replace'):
    m = re.match(r'\[(\d\d):(\d\d):(\d\d)\.(\d\d\d)\] (\w+): (.*)', line)
    if m:
        t = int(m.group(1))*3600 + int(m.group(2))*60 + int(m.group(3)) + int(m.group(4))/1000
        ev.append((t, m.group(5), m.group(6)))
gaps = []
for i, (t, tag, _) in enumerate(ev):
    if tag != 'tx':
        continue
    for t2, tag2, msg2 in ev[i+1:]:
        if tag2 == 'rx':
            gaps.append((t2 - t) * 1000); break
        if tag2 == 'session' and 'close' in msg2:
            break
gaps = [g for g in gaps if 0 <= g < 1000]
if gaps:
    print(f"n={len(gaps)} median={statistics.median(gaps):.0f}ms")
else:
    print("n=0")
PY
)
    echo "  tx->rx:  ${lat}"
    # The EE the device reports after the run separates the two failure modes:
    # SECONDARY BOOTLOADER means the SBL is alive but silent, PRIMARY BOOTLOADER
    # means it crashed and the modem fell back to the PBL (M150).
    grep -oE "cached_ee=[A-Z ]+ cached_state=[A-Z0-9]+ reg_ee=[A-Z_]+ reg_state=[A-Z ]+" \
        "/tmp/post-$tag.txt" 2>/dev/null | tail -1 | sed 's/^/  ee:      /'
    grep -E "up after" "/tmp/batch-$tag.out" | sed 's/^/  /'
    grep -E "fatal|stall restarts" "/tmp/batch-$tag.out" | sed 's/^/  /'
}

DEAD=0
RESET_FAIL=0

# Preflight. A batch must never start by removing and rescanning a device it
# cannot talk to, or whose modem is not sitting in the SBL: that is how a
# recoverable state became a power cycle every single time (r12703~r12705,
# r12801~r12803). Refuse to touch anything and say so instead.
PREFLIGHT_SSH="ssh -o ConnectTimeout=6 -o StrictHostKeyChecking=no -o UserKnownHostsFile=/dev/null -o LogLevel=ERROR"
preflight() {
    local ee
    ee=$($PREFLIGHT_SSH root@192.168.7.2 \
        'cat /sys/bus/pci/devices/*/sdx55m_esoc_diag_state 2>/dev/null | head -1' 2>/dev/null) || {
        echo "### preflight: device not reachable over ssh"
        return 1
    }
    [ -n "$ee" ] || { echo "### preflight: modem pci device missing"; return 1; }
    case "$ee" in
        *"cached_ee=SECONDARY BOOTLOADER"*) return 0 ;;
    esac
    echo "### preflight: modem is not in SECONDARY BOOTLOADER"
    echo "###   $ee"
    return 1
}

if ! preflight; then
    echo
    echo "############################################################"
    echo "### not starting: power cycle the phone, then rerun"
    echo "############################################################"
    exit 1
fi

for i in $(seq "$FIRST" "$LAST"); do
    TAG="r$i"
    # The console-loglevel A/B is over: quiet (1) reached image 8 twice in 12
    # runs while verbose (4) never got past image 41. Keep the alternation behind
    # AB_PRINTK for re-checking, but default to quiet for every run.
    if [ "${AB_PRINTK:-0}" = "1" ]; then
        if [ $((i % 2)) -eq 0 ]; then export PRINTK=1; else export PRINTK=4; fi
    else
        export PRINTK=1
    fi
    echo "############ $TAG $(date +%H:%M:%S) printk=$PRINTK"
    # Same-batch A/B for the hrtimer poll path: alternating rounds removes the
    # time drift that made the --hello-resp-retry result look real twice (M177).
    #   AB_HIRES=500 run_batch.sh ...   even rounds hires=500, odd rounds off
    if [ -n "${AB_HIRES:-}" ]; then
        if [ $((i % 2)) -eq 0 ]; then
            export HIRES_US="$AB_HIRES"
        else
            # Must be an explicit 0, not "unset": the parameter is sticky, so a
            # control round that does not write it inherits the previous arm's
            # value. That bug made the first r46xx batch 113 hires rounds with
            # both arms showing the same 2 ms median latency.
            export HIRES_US=0
        fi
        echo "  arm: drain_hires_us=${HIRES_US:-0}"
    fi
    # Same-batch A/B for the zero-payload RX re-read (M183): even rounds set
    # zero_reread_ms, odd rounds write an explicit 0 (the parameter is sticky).
    #   AB_ZERO_REREAD=20 run_batch.sh ...
    if [ -n "${AB_ZERO_REREAD:-}" ]; then
        if [ $((i % 2)) -eq 0 ]; then
            export ZERO_REREAD="$AB_ZERO_REREAD"
        else
            export ZERO_REREAD=0
        fi
        echo "  arm: zero_reread_ms=$ZERO_REREAD"
    fi
    #   AB_MISSION_POLL=20 run_batch.sh ...  even rounds poll the mission-mode
    # event rings every 20 ms, odd rounds do not. Only the rounds that reach the
    # EE change can tell the arms apart, so read this one per-round, not by
    # batch means (M186).
    if [ -n "${AB_MISSION_POLL:-}" ]; then
        if [ $((i % 2)) -eq 0 ]; then
            export MISSION_POLL="$AB_MISSION_POLL"
        else
            export MISSION_POLL=0
        fi
        echo "  arm: mission_poll_ms=$MISSION_POLL"
    fi
    # Same-batch A/B for loader flags. The even rounds get EXTRA + AB_EXTRA, the
    # odd rounds get EXTRA alone, so the two arms differ in exactly one flag set.
    #   AB_EXTRA="--continuous" run_batch.sh ...
    ARM_EXTRA=""
    if [ -n "${AB_EXTRA:-}" ] && [ $((i % 2)) -eq 0 ]; then
        ARM_EXTRA="$AB_EXTRA"
        echo "  arm: +$AB_EXTRA"
    fi
    # Same-batch A/B for the post-DONE_RESP behaviour. The odd rounds keep
    # --unsafe-done-restart (loader sends SAHARA_RESET 1 s after the last
    # DONE_RESP), the even rounds drop it and leave the modem alone.
    #   AB_DONE_RESTART=0 run_batch.sh ...
    if [ -n "${AB_DONE_RESTART:-}" ]; then
        if [ $((i % 2)) -eq 0 ]; then
            export DONE_RESTART="$AB_DONE_RESTART"
        else
            export DONE_RESTART=1
        fi
        echo "  arm: done_restart=${DONE_RESTART}"
    fi
    # run_reset.sh resets the modem in place (~2.3 s) instead of rebooting the
    # host (~14 s), so it is the default now. REBOOT_EVERY=N still does a real
    # host reboot every N attempts as a safety valve against anything the
    # in-place path leaves behind (leaked DMA state, IOMMU faults).
    if [ -n "${REBOOT_EVERY:-}" ] && [ $(( (i - FIRST + 1) % REBOOT_EVERY )) -eq 0 ]; then
        export FALLBACK_REBOOT=1
        echo "  (scheduled host reboot)"
    else
        unset FALLBACK_REBOOT || true
    fi
    # shellcheck disable=SC2086
    "$ROOT/scripts/${RUNNER:-run_reset.sh}" "$TAG" $EXTRA $ARM_EXTRA > "/tmp/batch-$TAG.out" 2>&1
    RC=$?
    report "$i"
    # A round with no packets at all usually means the modem was left in a "dead
    # SBL": cached_ee says SECONDARY BOOTLOADER and /dev/mhi_sahara0 exists, but
    # it never sends HELLO. SKIP_RESET_IF_SBL then keeps skipping the reset and
    # every following round is empty as well (r14142/r14143 were exactly that).
    # Force a real remove/rescan for the next round instead.
    if grep -q "summary: packets=0 bytes_sent=0" "/tmp/batch-$TAG.out" 2>/dev/null; then
        export SKIP_RESET_IF_SBL=0
        echo "  (no packets - forcing a real reset next round)"
    else
        export SKIP_RESET_IF_SBL=1
    fi
    # Stop the moment the modem reaches Mission mode: the next iteration starts
    # with a reboot, which throws that state away. The whole point of the loop is
    # to leave a booted modem behind for someone to talk to. Image 6 completing is
    # the reliable signal - the MISSION MODE string only shows up if AMSS came up
    # within the sample window.
    # Check the per-round stdout as well as the pulled log: the log file is
    # copied back after the round ends, so it can still be stale/absent at this
    # point (r6412 hit image 6 and the batch happily ran 48 more rounds).
    # GOLD is the only stop: a full chain alone is not enough. r8327 and t8630
    # came up with the full telephony set (36 services) right after the load,
    # while r7925/r8102 sat at 18-19 services for hours. Keep the modem only when
    # the services are actually there.
    if grep -q "GOLD" "/tmp/post-$TAG.txt" 2>/dev/null; then
        echo
        echo "############################################################"
        echo "### $TAG GOLD: full chain AND telephony services registered"
        echo "############################################################"
        break
    fi
    if grep -q "end_of_image: image=6 status=0" "/tmp/batch-$TAG.out" \
            "$LOGDIR/lmi-sahara-r$i-20261115.log" 2>/dev/null; then
        # r12702 held MISSION MODE for the whole 85 s window at 36 services, and
        # the round after it could not get an SBL back: a PCIe remove/rescan on a
        # modem that is already running AMSS does not reset it. So when asked,
        # stop here and keep the live modem instead of throwing it away.
        if [ "${STOP_ON_FULL:-0}" = 1 ]; then
            echo
            echo "############################################################"
            echo "### $TAG full chain: modem left running in MISSION MODE"
            echo "############################################################"
            break
        fi
        echo "  (full chain but telephony missing, resetting and continuing)"
    fi
    # A wedged USB gadget or a host that never comes back from reset cannot be
    # fixed from here; every further round just waits out the ssh timeout again
    # (r12426~r12428: 3 rounds, ~42 min, zero data). Stop and let a human power
    # cycle instead of pretending to make progress.
    # run_reset.sh exits 3 when the in-place modem reset produced no SBL. That is
    # a modem-side problem, not a dead host, so retrying the same round is cheap;
    # rebooting the host to "fix" it is what actually wedges the phone.
    if [ "$RC" = 3 ]; then
        RESET_FAIL=$((RESET_FAIL + 1))
        echo "  (reset failed - $RESET_FAIL consecutive, host left alone)"
        if [ "$RESET_FAIL" -ge "${MAX_RESET_FAIL:-2}" ]; then
            echo
            echo "############################################################"
            echo "### aborting: $RESET_FAIL consecutive rounds with no SBL after reset"
            echo "### the modem side needs a power cycle before trying again"
            echo "############################################################"
            break
        fi
        continue
    else
        RESET_FAIL=0
    fi
    if grep -q "ssh never came back" "/tmp/batch-$TAG.out" 2>/dev/null; then
        DEAD=$((DEAD + 1))
        echo "  (device unreachable - $DEAD consecutive)"
        if [ "$DEAD" -ge "${MAX_DEAD:-2}" ]; then
            echo
            echo "############################################################"
            echo "### aborting: $DEAD consecutive rounds without a reachable device"
            echo "### power cycle the phone, then restart the batch"
            echo "############################################################"
            break
        fi
    else
        DEAD=0
    fi
done

echo
echo "=== batch summary (images that completed, in order) ==="
for i in $(seq "$FIRST" "$LAST"); do
    SLOG="$LOGDIR/lmi-sahara-r$i-20261115.log"
    chain=$(grep -oE "end_of_image: image=[0-9]+ status=0" "$SLOG" 2>/dev/null |
            sed 's/.*image=//;s/ status.*//' | paste -sd'>' -)
    b=$(grep -oE "bytes_sent=[0-9]+" "$SLOG" 2>/dev/null | tail -1 | sed 's/.*=//')
    n=$(echo "${chain:-}" | tr '>' '\n' | grep -c . )
    printf "r%-3s n=%-3s bytes=%-10s %s\n" "$i" "$n" "${b:-0}" "${chain:-none}"
done
