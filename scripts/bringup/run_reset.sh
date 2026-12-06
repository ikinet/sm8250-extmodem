#!/bin/bash
# One Sahara attempt WITHOUT rebooting the host: reset the modem in place.
#
# run_fast.sh pays ~14 s of host boot for every attempt. That is the wrong thing
# to pay for: the state that has to be cleared is on the modem, not on the host.
#
# Unbinding the MHI PCI driver makes the diag code drop AP2MDM_STATUS, which the
# hardware turns into a modem PON warm reset - the modem goes back to the PBL.
# Removing the PCI function and rescanning the root port then re-enumerates it,
# the driver re-runs the whole boot (BHI load of sbl1.mbn), and the modem ends up
# back in SECONDARY BOOTLOADER with /dev/mhi_sahara0 registered. Measured
# 2026-11-16: 2.26 s from "modem stalled and silent" to "SBL ready".
#
# The one ordering trap: `rescan` must happen *after* the PCIe link is back up.
# Removing the function drops the link; the root port brings it up ~300 ms later.
# Rescanning immediately makes probe fail with "Unable to change power state from
# D3cold to D0" + "Error allocating MSI vectors -22", and AER recovery then gives
# up too. Hence the 1 s sleep - it is load bearing, not cosmetic.
#
# Usage: run_reset.sh <tag> [loader extra args...]
#        FALLBACK_REBOOT=1 run_reset.sh ...   reboot the host instead (old path)
set -u
TAG="$1"; shift
HERE=$(cd "$(dirname "$(readlink -f "$0")")" && pwd)
# shellcheck disable=SC1090
. "$HERE/../lib/device.sh" || exit 1
ROOT=${ROOT:-$DEV_ROOT}
# Best-known set as of M169 (2026-11-16). The DONE delay used to be
# "--done-send-delay-per-mb 1.0 --done-send-delay-cap 2.0"; that was a guess
# about giving the SBL time to settle, and it measured no better than sending
# DONE straight away. Android's ks sends DONE the moment END_OF_IMAGE arrives,
# and with the delay removed the full 12-image chain completed once (r541) and
# the modem reported cached_ee=MISSION MODE. Do not reintroduce the delay
# without an A/B that beats this.
#
# These are always prepended, never replaced: argparse keeps the last value for
# a scalar option, so an argument passed on the command line still wins, and a
# single flag (AB_EXTRA="--continuous") no longer silently throws away the whole
# baseline. Before this, `run_reset.sh r1 --continuous` ran with defaults gone.
#
# DONE_RESTART=0 drops --unsafe-done-restart, which is what makes the loader
# send SAHARA_RESET one second after the final DONE_RESP. The SBL reports
# image_tx_pending=0 ("pending") even on the last image, so that branch fires on
# a full chain too - i.e. we reset the modem ~1 s after AMSS starts running.
# r5428 (2026-11-18) shows AMSS asserting MDM2AP_STATUS at T+0.09 s, ERRFATAL at
# T+0.24 s, and our SAHARA_RESET landing at T+1.07 s, immediately followed by
# reg_state=SYS ERROR and the PCIe link dropping. Whether the reset is the killer
# or the ERRFATAL is real is exactly what DONE_RESTART=0 separates.
DONE_ARGS="--unsafe-done-restart --done-restart-delay 1.0"
if [ "${DONE_RESTART:-1}" = "0" ]; then
    DONE_ARGS=""
fi
# shellcheck disable=SC2086
set -- --sessions 300 --idle-timeout 8 --between-sessions 0.5 \
       --restart-after-packet-delay 1.0 $DONE_ARGS \
       --mode3-close-delay 0.5 --mode3-follow --after-mode3-delay 1.0 \
       --empty-limit 1 --ignore-unknown-rx --hello-mode 0 \
       --done-send-delay-per-mb 0 --done-send-delay-cap 0 "$@"
DEV=$SSH_TARGET
LOGDIR=$LOG_DIR
RLOG="/var/tmp/sahara-$TAG.log"
SLOG="$LOGDIR/lmi-sahara-$TAG-20261115.log"
KLOG="$LOGDIR/lmi-kmsg-$TAG-20261115.log"
SSH="ssh -o ConnectTimeout=5 -o StrictHostKeyChecking=no -o UserKnownHostsFile=/dev/null -o LogLevel=ERROR -o ServerAliveInterval=5 -o ServerAliveCountMax=3"
SCP="scp -o ConnectTimeout=5 -o StrictHostKeyChecking=no -o UserKnownHostsFile=/dev/null -o LogLevel=ERROR -o ServerAliveInterval=5 -o ServerAliveCountMax=3"
LOADER=$KERNEL_SRC/lmi/scripts/lmi-sahara-loader.py

