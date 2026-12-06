#!/bin/sh
# lmi-screen.sh - mirror the running experiment onto the phone's own screen.
#
# The phone's only console is tty0 (fbcon on the framebuffer), so a plain write
# to /dev/tty0 is what a person looking at the device sees.
#
# Three rules, all learned the hard way:
#
#   * fbcon writes are synchronous. A redraw per log line would land in the
#     middle of the loader's 0.5 s Sahara round trips and change the very timing
#     the batch is trying to measure, so this loop only redraws when the text
#     actually changed and never puts a ticking clock in the header.
#   * It follows the newest non-empty /var/tmp/sahara-*.log, which run_reset.sh
#     already writes, so the host side needs no coordination: a new round's tag
#     shows up by itself.
#   * Staleness is measured by "the log stopped growing", not by mtime. This
#     device has no synced RTC: `date` comes up months behind the mtimes of the
#     files left by the previous boot, so an mtime comparison goes negative and
#     every round looks alive forever.
#
# Runs as lmi-screen.service. Tunables are environment variables in the unit.
TTY=${TTY:-/dev/tty0}
PAT=${PAT:-/var/tmp/sahara-*.log}
LINES=${LINES:-12}
STALL_S=${STALL_S:-25}
POLL=${POLL:-1}

last=""
prev_log=""
prev_lines=""
prev_t=0
while :; do
    log=""
    for f in $(ls -t $PAT 2>/dev/null); do
        if [ -s "$f" ]; then log=$f; break; fi
    done
    if [ -n "$log" ]; then
        lines=$(wc -l < "$log" 2>/dev/null || echo 0)
        now=$(date +%s)
        if [ "$log" != "$prev_log" ] || [ "$lines" != "$prev_lines" ]; then
            prev_log=$log
            prev_lines=$lines
            prev_t=$now
        fi
        idle=$((now - prev_t))
        [ "$idle" -lt 0 ] && { idle=0; prev_t=$now; }
        tag=$(basename "$log" .log)
        ee=$(sed -n 's/.*cached_ee=\([A-Z ]*[A-Z]\).*/\1/p' \
             /sys/bus/pci/devices/0002:01:00.0/sdx55m_esoc_diag_state 2>/dev/null)
        # Only the stalled case shows a number, and only in 5 s steps, so the
        # header does not change while nothing is happening. A finished chain
        # stops growing too, so say what it actually is.
        if grep -q 'end_of_image: image=6 status=0' "$log" 2>/dev/null; then
            state="CHAIN COMPLETE"
        elif [ "$idle" -gt "$STALL_S" ]; then
            state="STALLED $((idle / 5 * 5))s"
        else
            state="running"
        fi
        body=$(tail -n "$LINES" "$log" 2>/dev/null | cut -c1-100)
        cur="lmi SDX55M modem bring-up
$tag   $state
ee: ${ee:-?}
------------------------------------------------------------
$body"
    else
        cur=""
    fi
    if [ -n "$cur" ] && [ "$cur" != "$last" ]; then
        printf '\033[H\033[2J%s\033[J' "$cur" > "$TTY" 2>/dev/null
        last="$cur"
    fi
    sleep "$POLL"
done
