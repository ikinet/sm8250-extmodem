#!/bin/sh
# lmi-kmsg-snap.sh - keep a synced tail of the kernel log on ext4.
#
# Why: the host wedges hard at the SBL->AMSS handover (no panic, no pstore), so
# the kernel ring buffer and any dirty page cache go with it. journald's default
# SyncIntervalSec=5min loses up to five minutes of the exact window we care
# about.
#
# Two tails, because one is not enough:
#   * raw - the last lines whatever they are. During an upload that is all
#     Sahara flood, but the chan2/chan3 ring pointers in it are the most precise
#     "how far did it get" marker there is.
#   * filtered - the flood removed, so the last driver action that was not a
#     packet completion stays visible.
#
# A filtered-only snapshot was the first version and it was useless: once the
# flood starts no non-flood line is ever produced again, so the filtered tail
# froze at the start of the round and the file never advanced.
FLOOD='SAHARA UL completion|SAHARA data er1|SAHARA xfer event|SAHARA poll drained|SAHARA DL TRE|queued grouped|SBL RX TRE|SAHARA RX short|SAHARA RX packet'
OUT=${OUT:-/var/log/lmi-dmesg-snap.log}

# Keep the previous boot's file. Without this the service starts two seconds
# after the reboot and overwrites the only record of the wedge (m1405: the
# snapshot was read back full of the *new* boot's lines).
[ -s "$OUT" ] && mv "$OUT" "$OUT.prev"

while :; do
    {
        echo "=== raw tail"
        dmesg | tail -80
        echo "=== filtered tail"
        dmesg | grep -vE "$FLOOD" | tail -200
        echo "=== flood lines in buffer: $(dmesg | grep -cE "$FLOOD")"
    } > "$OUT.tmp" 2>/dev/null
    mv "$OUT.tmp" "$OUT" 2>/dev/null
    sync
    sleep 2
done
