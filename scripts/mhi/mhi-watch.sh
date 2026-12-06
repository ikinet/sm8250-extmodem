#!/bin/sh
# mhi-watch.sh <tag> <secs> [ival]
#
# Runs on the device (ArmadaOS) and is the only long-lived piece of a round, so
# nothing depends on the host staying connected -- an assert can take the host
# down, and the host-side loop died exactly that way in m1 (one snapshot out of
# fifty).
#
# Two writers, both append-only on the rootfs:
#   /var/tmp/<tag>.mhi.log    mhi-snap.sh every <ival> s: MHI states, per-channel
#                             state/rp/wp, event rings, MSI counts, PCIe link
#   /var/tmp/<tag>.bar0.log   bar0-sfr.py restarted in a loop: BAR0/BAR2 ASCII
#                             scan for the modem's own SFR crash reason
TAG="${1:?usage: mhi-watch.sh <tag> <secs> [ival]}"
SECS="${2:-300}"
IVAL="${3:-5}"
LOG="/var/tmp/$TAG.mhi.log"
BAR="/var/tmp/$TAG.bar0.log"
END=$(( $(date +%s) + SECS ))

: > "$LOG"
: > "$BAR"

# The BAR mapping is invalidated by every PCIe remove/rescan and by the modem
# resetting, and Python cannot survive that (SIGBUS), so relaunch until time is
# up.  -u keeps the log usable when the process is killed mid-run.  100 Hz is
# the point: M240 measured the AMSS -> SYS ERROR switch at under 50 ms, so a
# 10 Hz scan can walk right past the SFR window (which is what m1 did).
(
    while [ "$(date +%s)" -lt "$END" ]; do
        python3 -u /root/bar0-trace.py 60 "$BAR" 20
        sleep 0.3
    done
) &

i=0
while [ "$(date +%s)" -lt "$END" ]; do
    sh /root/mhi-snap.sh "$TAG-$i" >> "$LOG" 2>&1
    i=$((i + 1))
    sleep "$IVAL"
done

echo "mhi-watch: $i snapshots -> $LOG"
