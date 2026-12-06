#!/bin/bash
# Run run_reset.sh repeatedly until the modem reports MISSION MODE.
# Each round is the known ~20% lottery; this just removes the manual retry.
#
# A round that sends 0 packets leaves the modem in the "false SBL" state: the EE
# reads SECONDARY BOOTLOADER and /dev/mhi_sahara0 exists, but the SBL never
# answers HELLO. Skipping the reset then just repeats the same empty round, so a
# 0-packet round forces a real remove/rescan for the next one.
set -u
N=${1:-6}
cd /home/jin/lmi/scripts || exit 1
SSH="ssh -o ConnectTimeout=5 -o StrictHostKeyChecking=no -o UserKnownHostsFile=/dev/null -o LogLevel=ERROR"
DEV=root@192.168.7.2

export SKIP_RESET_IF_SBL=0
for i in $(seq 1 "$N"); do
    tag="m3$(printf '%02d' "$i")"
    echo "=== round $i ($tag) skip_reset=$SKIP_RESET_IF_SBL $(date +%H:%M:%S)"
    ./run_reset.sh "$tag" > "/tmp/$tag.out" 2>&1
    pkts=$(grep -o 'summary: packets=[0-9]*' "/tmp/$tag.out" | tail -1 | cut -d= -f2)
    echo "    packets=${pkts:-?}"
    if [ "${pkts:-0}" = 0 ]; then
        export SKIP_RESET_IF_SBL=0
    else
        export SKIP_RESET_IF_SBL=1
    fi
    ee=$($SSH $DEV 'cat /sys/bus/pci/devices/*/sdx55m_esoc_diag_state 2>/dev/null | head -1')
    echo "    $(echo "$ee" | grep -o 'cached_ee=[A-Z ]*') / $(echo "$ee" | grep -o 'MDM2AP_STATUS=[0-9]')"
    case "$ee" in
        *"cached_ee=MISSION MODE"*) echo "=== MISSION MODE after round $i"; exit 0 ;;
    esac
done
echo "=== still not in mission mode after $N rounds"
exit 1
