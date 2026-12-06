#!/bin/sh
# Run a list of QMI queries against the live modem, one at a time, and stop the
# moment one of them goes unanswered: an unanswered QMI request is followed by an
# AMSS assert and a hard reset of the host, so there is nothing to gain by
# carrying on.
set -u
OUT=${1:-/var/tmp/qmi-session.txt}
: > "$OUT"
for q in \
    "dms get-manufacturer" \
    "dms get-model" \
    "dms get-revision" \
    "dms get-hardware-revision" \
    "dms get-software-version" \
    "dms get-power-state" \
    "dms get-ids" \
    "nas get-serving-system" \
    "nas get-system-info" \
    "nas get-operator-name" \
    "nas get-signal-info" \
    "nas get-technology-preference" \
    "wds get-packet-service-status" \
    "wds get-data-bearer-technology"
do
    {
        echo "=== qmi $q  ($(date +%H:%M:%S))"
    } >> "$OUT"
    res=$(timeout 12 python3 -u /root/qmi-probe.py $q 2>&1)
    echo "$res" | grep -vE 'NEW_SERVER|looking up|^sent|^    0[0-9a-f]{3} ' >> "$OUT"
    case "$res" in
        *"no reply"*)
            echo "!!! $q got no reply - stopping, the modem is about to assert" >> "$OUT"
            exit 1
            ;;
    esac
    sleep 1
done
echo "all queries answered" >> "$OUT"
