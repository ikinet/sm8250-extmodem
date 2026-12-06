#!/bin/bash
# One-reboot fast Sahara run: single session, log to a file on the device so the
# SSH pipe stays out of the per-packet round trip. The driver rebuilds the channel
# on its own whenever the device goes quiet, so the loader stays a plain responder.
# Usage: run_fast.sh <tag> [loader extra args...]
set -u
TAG="$1"; shift
# 不传参数时用标准实验配置。空会话上限压到 2 是重点：设备停死后
# 每多等一个空会话就是 15 s，之前 --empty-limit 40 让一轮白跑 6 分钟。
if [ $# -eq 0 ]; then
    set -- --sessions 300 --idle-timeout 15 --between-sessions 0.5 \
           --restart-after-packet-delay 0.5 --unsafe-done-restart --done-restart-delay 0.5 \
           --mode3-close-delay 0.5 --mode3-follow --after-mode3-delay 1.0 \
           --empty-limit 2 --ignore-unknown-rx --hello-mode 0
fi
DEV=root@192.168.7.2
LOGDIR=/home/jin/lmi/logs
RLOG="/var/tmp/sahara-$TAG.log"
SLOG="$LOGDIR/lmi-sahara-$TAG-20261115.log"
KLOG="$LOGDIR/lmi-kmsg-$TAG-20261115.log"
SSH="ssh -o ConnectTimeout=5 -o StrictHostKeyChecking=no -o UserKnownHostsFile=/dev/null -o LogLevel=ERROR -o ServerAliveInterval=5 -o ServerAliveCountMax=3"
SCP="scp -o ConnectTimeout=5 -o StrictHostKeyChecking=no -o UserKnownHostsFile=/dev/null -o LogLevel=ERROR -o ServerAliveInterval=5 -o ServerAliveCountMax=3"
LOADER=/home/jin/lmi/kernel/lmi-kernel-upgrade/src/lmi/scripts/lmi-sahara-loader.py

echo "=== [$TAG] reboot"
$SSH $DEV 'sync; systemctl reboot' >/dev/null 2>&1
sleep 1

echo "=== [$TAG] wait for ssh"
BOOT_START=$(date +%s.%N)
for i in $(seq 1 240); do
    if $SSH $DEV 'true' >/dev/null 2>&1; then
        echo "up after $(echo "$(date +%s.%N) - $BOOT_START" | bc)s"
        break
    fi
    sleep 0.5
done

echo "=== [$TAG] push loader"
$SCP "$LOADER" "$DEV:/root/lmi-sahara-loader.py" >/dev/null || { echo "scp failed"; exit 1; }
$SSH $DEV 'chmod +x /root/lmi-sahara-loader.py'

if [ -n "${SAHARA_PARAMS:-}" ]; then
    echo "=== [$TAG] params: $SAHARA_PARAMS"
    CMDS=""
    for kv in $SAHARA_PARAMS; do
        CMDS="$CMDS echo ${kv#*=} > /sys/module/mhi_sahara_diag/parameters/${kv%%=*};"
    done
    $SSH $DEV "$CMDS grep -H . /sys/module/mhi_sahara_diag/parameters/* 2>/dev/null | grep -E 'ring_(dl|ul)_db_after_ul|drain_interval|auto_restart|stall_restarts'"
fi

echo "=== [$TAG] loader: $*"
# SSH answering does not mean the modem is ready. On a slow boot the MHI
# controller is still in PON/RESET when the loader opens, the run gets zero
# packets and the whole attempt is wasted (r133/r140/r144/r146/r147/r150).
# Wait for the SBL to report itself before starting.
$SSH $DEV 'for w in $(seq 1 40); do
    case "$(cat /sys/bus/pci/devices/*/sdx55m_esoc_diag_state 2>/dev/null)" in
        *"cached_ee=SECONDARY BOOTLOADER"*) echo "sbl ready after ${w}s"; exit 0;;
    esac
    sleep 1