# Fail loudly instead of silently: a full /tmp turns every batch file into a
# 0-byte write and the round "succeeds" with no data (r5429~r5499, 2026-11-18).
AVAIL_KB=$(df -Pk /tmp | awk 'NR==2 {print $4}')
if [ "${AVAIL_KB:-0}" -lt 204800 ]; then
    echo "=== [$TAG] /tmp has only $((AVAIL_KB / 1024)) MB free - aborting before the round"
    exit 1
fi

wait_ssh() {
    local start; start=$(date +%s.%N)
    # 60 attempts x (5 s ConnectTimeout + 0.5 s sleep) is ~5 min. The old 240 was
    # ~20 min, and a wedged USB gadget never recovers no matter how long we wait:
    # r12426/r12427/r12428 each burned 14 min on a host that was already dead.
    for _ in $(seq 1 60); do
        if $SSH $DEV 'true' >/dev/null 2>&1; then
            echo "up after $(echo "$(date +%s.%N) - $start" | bc)s"
            return 0
        fi
        sleep 0.5
    done
    echo "ssh never came back"
    return 1
}

if [ "${FALLBACK_REBOOT:-0}" = "1" ]; then
    echo "=== [$TAG] reboot (fallback path)"
    $SSH $DEV 'sync; systemctl reboot' >/dev/null 2>&1
    sleep 1
    wait_ssh
