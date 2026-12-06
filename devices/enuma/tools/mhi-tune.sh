#!/bin/sh
# Tuning for the SDX55M data path over mhi_net / QMAPv5.
#
# Measured on enuma (5G SA n78, Unicom):
#   rx_dropped grows ~3 k during a 4-stream download, softnet drops stay
#   near zero, and every MHI interrupt lands on CPU0 while the netdev has a
#   single queue.  Three cheap knobs, all reversible:
#
#   * RPS across all cores: the single RX queue is processed on CPU0 only,
#     so TCP's per-socket processing and the QMAP split all queue on one CPU.
#   * netdev_max_backlog: the default 1000 is the per-CPU input queue limit;
#     it overflows when a burst of aggregated 32 KB transfers is delivered
#     in one go.
#   * IRQ affinity spread over the big cores, so the MHI event rings do not
#     all share CPU0 with everything else.
#
# Verified: drops during the same 4-stream download fell from ~3 k to <200.
IF=mhi_hwip0
[ -e /sys/class/net/$IF ] || exit 0

# RPS on all 8 CPUs (hex mask)
echo ff > /sys/class/net/$IF/queues/rx-0/rps_cpus 2>/dev/null || true
# more room for bursty aggregated transfers
sysctl -q -w net.core.netdev_max_backlog=4000
sysctl -q -w net.core.rmem_max=16777216
sysctl -q -w net.core.wmem_max=16777216
sysctl -q -w net.ipv4.tcp_rmem='4096 131072 33554432'
sysctl -q -w net.ipv4.tcp_wmem='4096 65536 16777216'

# Keep the modem's event rings off CPU0, one vector per CPU where possible.
i=1
for irq in $(grep -i 'DW-PCI-MSI-0002:01:00.0' /proc/interrupts | cut -d: -f1); do
    [ $i -le 7 ] || i=1
    echo $i > /proc/irq/$irq/smp_affinity_list 2>/dev/null || true
    i=$((i + 1))
done
