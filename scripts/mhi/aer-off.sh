#!/usr/bin/env bash
# Silence PCIe AER reporting for the SDX55M endpoint and its root port.
#
# Why: once the AMSS asserts SYS ERROR the endpoint stops decoding its BAR, and
# every register touch from mhi_pci_generic turns into an AER storm (5 s apart,
# forever). Twice now that storm has taken the whole host down: sshd accepts TCP
# but never sends a banner, then ICMP dies, and only a power cycle recovers. The
# mission-mode log we want is on the rootfs and survives, but losing the host
# every attempt makes iterating impossible.
#
# The aer_dev_{correctable,nonfatal,fatal} sysfs files are write-only masks: any
# bit written as 1 is *disabled*. Writing 0 disables nothing, so we write all
# ones instead - the file reports how many bits it accepted.
set -u

DEV=${DEV:-root@192.168.7.2}
SSH="ssh -o ConnectTimeout=5 -o StrictHostKeyChecking=no -o UserKnownHostsFile=/dev/null -o LogLevel=ERROR"

for dev in 0002:01:00.0 0002:00:00.0; do
    for f in aer_dev_correctable aer_dev_nonfatal aer_dev_fatal; do
        p=/sys/bus/pci/devices/$dev/$f
        out=$($SSH "$DEV" "[ -w $p ] && echo ffffffff > $p 2>/dev/null && echo ok || echo skip" 2>/dev/null)
        printf '  %s/%s: %s\n' "$dev" "$f" "${out:-unreachable}"
    done
done

$SSH "$DEV" 'echo "--- still enabled:"; for d in 0002:01:00.0 0002:00:00.0; do for f in aer_dev_correctable aer_dev_nonfatal aer_dev_fatal; do printf "%s/%s " $d $f; head -1 /sys/bus/pci/devices/$d/$f 2>/dev/null; done; done' 2>/dev/null