else
    # In-place reset. Anything that goes wrong here (no SBL after ~18 s) means the
    # PCIe side is wedged for real, and only a host reboot clears it.
    #
    # The 1 s before the first rescan is a measured value. remove() drops the PCIe
    # link and the root port needs longer than 1 s to bring it back, so probe loses
    # the race on the first iteration essentially always (40/40 rounds in
    # r600~r639 fell through to k=2). Tried 2 / 2.5 / 3.5 s: still failed on the
    # first attempt, and the successful probe itself then took 1.5~5.4 s depending
    # on how many SBL poll rounds the driver needed. So the retry is the design,
    # not a fallback, and 1 s keeps the failed iteration short.
    echo "=== [$TAG] modem reset in place"
    # smmu_patch holds the iommu_domain of the modem; drop it while the domain is
    # still alive (the remove() below frees it and would leave a dangling pointer).
    #
    # The whole ssh is wrapped in a client-side `timeout`: mhi_raw's remove path
    # waits on a completion the DIAG channel never delivers once the modem is in
    # SBL, so `rmmod mhi_raw` parks in D state forever. A remote `timeout` cannot
    # help there (SIGKILL does not reach a D-state task), but killing the local
    # ssh does: the round moves on and only that module stays loaded, which the
    # next insmod tolerates. Seen 2026-11-21, after an f3-run.sh capture left
    # mhi_raw loaded: the round sat at "modem reset in place" for 15 minutes.
    timeout 12 $SSH $DEV "rmmod rmtfs_map 2>/dev/null; rmmod smmu_patch 2>/dev/null; rmmod mhi_raw 2>/dev/null; true" >/dev/null 2>&1

    # If the modem is already parked in SBL with a Sahara node there is nothing
    # to reset. That is the normal state after a host reboot, and taking it
    # matters because remove/rescan is precisely what fails to recover a modem
    # that has already started AMSS: it leaves the endpoint in a state only a
    # reboot clears (M198 - two batches in a row aborted on "reset failed" right
    # after the one round that had pushed images). SKIP_RESET_IF_SBL=0 forces the
    # old unconditional behaviour.
    # M263: match reg_ee, NOT cached_ee. cached_ee is the last value the ESOC
    # diag driver *cached*; after a crash it still says SECONDARY BOOTLOADER
    # while the modem is in fact in MISSION MODE, and the Sahara node can still
    # exist from before. mq1 (2026-11-22) pushed a loader into a live mission
    # modem that way: the modem asserted, the endpoint vanished mid-transfer,
    # and the host went down with an AER Completion Timeout 26 s later.
    ALREADY_SBL=""
    if [ "${SKIP_RESET_IF_SBL:-1}" = 1 ]; then
        ALREADY_SBL=$($SSH $DEV 'case "$(cat /sys/bus/pci/devices/*/'$ESOC_ATTR' 2>/dev/null)" in *"reg_ee=SECONDARY BOOTLOADER"*) [ -e /dev/mhi_sahara0 ] && echo yes;; esac' 2>/dev/null)
    fi
    if [ "$ALREADY_SBL" = "yes" ]; then
        echo "=== [$TAG] modem already in SBL - skipping reset"
        RESET_OUT="sbl ready (already in SBL)"
    elif [ "${RESET_MODE:-pcie}" = "sahara" ]; then
        # SAHARA_RESET is the only modem reset that does not touch PCIe, but it has
        # to be fire-and-forget: the EE drops to PRIMARY BOOTLOADER, the driver
        # destroys the MHI device, and anything holding that fd gets ENODEV
        # (r13601). So write RESET, let go, and wait for the node to be re-created
        # once the modem is back in SECONDARY BOOTLOADER.
        echo "=== [$TAG] modem reset via SAHARA_RESET (fire and forget)"
        $SSH $DEV 'timeout 10 python3 -u /root/lmi-sahara-loader.py --reset-modem --reset-modem-fast' \
            >"/tmp/sahara-reset-$TAG.log" 2>&1 || true
        tail -3 "/tmp/sahara-reset-$TAG.log" 2>/dev/null | sed "s/^/=== [$TAG] reset: /"

        RESET_OUT=""
        for n in $(seq 1 40); do
            sleep 1
            RESET_OUT=$($SSH $DEV "ee=\$(cat /sys/bus/pci/devices/*/$ESOC_ATTR 2>/dev/null | head -1); \
                case \"\$ee\" in \
                  *\"reg_ee=SECONDARY BOOTLOADER\"*) \
                     if [ -e /dev/mhi_sahara0 ]; then echo \"sbl ready via sahara reset after ${n}s\"; fi;; \
                esac" 2>/dev/null)
            [ -n "$RESET_OUT" ] && break
        done
        [ -n "$RESET_OUT" ] || RESET_OUT="no SBL after sahara reset"
        echo "=== [$TAG] $RESET_OUT"
    else
    RESET_OUT=$($SSH $DEV "PCI=$MODEM_PCI; RP=$MODEM_RP; "'T0=$(date +%s%N); \
        for k in 1 2 3 4 5 6 7 8; do \
          if [ -e /sys/bus/pci/devices/$PCI ]; then echo 1 > /sys/bus/pci/devices/$PCI/remove 2>/dev/null; fi; \
          if [ "$k" = "1" ]; then sleep 1; else sleep 1.5; fi; \
          echo 1 > /sys/bus/pci/devices/$RP/rescan 2>/dev/null; \
          for w in $(seq 1 16); do \
            case "$(cat /sys/bus/pci/devices/*/'$ESOC_ATTR' 2>/dev/null)" in \
              *"reg_ee=SECONDARY BOOTLOADER"*) \
                 for n in $(seq 1 24); do \
                   if [ -e /dev/mhi_sahara0 ]; then \
                     echo "sbl ready k=$k after $(( ($(date +%s%N)-T0)/1000000 )) ms"; exit 0; \
                   fi; \
                   sleep 0.25; \
                 done;; \
            esac; \
            sleep 0.25; \
          done; \
        done; echo "no SBL after reset"; exit 1' 2>&1)
    fi
    echo "$RESET_OUT" | sed "s/^/=== [$TAG] /"
    case "$RESET_OUT" in
        *"sbl ready"*) ;;
        *)
            if [ "${RESET_REBOOT:-0}" = 1 ]; then
                echo "=== [$TAG] reset failed - rebooting host"
                $SSH $DEV 'sync; systemctl reboot' >/dev/null 2>&1
                sleep 1
                wait_ssh || exit 1
            else
                # A host reboot is the most dangerous step in the whole flow: both
                # hard wedges so far (r12423~r12428, r12602~r12603) started on the
                # round right after one. Skipping the round keeps the device in a
                # state a human can still reach over ssh; the batch decides whether
                # to keep going (MAX_RESET_FAIL).
                echo "=== [$TAG] reset failed - skipping round (no host reboot)"
                exit 3
            fi
            ;;
    esac
fi

