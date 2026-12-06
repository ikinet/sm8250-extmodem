#!/bin/bash
# mhi-cap.sh <tag> <count> <interval>  -- periodic MHI snapshots, same script
# on both sides.
#
#   MODE=linux    (default) ssh to $DEV, run scripts/mhi-snap.sh
#   MODE=android  adb shell su -c, run /data/local/tmp/mhi-snap.sh
#
# Why a loop instead of one shot: the interesting thing is not any single
# sample but when each channel leaves STARTED and when the event-ring rp/wp
# stops moving. A 5 s cadence over 3 min gives that without flooding.
set -u
TAG="${1:?usage: mhi-cap.sh <tag> <count> <interval>}"
COUNT="${2:-36}"
IVAL="${3:-5}"
MODE="${MODE:-linux}"
DEV="${DEV:-root@192.168.7.2}"
LOCAL="${LOCAL:-/home/jin/lmi/scripts/mhi-snap.sh}"
OUT="${OUT:-/home/jin/lmi/logs/$TAG.mhi.log}"

mkdir -p "$(dirname "$OUT")"
: > "$OUT"

if [ "$MODE" = "android" ]; then
    adb push "$LOCAL" /data/local/tmp/mhi-snap.sh >/dev/null 2>&1 || {
        echo "adb push failed"; exit 1; }
    adb shell "chmod 755 /data/local/tmp/mhi-snap.sh" >/dev/null 2>&1
    run() { adb shell "su -c 'sh /data/local/tmp/mhi-snap.sh $1'" 2>&1; }
else
    ssh $DEV "cat > /tmp/mhi-snap.sh && chmod 755 /tmp/mhi-snap.sh" < "$LOCAL" \
        >/dev/null 2>&1 || { echo "ssh push failed"; exit 1; }
    run() { ssh $DEV "sh /tmp/mhi-snap.sh $1" 2>&1; }
fi

for i in $(seq 1 "$COUNT"); do
    run "$TAG-$i" >> "$OUT"
    sleep "$IVAL"
done
echo "wrote $OUT ($(wc -l < "$OUT") lines)"
