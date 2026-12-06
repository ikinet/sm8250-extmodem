#!/bin/bash
# auto-round.sh <first-round-number> <max-rounds>
#
# The handover is a coin flip: m1401/m1402/m1405/m1407 the modem's AMSS died and
# took the host with it, m1406 survived. Babysitting that by hand costs a
# reboot and a round of typing each time, so this loops until one survives and
# then immediately starts sampling RF state over ONE socket.
#
# Success is decided the same way the round decides it: `cached_ee=MISSION MODE`
# with the Sahara node gone. next-round.sh prints "host survived the handover".
set -u
FIRST=${1:-1408}
MAX=${2:-5}
cd /home/jin/lmi/scripts || exit 1
SSH="ssh -o ConnectTimeout=6 -o ServerAliveInterval=5 -o ServerAliveCountMax=3 -o StrictHostKeyChecking=no -o UserKnownHostsFile=/dev/null -o LogLevel=ERROR"
DEV=root@192.168.7.2

wait_up() {
    for n in $(seq 1 40); do
        if $SSH $DEV true 2>/dev/null; then return 0; fi
        sleep 8
    done
    return 1
}

for i in $(seq 0 $((MAX - 1))); do
    tag="m$((FIRST + i))"
    echo "########## attempt $((i + 1))/$MAX  tag=$tag  $(date +%H:%M:%S)"
    if ! wait_up; then echo "    device never came back"; exit 1; fi
    ./next-round.sh "$tag" >"/tmp/$tag.run" 2>&1
    grep -E '^=== |^    cached_ee|^    uptime|^    MDM2AP|packets=|stop_after_gone|host survived|not in mission' "/tmp/$tag.run" | tail -12
    if grep -q 'host survived the handover' "/tmp/$tag.run"; then
        echo "########## $tag survived the handover"
        # The modem comes up in OFFLINE (dms get-operating-mode TLV 0x01 = 0x03,
        # libqmi: "Device has deactivated RF and is partially shutdown"). That is
        # the whole reason radio_if is 0x00 and it never scans - nothing ever
        # told it to go online. A real RIL does this right after the modem boots.
        # set-operating-mode online was refused with DMS error 0x34, so probe
        # the three modes in one socket: offline(3) and low-power(1) first. If
        # those are accepted and only online(0) is refused, the modem is
        # deliberately blocking RF rather than not understanding the request.
        echo "=== operating-mode probe: offline(3) -> low-power(1) -> online(0)"
        echo "=== RF watch: 12 samples x 20 s, one socket"
        # get-power-state is safe; get-serving-system has answered twice now but
        # is still the one that asserts when NAS is not up, so keep the list short.
        # get-operating-mode first: it carries Hardware Restricted Mode, the one
        # field that explains a modem that is up, sees the SIM, and still has
        # radio_if=0x00. get-serving-system goes last because it is the one that
        # stopped answering at sample 3 of m1411 and dropped the modem to SBL.
        SEQ="dms get-operating-mode,dms get-power-state,dms get-ids"
        SEQ="$SEQ,uim get-card-status,nas get-serving-system"
        ACTS="--act 'dms 0x002e 01010300' --act 'dms 0x002e 01010100' --act 'dms 0x002e 01010000'"
        timeout 400 $SSH $DEV "timeout -k 5 340 python3 -u /root/qmi-probe.py --seq '$SEQ' --gap 0.4 --force $ACTS --repeat 12 --repeat-gap 20 2>&1" \
            | tee "/tmp/rf-$tag.txt" | grep -E 'sample|TLV 0x01 len=6|TLV 0x02 result|NO REPLY|^  ='
        echo "--- final state"
        $SSH $DEV 'cat /sys/bus/pci/devices/*/sdx55m_esoc_diag_state 2>/dev/null | head -1 | grep -o "cached_ee=[A-Z ]*\|MDM2AP_STATUS=[0-9]\|MDM2AP_ERRFATAL=[0-9]" | tr "\n" " "'
        echo
        exit 0
    fi
    echo "    $tag died; waiting for the reboot"
done
echo "########## no surviving round in $MAX attempts"
exit 1