# The modem writes to 0x64100000 (this bus's ECAM window) with SID 0x1d00 during
# the Sahara push, and an ECAM write from a device is a bus violation: the SMMU
# raises a context fault, the root port sees Multiple Uncorrectable (Fatal) AER,
# and the AER recovery path resets the modem off the bus for good (r12901 died at
# image=41 this way). smmu_patch maps that iova to a scratch page so the write
# never reaches ECAM. It used to be loaded at T+10s of the post-run sampling,
# which is far too late - the fault happens while images are still going up.
if [ "${SMMU_EARLY:-0}" = 1 ]; then
    $SSH $DEV 'insmod /root/smmu_patch.ko 2>&1 | head -2; dmesg | grep smmu_patch | tail -1' \
        2>/dev/null | sed "s/^/  /"
fi

# Kernel-side knobs have to be re-applied after every reboot: a module parameter
# of a built-in driver goes back to its default. Setting it here, right before
# the loader runs, is the only place that survives a mid-batch host reboot.
#   HIRES_US=500 run_reset.sh ...   poll the event ring with an hrtimer
if [ -n "${HIRES_US:-}" ]; then
    $SSH $DEV "echo $HIRES_US > /sys/module/mhi_sahara_diag/parameters/drain_hires_us" \
        >/dev/null 2>&1 || echo "  WARN: could not set drain_hires_us=$HIRES_US"
    echo "  drain_hires_us=$($SSH $DEV 'cat /sys/module/mhi_sahara_diag/parameters/drain_hires_us' 2>/dev/null)"
fi
#   ZERO_REREAD=20 run_reset.sh ...   re-read RX buffers that arrived all zero
#
# M183: the stall is a device request (len 20 = READ_DATA) that the driver reads
# as all-zero, calls invalid and drops, so the device waits for an answer that
# never comes. The driver can park such a buffer and re-read it later, which is
# exactly what a stale cache line needs (the second read refetches from DRAM).
# That hook is off by default (zero_reread_ms=0). Always write the value, 0
# included: the parameter is sticky across rounds.
if [ -n "${ZERO_REREAD:-}" ]; then
    $SSH $DEV "echo $ZERO_REREAD > /sys/module/mhi_sahara_diag/parameters/zero_reread_ms" \
        >/dev/null 2>&1 || echo "  WARN: could not set zero_reread_ms=$ZERO_REREAD"
    echo "  zero_reread_ms=$($SSH $DEV 'cat /sys/module/mhi_sahara_diag/parameters/zero_reread_ms' 2>/dev/null)"
fi
#   MISSION_RESET_CMD=0 run_reset.sh ...   do not reset the MHI command ring on the EE change
#
# M184: r6007 completed all 12 images, the EE flipped to MISSION MODE, and 10 ms
# later the device asserted MDM2AP_ERRFATAL (SYS ERROR) - right after this driver
# reset the command ring and queued START for IPCR (chan 20). The reset is an
# M170 workaround for the AMSS inheriting the SBL's stale cmd TREs; turn it off
# to see whether the AMSS dies on its own or because of that reset.
if [ -n "${MISSION_RESET_CMD:-}" ]; then
    $SSH $DEV "echo $MISSION_RESET_CMD > /sys/module/mhi/parameters/mission_reset_cmd_ring" \
        >/dev/null 2>&1 || echo "  WARN: could not set mission_reset_cmd_ring=$MISSION_RESET_CMD"
    echo "  mission_reset_cmd_ring=$($SSH $DEV 'cat /sys/module/mhi/parameters/mission_reset_cmd_ring' 2>/dev/null)"
fi
#   MISSION_POLL=0 run_reset.sh ...   do not poll the MHI event rings after the EE change
#
# M186: the control event ring (er0) carries the command completions and the
# device's own state-change events, and MSI never fires on this platform, so
# after the EE switch nothing drains it: START_CHAN completes on the device side
# but the host times out after 8 s, and the M3 state-change event is lost the
# same way. mhi_mission_poll_ms (default 20) is the replacement poller. Always
# write the value, 0 included, so the A/B arm is explicit.
if [ -n "${MISSION_POLL:-}" ]; then
    $SSH $DEV "echo $MISSION_POLL > /sys/module/mhi/parameters/mission_poll_ms" \
        >/dev/null 2>&1 || echo "  WARN: could not set mission_poll_ms=$MISSION_POLL"
    echo "  mission_poll_ms=$($SSH $DEV 'cat /sys/module/mhi/parameters/mission_poll_ms' 2>/dev/null)"