done; echo "sbl never came up"' | sed "s/^/=== [$TAG] /"
# The only console is tty0 - the phone's own framebuffer (see /proc/consoles).
# console_loglevel is 4, so every SMMU dev_err reaches fbcon, and fbcon writes
# are synchronous: a burst of ~16 faults x 3 lines lands exactly while the modem
# is starting and while the loader is doing its 0.5 s round trips. Quiet the
# console for the run; the ring buffer keeps every line, so nothing is lost.
PRINTK="${PRINTK:-1}"
$SSH $DEV "echo $PRINTK > /proc/sys/kernel/printk; cat /proc/sys/kernel/printk" | sed "s/^/=== [$TAG] printk($PRINTK) /"
# The console tail of the boot that just died only exists in ramoops; systemd
# moves it here at boot. This is the one window SSH cannot cover - the last
# seconds before a reboot - so grab it before the next run overwrites it.
$SCP "$DEV:/var/lib/systemd/pstore/console-ramoops-0" "$LOGDIR/lmi-console-prev-$TAG-20261115.log" >/dev/null 2>&1 || true
# Stream /dev/kmsg to a file for the whole run: with one restart line every
# 150 ms the 1 MiB ring wraps long before the loader exits and the interesting
# first seconds are gone.
#
# The 15 s tail matters for the one run in eight that finishes the whole image
# chain: after the DONE for image 6 the SBL jumps to AMSS and the MHI device
# disappears (the loader exits with ENODEV). Whatever the host does with the
# PCIe endpoint next - link bounce, re-enumeration, a new MHI instance - happens
# in those seconds and is gone from the ring buffer if we do not grab it.
# The tail matters for the one run in ten that finishes the whole image chain:
# after the DONE for image 6 the SBL jumps to AMSS, the MHI device disappears and
# the loader exits with ENODEV. AMSS then needs ~15 s before the MHI EE flips to
# MISSION MODE, so a fixed short tail samples the state either side of the one
# moment worth seeing. Sample the EE every 5 s instead - 45 s when the chain
# completed, 5 s otherwise - and stop 15 s after MISSION MODE shows up.
$SSH $DEV "dmesg -C; cat /dev/kmsg > /var/tmp/kmsg-$TAG.raw 2>/dev/null & KMSG=\$!; \
timeout 400 /root/lmi-sahara-loader.py --log-file $RLOG $*; \
if grep -q 'end_of_image: image=6 status=0' $RLOG 2>/dev/null; then TAIL=45; else TAIL=5; fi; \
: > /var/tmp/post-$TAG.txt; \
i=0; while [ \$i -lt \$TAIL ]; do \
  echo \"T+\${i}s \$(cat /sys/bus/pci/devices/*/sdx55m_esoc_diag_state 2>/dev/null)\" >> /var/tmp/post-$TAG.txt; \
  if [ \$i -ge 20 ] && grep -q 'MISSION MODE' /var/tmp/post-$TAG.txt; then break; fi; \
  sleep 5; i=\$((i+5)); \
done; \
{ for d in /sys/bus/pci/devices/*; do echo \"\$d vendor=\$(cat \$d/vendor) device=\$(cat \$d/device) class=\$(cat \$d/class)\"; done; echo ---; \
  ls -l /sys/bus/mhi/devices/ /dev/mhi* 2>&1; echo ---; \
  for c in /sys/bus/mhi/devices/*/channels/*; do echo \"\$c \$(cat \$c/name 2>/dev/null)\"; done 2>&1; echo ---; \
  dmesg | grep -Ei 'mhi|pci|sdx55|esoc' | grep -v 'DL TRE' | tail -40; } >> /var/tmp/post-$TAG.txt 2>&1; \
kill \$KMSG 2>/dev/null; true" 2>&1 | tail -20
$SCP "$DEV:$RLOG" "$SLOG" >/dev/null 2>&1 || echo "log pull failed"
$SCP "$DEV:/var/tmp/kmsg-$TAG.raw" "/tmp/kmsg-$TAG.raw" >/dev/null 2>&1 || echo "kmsg pull failed"
$SCP "$DEV:/var/tmp/post-$TAG.txt" "/tmp/post-$TAG.txt" >/dev/null 2>&1 || echo "post pull failed"

echo "=== [$TAG] dmesg"
grep -Ei "mhi|sahara|smmu|sdx55|esoc" "/tmp/kmsg-$TAG.raw" 2>/dev/null | \
    awk -F';' '{ split($1, f, ","); printf "[%d.%06d] %s\n", f[3]/1000000, f[3]%1000000, $2 }' > "$KLOG"
echo "stall restarts: $($SSH $DEV 'cat /sys/module/mhi_sahara_diag/parameters/stall_restarts' 2>/dev/null)"
echo "sahara log lines: $(wc -l < "$SLOG" 2>/dev/null)  kmsg lines: $(wc -l < "$KLOG")"
echo "--- last packets"
grep -E "read_data:|end_of_image:|tx_time:|stall_probe|session:|summary:" "$SLOG" 2>/dev/null | tail -25
echo "--- post-run state"
sed -n '/^---$/,$p' "/tmp/post-$TAG.txt" 2>/dev/null | head -40
echo "--- how the previous boot ended (ramoops console tail)"
tail -4 "$LOGDIR/lmi-console-prev-$TAG-20261115.log" 2>/dev/null
