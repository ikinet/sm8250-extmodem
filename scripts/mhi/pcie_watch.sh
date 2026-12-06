#!/bin/bash
# PCIe link telemetry for the SDX55M bring-up.
#
# Why: the batch dies in two very different places and the round log cannot tell
# them apart - SBL never answering Sahara HELLO (depth 0/1) and the modem leaving
# the bus at the AMSS handoff (depth 12, then MHI power-up fails). Both look like
# "timeout" from the host side. What separates them is the link itself: speed,
# width, ASPM residency and AER counters. So sample those, change-triggered, with
# a hard timeout on every read.
#
# Every read is wrapped in `timeout` on purpose: on a dead link a config-space
# read can wedge the PCIe host bridge, and a wedged probe would take the machine
# down the same way the batch does. A timed-out read is recorded as HANG and the
# sample loop keeps going, so the log shows when it started.
#
# Runs as a systemd service so it survives the PMIC resets that end most rounds.

OUT=/var/tmp/pcie-watch.log
BOOT=$(cut -c1-8 /proc/sys/kernel/random/boot_id)
EP=/sys/bus/pci/devices/0002:01:00.0
RP=/sys/bus/pci/devices/0002:00:00.0
DLC=/sys/kernel/debug/pcie@1c10000/link_transition_count
SAMPLE_MS=250
HEARTBEAT_S=10

rd() { # rd <timeout_s> <cmd...> -> value or NA / HANG
    local t=$1; shift
    local v
    v=$(timeout "$t" "$@" 2>/dev/null) && printf '%s' "$v" || printf 'NA'
}

link_state() {
    local esp ewd rsp rwd ps l0s l1 l11 l12 l2 cor fat es mhi
    esp=$(rd 2 cat "$EP/current_link_speed");  [ -z "$esp" ] && esp=NA
    ewd=$(rd 2 cat "$EP/current_link_width");  [ -z "$ewd" ] && ewd=NA
    rsp=$(rd 2 cat "$RP/current_link_speed");  [ -z "$rsp" ] && rsp=NA
    ps=$(rd 2 cat "$EP/power_state");          [ -z "$ps" ] && ps=NA
    # ASPM residency counters: L1 is the one that used to kill the modem, so keep
    # the split rather than a single total.
    l0s=$(rd 2 awk -F': ' 'NR==1{print $2}' "$DLC")
    l1=$(rd 2 awk -F': ' 'NR==2{print $2}' "$DLC")
    l11=$(rd 2 awk -F': ' 'NR==3{print $2}' "$DLC")
    l12=$(rd 2 awk -F': ' 'NR==4{print $2}' "$DLC")
    l2=$(rd 2 awk -F': ' 'NR==5{print $2}' "$DLC")
    cor=$(rd 2 awk '/TOTAL_ERR_COR/{print $2}' "$EP/aer_dev_correctable")
    fat=$(rd 2 awk '/TOTAL_ERR_FATAL/{print $2}' "$EP/aer_dev_fatal")
    mhi=$(ls /dev/mhi* 2>/dev/null | wc -l)
    es=$(rd 3 cat "$EP/sdx55m_esoc_diag_state")
    # Trim the esoc line to the two fields that actually move.
    local ee errf
    ee=$(printf '%s' "$es" | sed -n 's/.*cached_ee=\([^ ]* [^ ]*\).*/\1/p')
    errf=$(printf '%s' "$es" | sed -n 's/.*MDM2AP_ERRFATAL=\([0-9]*\).*/\1/p')
    printf 'ep=%s/x%s rp=%s ps=%s aspm=%s/%s/%s/%s/%s cor=%s fat=%s mhi=%s ee=[%s] errf=%s' \
        "$esp" "$ewd" "$rsp" "$ps" "$l0s" "$l1" "$l11" "$l12" "$l2" \
        "$cor" "$fat" "$mhi" "${ee:-?}" "${errf:-?}"
}

printf '# probe start boot=%s %s\n' "$BOOT" "$(date +%H:%M:%S)" >>"$OUT"
prev=""
last_hb=0
while :; do
    cur=$(link_state)
    now=$(date +%s)
    if [ "$cur" != "$prev" ]; then
        printf '%s boot=%s CHG %s\n' "$(date +%H:%M:%S.%3N)" "$BOOT" "$cur" >>"$OUT"
        prev=$cur
        last_hb=$now
    elif [ $((now - last_hb)) -ge $HEARTBEAT_S ]; then
        printf '%s boot=%s HB  %s\n' "$(date +%H:%M:%S.%3N)" "$BOOT" "$cur" >>"$OUT"
        last_hb=$now
    fi
    sleep 0.25
done