fi

# KEEP_DMESG=1 leaves the ring buffer alone so the reset-phase probe/EE logs
# survive into the post-run dump; without it every round starts clean.
if [ "${KEEP_DMESG:-0}" = 1 ]; then DMESG_CLEAR=true; else DMESG_CLEAR="dmesg -C"; fi

echo "=== [$TAG] push loader"
# Each ssh/scp is a fresh connection (~0.7 s). Two of them per round is 1.5 s of
# the 28 s budget, and the loader only changes when I edit it.
LOCAL_MD5=$(md5sum "$LOADER" | cut -d' ' -f1)
REMOTE_MD5=$($SSH $DEV 'md5sum /root/lmi-sahara-loader.py 2>/dev/null | cut -d" " -f1')
if [ "$LOCAL_MD5" = "$REMOTE_MD5" ]; then
    echo "  loader unchanged ($LOCAL_MD5)"
else
    $SCP "$LOADER" "$DEV:/root/lmi-sahara-loader.py" >/dev/null || { echo "scp failed"; exit 1; }
    $SSH $DEV 'chmod +x /root/lmi-sahara-loader.py'
fi

# M199: the Completion Timeout that kills the host is reported by the ROOT PORT,
# not by the endpoint, so mhi's pci_aer_off (endpoint Device Control only) does
# not stop AER recovery. Clear the same four reporting bits on 0002:00:00.0
# before every push. With this in place r14131 completed the full 12-image chain
# (94.2 MB) and the host stayed up - the first time that has ever happened here.
# A host reboot restores the bits, so it has to run once per boot.
RP_AER_MD5=$(md5sum "$HERE/rp-aer-off.py" | cut -d' ' -f1)
if [ "$($SSH $DEV 'md5sum /root/rp-aer-off.py 2>/dev/null | cut -d" " -f1')" != "$RP_AER_MD5" ]; then
    $SCP "$HERE/rp-aer-off.py" "$DEV:/root/rp-aer-off.py" >/dev/null 2>&1 || true
fi
$SSH $DEV 'python3 /root/rp-aer-off.py 2>&1' | sed "s/^/=== [$TAG] /"

# M202: QMI-RFS hands the modem a buffer it addresses by physical address, so the
# buffer needs a 1:1 entry in the modem's own IOMMU domain (the XPU grant is
# refused on this device). The domain is freed by remove/rescan, so the mapping
# has to be re-applied after the reset and before any image goes in.
RM_KO="$ROOT/kernel/rmtfs_map/rmtfs_map.ko"
if [ -f "$RM_KO" ]; then
    RM_MD5=$(md5sum "$RM_KO" | cut -d' ' -f1)
    if [ "$($SSH $DEV 'md5sum /root/rmtfs_map.ko 2>/dev/null | cut -d" " -f1')" != "$RM_MD5" ]; then
        $SCP "$RM_KO" "$DEV:/root/rmtfs_map.ko" >/dev/null 2>&1 || true
    fi
    $SSH $DEV 'rmmod rmtfs_map 2>/dev/null; insmod /root/rmtfs_map.ko 2>&1' | sed "s/^/=== [$TAG] /"
fi

# M205: the modem DMA-writes into 0x64100000-0x641fffff, the host's PCIe ECAM
# window. Unmapped, every write is a Translation Fault the modem never gets a
# completion for, and a write into the controller's config window that is not
# acknowledged can wedge the AXI path and take the whole SoC with it - the three
# hangs of 2026-11-20 all froze USB *and* WiFi and left the screen mid-frame.
# Map the whole window to scratch pages BEFORE any image goes in, because the
# window is touched while AMSS starts, which is when the hangs happened.
SP_KO="$ROOT/kernel/smmu_patch/smmu_patch.ko"
if [ -f "$SP_KO" ]; then
    SP_MD5=$(md5sum "$SP_KO" | cut -d' ' -f1)
    if [ "$($SSH $DEV 'md5sum /root/smmu_patch.ko 2>/dev/null | cut -d" " -f1')" != "$SP_MD5" ]; then
        $SCP "$SP_KO" "$DEV:/root/smmu_patch.ko" >/dev/null 2>&1 || true
    fi
    $SSH $DEV 'rmmod smmu_patch 2>/dev/null; insmod /root/smmu_patch.ko 2>&1; dmesg | grep smmu_patch | tail -1' \
        | sed "s/^/=== [$TAG] /"
fi

# The only console is tty0 (the phone's framebuffer) and fbcon writes are
# synchronous, so a burst of SMMU dev_err lands exactly while the loader is doing
# its 0.5 s round trips. Quiet it; the ring buffer keeps every line.
PRINTK="${PRINTK:-1}"
$SSH $DEV "echo $PRINTK > /proc/sys/kernel/printk" >/dev/null 2>&1
$SCP "$DEV:/var/lib/systemd/pstore/console-ramoops-0" "$LOGDIR/lmi-console-prev-$TAG-20261115.log" >/dev/null 2>&1 || true

$SSH $DEV "echo performance > /sys/module/pcie_aspm/parameters/policy 2>/dev/null; echo on > /sys/bus/pci/devices/$MODEM_PCI/power/control 2>/dev/null; $DMESG_CLEAR; cat /dev/kmsg > /var/tmp/kmsg-$TAG.raw 2>/dev/null & KMSG=\$!; \
timeout 400 /root/lmi-sahara-loader.py --log-file $RLOG $* ${LOADER_EXTRA:-}; \
if grep -q 'end_of_image: image=6 status=0' $RLOG 2>/dev/null; then TAIL=${POST_SECS:-45}; if [ "${MHI_RAW_CHANS:-IPCR}" != none ]; then insmod /root/mhi_raw.ko chans=${MHI_RAW_CHANS:-IPCR} 2>/dev/null; fi; else TAIL=2; fi; \
: > /var/tmp/post-$TAG.txt; \
i=0; while [ \$i -lt \$TAIL ]; do \
  echo on > /sys/bus/pci/devices/$MODEM_PCI/power/control 2>/dev/null; \
  echo \"T+\${i}s \$(cat /sys/bus/pci/devices/*/$ESOC_ATTR 2>/dev/null)\" >> /var/tmp/post-$TAG.txt; \
  if [ \$i -eq 5 ] || [ \$i -eq 15 ]; then \
    N=\$(timeout 12 python3 -u /root/qrtr-probe.py 4 0 2>/dev/null | grep -c NEW_SERVER); \
    echo \"services t=\${i}s n=\$N\" >> /var/tmp/post-$TAG.txt; \
    if [ \"\$N\" -ge 50 ]; then echo \"GOLD t=\${i}s services=\$N\" >> /var/tmp/post-$TAG.txt; fi; fi; \
  if [ \$i -eq 5 ] || [ \$i -eq 15 ] || [ \$i -eq 25 ]; then \
    echo \"efs t=\${i}s \$(dmesg | grep -c 'mhi0_EFS: RX') rx \$(dmesg | grep -c 'ERRFATAL=1')\" >> /var/tmp/post-$TAG.txt; \
    dmesg | grep -E 'mhi0_EFS: RX|mhi0_QMI1: RX' | tail -4 >> /var/tmp/post-$TAG.txt; fi; \
  if [ \$i -eq 5 ]; then { echo '--- rmtfs_mem ---'; \
     insmod /lib/modules/*/kernel/drivers/soc/qcom/rmtfs_mem.ko 2>&1 | grep -v 'File exists'; \
     ls -l /dev/qcom_rmtfs_mem* 2>&1; \
     echo \"rmtfs=\$(systemctl is-active rmtfs) since=\$(systemctl show rmtfs -p ActiveEnterTimestamp --value)\"; \
     echo '--- rmtfs ---'; tail -40 /var/log/rmtfs.log 2>/dev/null; \
     echo '--- qrtr ---'; timeout 10 python3 -u /root/qrtr-probe.py 5 0 2>&1 | head -60; \
     echo '--- qmi DMS Get IDs ---'; if [ "${QMI_PROBE:-0}" = 1 ]; then timeout 20 python3 -u /root/qmi-probe.py dms get-ids; fi 2>&1 | head -30; } >> /var/tmp/post-$TAG.txt 2>&1; fi; \
  if [ \$i -eq 10 ]; then { echo '--- rmtfs after 5s ---'; wc -l /var/log/rmtfs.log 2>/dev/null; tail -30 /var/log/rmtfs.log 2>/dev/null; \
     echo '--- smmu_patch status ---'; \
     dmesg | grep smmu_patch | tail -2; \
     echo \"faults now=\$(dmesg | grep -c 'Unhandled context fault')\"; } >> /var/tmp/post-$TAG.txt 2>&1; fi; \
  if [ \$i -eq 15 ]; then { echo '--- qmi DMS Get Revision (0x0023) ---'; if [ "${QMI_PROBE:-0}" = 1 ]; then timeout 20 python3 -u /root/qmi-probe.py dms get-revision; fi 2>&1 | head -30; \
     echo '--- qmi NAS Get Serving System ---'; if [ "${QMI_PROBE:-0}" = 1 ]; then timeout 20 python3 -u /root/qmi-probe.py nas get-serving-system; fi 2>&1 | head -30; \
     echo \"faults t=15s=\$(dmesg | grep -c 'Unhandled context fault')\"; } >> /var/tmp/post-$TAG.txt 2>&1; fi; \
  if [ \$i -eq 25 ]; then { echo '--- qmi DMS Get Model + Hardware Revision ---'; if [ "${QMI_PROBE:-0}" = 1 ]; then timeout 20 python3 -u /root/qmi-probe.py dms get-model; fi 2>&1 | head -20; \
     if [ "${QMI_PROBE:-0}" = 1 ]; then timeout 20 python3 -u /root/qmi-probe.py dms get-hardware-revision; fi 2>&1 | head -20; \
     echo \"faults t=25s=\$(dmesg | grep -c 'Unhandled context fault')\"; } >> /var/tmp/post-$TAG.txt 2>&1; fi; \
  sleep 5; i=\$((i+5)); \
done; \
{ for d in /sys/bus/pci/devices/*; do echo \"\$d vendor=\$(cat \$d/vendor) device=\$(cat \$d/device)\"; done; echo ---; \
  ls -l /sys/bus/mhi/devices/ /dev/mhi* 2>&1; echo ---; \
  for c in /sys/bus/mhi/devices/*/channels/*; do echo \"\$c \$(cat \$c/name 2>/dev/null)\"; done 2>&1; echo ---; \
  dmesg | grep -Ei 'mhi|pci|sdx55|esoc' | grep -v 'DL TRE' | tail -30; } >> /var/tmp/post-$TAG.txt 2>&1; \
kill \$KMSG 2>/dev/null; true" 2>&1 | tail -6
# One connection instead of three: the three logs are small enough that a single
# tar stream beats three scp handshakes.
$SSH $DEV "tar cf - -C /var/tmp sahara-$TAG.log kmsg-$TAG.raw post-$TAG.txt 2>/dev/null" > "/tmp/bundle-$TAG.tar" 2>/dev/null
rm -rf "/tmp/b-$TAG" && mkdir -p "/tmp/b-$TAG"
if tar xf "/tmp/bundle-$TAG.tar" -C "/tmp/b-$TAG" 2>/dev/null; then
    cp "/tmp/b-$TAG/sahara-$TAG.log" "$SLOG" 2>/dev/null || echo "log pull failed"
    mv "/tmp/b-$TAG/kmsg-$TAG.raw" "/tmp/kmsg-$TAG.raw" 2>/dev/null || echo "kmsg pull failed"
    mv "/tmp/b-$TAG/post-$TAG.txt" "/tmp/post-$TAG.txt" 2>/dev/null || echo "post pull failed"
else
    echo "bundle pull failed"
fi
# /tmp is a 7.6 GB tmpfs. Leaving the per-round tar, extracted directory and kmsg
# raw behind filled it after ~4100 rounds: from r5429 on every /tmp/batch-*.out
# was a 0-byte file and the batch looked like it was running while producing no
# data. Everything worth keeping has been copied into $LOGDIR by this point.
rm -f "/tmp/bundle-$TAG.tar"
rm -rf "/tmp/b-$TAG"

grep -Ei "mhi|sahara|smmu|sdx55|esoc" "/tmp/kmsg-$TAG.raw" 2>/dev/null | \
    awk -F';' '{ split($1, f, ","); printf "[%d.%06d] %s\n", f[3]/1000000, f[3]%1000000, $2 }' > "$KLOG"
rm -f "/tmp/kmsg-$TAG.raw"
echo "--- last packets"
grep -E "read_data:|end_of_image:|stall_probe|session:|summary:" "$SLOG" 2>/dev/null | tail -12
echo "--- post-run EE"
head -2 "/tmp/post-$TAG.txt" 2>/dev/null
