#!/bin/bash
# Bring the modem to mission mode, turn on AMSS F3 messages on the DIAG channel
# and capture them.
#
# Why this shape: /dev/wwan0qcdm0 (mhi_wwan_ctrl) resets the modem the moment it
# is opened (M215), so the DIAG channels are claimed by mhi_raw instead, which
# only queues RX buffers and exposes a write-only debugfs file. The DIAG framing
# is HDLC with a *reflected* CRC-16 (X-25), not the non-reflected CCITT the
# downstream kernel uses - see M215.
#
# Usage: f3-run.sh <tag> [capture_secs] [at_trigger]
#   at_trigger: none | cfun | cfun1
set -u
TAG=${1:-f1}
SECS=${2:-15}
TRIG=${3:-none}
cd /home/jin/lmi/scripts || exit 1
# Hard ceiling on every remote command.  e11 did all of its real work and then
# sat in the tail until the outer 500 s timeout fired -- one ssh that never
# came back cost the round.  Nested `timeout 10 $SSH ...` (ee()) still wins,
# because the outer one fires first.
SSH="timeout 180 ssh -o ConnectTimeout=5 -o ServerAliveInterval=5 -o ServerAliveCountMax=3 -o StrictHostKeyChecking=no -o UserKnownHostsFile=/dev/null -o LogLevel=ERROR"
SCP="scp -o ConnectTimeout=5 -o StrictHostKeyChecking=no -o UserKnownHostsFile=/dev/null -o LogLevel=ERROR"
DEV=root@192.168.7.2
KO=/home/jin/lmi/kernel/lmi-kernel-upgrade/src/lmi/pon-reset/lmi-pon-reset.ko
MHI=/home/jin/lmi/kernel/mhi_raw/mhi_raw.ko
OUT=/tmp/$TAG.log
# Where the raw F3 capture lives ON THE DEVICE. /tmp there is tmpfs, and the
# trigger (AT+CFUN=1) can take the host down, so keep it on the rootfs.
RD=${RD:-/tmp}
# LRD is where the copy lands on this machine. The device path has to survive a
# host reboot (the assert can take the host down), so RD usually points at the
# device rootfs while LRD stays under /tmp.
LRD=${LRD:-/tmp}
: >"$OUT"

say() { echo "$@" | tee -a "$OUT"; }
# Every one of these is bounded on both ends.  A `cat` of an attribute that
# belongs to a PCI function which has been removed but whose driver->remove is
# still parked sits in D state forever, and SIGTERM does not take it out -- so
# an unbounded `ee` leaves one stuck task per call behind it.  m4 did that 16
# times in five minutes (load 16.6, all of it uninterruptible) because the
# pre-reset below removed 0002:01:00.0 and the SBL wait loop kept reading it.
ee() { timeout 10 $SSH $DEV 'timeout 4 cat /sys/bus/pci/devices/*/sdx55m_esoc_diag_state 2>/dev/null | head -1' 2>/dev/null; }
fld() { echo "$1" | grep -o "$2=[^ ]*" | head -1 | cut -d= -f2; }

say "=== [$TAG] start $(date +%H:%M:%S) pre=$(fld "$(ee)" cached_ee)/$(fld "$(ee)" cached_state)"

# Only mhi_raw is ours to drop. smmu_patch backs the modem's stray ECAM DMA
# window (0x64100000, SID 0x1d00) with scratch pages; unloading it while the
# modem is alive lets that write go unhandled -> CmpltTO -> AER -> host reboot
# (seen 2026-11-21, pstore console-ramoops-0). run_reset.sh owns its lifecycle.
# The previous round leaves mhi_raw loaded while the modem is already back in
# SBL, and rmmod then parks in D state in remove_one forever (refcount -1). That
# used to hang this script silently for the whole timeout budget, so bound it the
# same way run_reset.sh does; the stuck module still needs a device reboot.
timeout 12 $SSH $DEV 'auditctl -e 0 2>/dev/null; rmmod mhi_raw 2>/dev/null; true' >/dev/null 2>&1
# PRE_RESET=0 skips the remove/rescan.  It is the right choice when the modem is
# already sitting in SBL/M0 with its PCI function enumerated (a freshly booted
# device), because there is then nothing to un-wedge -- and the remove/rescan is
# itself the thing that can leave 0002:01:00.0's attributes unreadable while its
# driver->remove is still running.  Bound the write as well: it blocks while
# remove_one is in progress.
if [ "${PRE_RESET:-1}" = 1 ]; then
    timeout 20 $SSH $DEV 'echo 1 > /sys/bus/pci/devices/0002:01:00.0/remove' >/dev/null 2>&1
    sleep 1
    $SCP "$KO" "$DEV:/root/lmi-pon-reset.ko" >/dev/null 2>&1
    $SSH $DEV 'rmmod lmi_pon_reset 2>/dev/null; insmod /root/lmi-pon-reset.ko' >/dev/null 2>&1
    sleep 3
    timeout 20 $SSH $DEV 'echo 1 > /sys/bus/pci/rescan' >/dev/null 2>&1
else
    say "=== [$TAG] PRE_RESET=0: modem left where it is (expect SBL/M0)"
fi

# --- claim an arbitrary channel set (CLAIM=) -----------------------------
# M259: Android keeps mhi0_QMI0/QMI1/EFS/IP_CTRL/TF/DCI/RMNET_CTL started for
# the modem's whole life; we leave them at "driver" (unbound) and the modem is
# the only party that ever notices.  CLAIM=<comma list> loads mhi_raw for
# exactly those channels and nothing else, so DIAG/F3 stays out of the picture
# and the round is a clean A/B against the NOMASK baseline.
#
# The insmod itself is done by run_reset.sh, right after the image push reports
# end_of_image (see MHI_RAW_CHANS there).  Doing it here would be undone: the
# chain starts with `rmmod mhi_raw`, which is exactly what ate q3's claim.  The
# post-push point is also the right one -- the mhi0_* channel devices only come
# into existence at MHI READY, so mhi_raw is registered and waiting before the
# first one appears, and each channel is started the moment the bus creates it.
if [ -n "${CLAIM:-}" ]; then
    $SCP "$MHI" "$DEV:/root/mhi_raw.ko" >/dev/null 2>&1
    say "=== [$TAG] claim channels with mhi_raw: $CLAIM (via run_reset.sh)"
    # dmesg to the rootfs, not /tmp: when the modem asserts it can take the host
    # down, and the claim/start lines are the whole point of this round.
    $SSH $DEV "nohup sh -c 'while :; do dmesg >/var/tmp/$TAG.dmesg; sleep 5; done' >/dev/null 2>&1 &" >/dev/null 2>&1
fi

# --- QMI over the QMUX pipes (QMI=) --------------------------------------
# M259: with all eight channels claimed the modem keeps sending a QMI CTL Sync
# (msg 0x0027, tid 0) on mhi0_QMI1 from MHI READY onward and never gets an
# answer.  Android's qcrild registers a client per service on those pipes at
# boot; we only ever bound the channels.  QMI=QMI0,QMI1 starts qmi-qmux.py,
# which waits for the debugfs node itself (so it lands the moment mhi_raw
# binds, no ssh needed at the EE flip), answers Sync, asks Get Version Info and
# allocates a CID per service.  The log goes to the rootfs: the assert can take
# the host down and this file is the whole point of the round.
if [ -n "${QMI:-}" ]; then
    $SCP /home/jin/lmi/scripts/qmi-qmux.py "$DEV:/root/qmi-qmux.py" >/dev/null 2>&1
    $SSH $DEV "rm -f /var/tmp/$TAG.qmi.log; nohup python3 -u /root/qmi-qmux.py --chan $QMI --secs ${QMI_SECS:-600} --alloc-all >/var/tmp/$TAG.qmi.log 2>&1 &" >/dev/null 2>&1
    say "=== [$TAG] QMI client armed on $QMI -> /var/tmp/$TAG.qmi.log"
fi

# --- arm F3 before the chain --------------------------------------------
# The claim+enable step below only runs after run_reset.sh has finished its
# post-processing, which costs ~60 s (POST_SECS, the bar0 dump, the QRTR probe).
# The modem only lives ~100 s after MISSION MODE, so that whole first minute --
# the entire RF bring-up -- used to fall outside the capture (M242: 61 s blind
# spot, we were analysing the last 39 % of its life).  ARM=1 starts a device-side
# watcher before the chain instead: it fires on mhi0_DIAG, which the MHI bus only
# creates once AMSS is running, and does claim+mask+capture in about a second.
ARM=${ARM:-1}
# Default the early trigger to whatever the caller was going to send anyway.
ARM_AT=${ARM_AT-${AT_CMD:-}}
if [ "$ARM" = 1 ]; then
    $SCP "$MHI" "$DEV:/root/mhi_raw.ko" >/dev/null 2>&1
    $SCP /home/jin/lmi/scripts/f3cap.py "$DEV:/root/f3cap.py" >/dev/null 2>&1
    $SCP /home/jin/lmi/scripts/f3-arm.sh "$DEV:/root/f3-arm.sh" >/dev/null 2>&1
    $SCP /home/jin/lmi/scripts/efs-respond.py "$DEV:/root/efs-respond.py" >/dev/null 2>&1
    $SCP /home/jin/lmi/scripts/at_one.py "$DEV:/root/at_one.py" >/dev/null 2>&1
    # The channel list has to be passed as the third argument: f3-arm.sh defaults
    # to DIAG on its own, so a CHANS=... round used to arm the wrong channel.
    $SSH $DEV "chmod +x /root/f3-arm.sh; rm -f $RD/$TAG.f3.raw $RD/$TAG.f3.*.raw; F3_OUTDIR=$RD ARM_AT='${ARM_AT:-}' nohup /root/f3-arm.sh $TAG $((SECS + 90)) ${CHANS:-DIAG} >/dev/null 2>&1 &" >/dev/null 2>&1
    say "=== [$TAG] F3 armed (fires on mhi0_${CHANS:-DIAG}${ARM_AT:+, AT: $ARM_AT})"
fi

say "=== [$TAG] wait for SBL"
st=""
for n in $(seq 1 40); do
    st=$(ee)
    case "$st" in
        *"cached_ee=SECONDARY BOOTLOADER"*) $SSH $DEV '[ -e /dev/mhi_sahara0 ]' 2>/dev/null && break ;;
    esac
    sleep 1
done
say "    $(fld "$st" cached_ee)/$(fld "$st" cached_state) after ${n}s"

say "=== [$TAG] chain"
# Keep a copy of dmesg on the rootfs for the whole round.  When the modem takes
# the host down the ring buffer goes with it and this file is the only record
# of what the host was doing at the end -- m9/m10 both rebooted 8-33 s after
# MISSION MODE and there was nothing left to look at.  Bounded so it does not
# outlive the round on a host that survives.
$SSH $DEV "nohup sh -c 'for i in \$(seq 1 200); do dmesg >/var/tmp/$TAG.dmesg; sleep 2; done' >/dev/null 2>&1 &" >/dev/null 2>&1

# The AMSS boot after a PON warm reset dies at mission+2.8 s roughly half the
# time (RFLM trap0(#0x42), PC=0xc161f690, M266).  Such a round never reaches
# memory_debug, so it carries no information -- and e21/e22 plus m284/m285/m286
# rolled snake eyes five times in a row, which is why the retry lives *inside*
# the round instead of in the hunt wrapper.  After a failed boot the modem parks
# at DISABLE/RESET, so running the chain again is exactly the next thing the
# hunt would have done anyway, minus the 6-minute round boundary.
# f3-arm.sh is parked in its own "waiting for the next mhi0_DIAG" loop and
# rejects transient nodes by itself (SETTLE=5), so it re-arms for free.
BOOT_TRIES=${BOOT_TRIES:-5}
BOOT_SETTLE=${BOOT_SETTLE:-8}
flip=""
try=1
while [ $try -le "$BOOT_TRIES" ]; do
    MISSION_RESET_CMD=0 MHI_RAW_CHANS=${CLAIM:-none} POST_SECS=8 SKIP_RESET_IF_SBL=${SKIP_RESET_IF_SBL:-1} \
        ./run_reset.sh "$TAG" >>"$OUT" 2>&1 &
    RPID=$!

    while :; do
        sleep 0.3
        st=$(ee)
        case "$st" in
            *"cached_ee=MISSION MODE"*) flip=$SECONDS; say "=== [$TAG] MISSION MODE at $(date +%H:%M:%S) (boot $try/$BOOT_TRIES)"; break ;;
        esac
        if ! kill -0 "$RPID" 2>/dev/null; then say "=== [$TAG] chain ended without MISSION MODE (boot $try)"; break; fi
        [ $SECONDS -ge 600 ] && { say "=== [$TAG] timeout"; break; }
    done
    wait "$RPID" 2>/dev/null
    [ -z "$flip" ] && break

    # A healthy boot is still in MISSION MODE BOOT_SETTLE seconds later; the
    # RFLM death lands at +2.8 s, so 8 s separates them with margin.  Do NOT
    # also require /sys/bus/mhi/devices/mhi0_DIAG to exist: e31 checked it 3 s
    # after f3-arm.sh had claimed the channel and the node was absent for a
    # moment, so boots 3 and 5 were called "early death" while the arm log
    # showed "still there after 5s" and a successful claim -- the retry then
    # PRE_RESET a perfectly good modem and threw the round away.  cached_ee
    # matched the arm log on all five boots, so it is the only signal to use.
    sleep "$BOOT_SETTLE"
    st=$(ee)
    case "$st" in
        *"cached_ee=MISSION MODE"*) break ;;
    esac
    say "=== [$TAG] early boot death: $(fld "$st" cached_ee)/$(fld "$st" cached_state) ${BOOT_SETTLE}s after mission - retry"
    flip=""
    try=$((try + 1))
    sleep 10
done
[ -z "$flip" ] && { say "=== [$TAG] final $(fld "$(ee)" cached_ee)"; exit 1; }

CAP=$((SECS + 70))

# --- claim an arbitrary channel set (CLAIM=) -----------------------------
# The insmod itself happens before the chain (see above); this only reports what
# the modem actually started, which is the interesting half of the round.
if [ -n "${CLAIM:-}" ]; then
    say "=== [$TAG] channels claimed so far"
    $SSH $DEV "lsmod | grep mhi_raw; dmesg | grep -E 'claimed chan|prepare_for_transfer failed|queueing .* RX' | tail -30" 2>&1 \
        | sed 's/^/    /' | tee -a "$OUT"
fi

# --- claim DIAG with mhi_raw --------------------------------------------
if [ "$ARM" = 1 ]; then
    say "=== [$TAG] F3 arming log"
    $SSH $DEV "cat /tmp/$TAG.arm.log 2>/dev/null" 2>&1 | sed 's/^/    /' | tee -a "$OUT"
    $SSH $DEV "dmesg > /tmp/$TAG.dmesg.pre" >/dev/null 2>&1
    say "    ee: $(fld "$(ee)" cached_ee)/$(fld "$(ee)" cached_state)"
    say "=== [$TAG] capture ${CAP}s -> $RD/$TAG.f3.raw (started by f3-arm.sh)"
else
# NOMASK=1 is the "is the mask itself the variable?" control.  Writing
# EXT_MSG_CONFIG makes the modem push ~3000 F3 messages/s over DIAG, and the
# rounds that did it died one way (ERRFATAL=1 at ~90 s of RF-on) while v11,
# which never got a mask, died another (ERRFATAL=1 at 158 s).  v21/c11 then
# drifted again into a self-reset 3 s after MISSION MODE plus a DISABLE at
# 128 s with no ERRFATAL.  So run the chain and the AT, and leave DIAG alone.
if [ "${NOMASK:-0}" = 1 ]; then
    say "=== [$TAG] NOMASK=1: leaving DIAG unclaimed, no F3 mask"
else
$SCP "$MHI" "$DEV:/root/mhi_raw.ko" >/dev/null 2>&1
say "=== [$TAG] claim DIAG with mhi_raw"
$SSH $DEV 'rmmod mhi_raw 2>/dev/null; sleep 0.5; echo mhi0_DIAG > /sys/bus/mhi/drivers/mhi_wwan_ctrl/unbind 2>/dev/null; sleep 0.5; insmod /root/mhi_raw.ko chans='"${CHANS:-DIAG}"'; sleep 2; ls /sys/kernel/debug/mhi_raw/' 2>&1 \
    | sed 's/^/    /' | tee -a "$OUT"
say "    ee: $(fld "$(ee)" cached_ee)/$(fld "$(ee)" cached_state)"

# --- F3 on --------------------------------------------------------------
say "=== [$TAG] enable F3 (EXT_MSG_CONFIG subcmd 5, mask 0x1f)"
# keep the boot-time dmesg: the F3 step clears the ring, and the interesting
# lines (net/qrtr/ns.c rejecting a remote lookup, MHI probe) happen before it
$SSH $DEV "dmesg > /tmp/$TAG.dmesg.pre" >/dev/null 2>&1
$SSH $DEV 'dmesg -C; python3 -c "
open(\"/sys/kernel/debug/mhi_raw/DIAG\",\"wb\").write(bytes.fromhex(\"7d5d0500001f0000002c307e\"))
"; sleep 1.5; dmesg | grep "RX #" | head -3' 2>&1 | sed 's/^/    /' | tee -a "$OUT"

# --- capture ------------------------------------------------------------
$SCP /home/jin/lmi/scripts/f3cap.py "$DEV:/root/f3cap.py" >/dev/null 2>&1
say "=== [$TAG] capture ${CAP}s -> $RD/$TAG.f3.raw"
$SSH $DEV "F3_IDLE=${F3_IDLE:-3.0} nohup python3 /root/f3cap.py $CAP $RD/$TAG.f3.raw >$RD/$TAG.cap.log 2>&1 &" >/dev/null 2>&1
fi
fi
# The EFS channel carries the remotefs traffic; capture it alongside when the
# caller asked mhi_raw to claim it.
#
# Only when ARM=0: with ARM=1 f3-arm.sh already reads the "$CHANS_stream" node,
# and two readers on the same debugfs stream split the bytes between them at
# random -- which is the last thing you want when the whole point is a 48-byte
# packet that shows up exactly once.
case ",${CHANS:-DIAG}," in
    *",EFS,"*) if [ "$ARM" = 1 ]; then
                   say "    (EFS is the armed channel: f3-arm.sh captures it as $TAG.f3.raw)"
               else
                   $SSH $DEV "nohup python3 /root/f3cap.py $CAP $RD/$TAG.efs.raw >$RD/$TAG.efscap.log 2>&1 &" >/dev/null 2>&1
                   say "    (also capturing EFS -> $RD/$TAG.efs.raw)"
               fi ;;
esac
sleep 2

# The modem starts its data path as soon as CFUN=1 lands (IPA, IPv6 SM, RRO).
# M200 showed `ip link set mhi_hwip0 up` is safe once the root-port AER bits are
# cleared, so HWIP=1 gives that path a live peer instead of a dead link.
if [ "${HWIP:-0}" = 1 ]; then
    say "=== [$TAG] bring mhi_hwip0 up"
    $SSH $DEV 'ip link set mhi_hwip0 up 2>&1; ip addr add 192.168.225.1/24 dev mhi_hwip0 2>/dev/null; ip -br addr show mhi_hwip0' 2>&1 \
        | sed 's/^/    /' | tee -a "$OUT"
fi

case "$TRIG" in
    one)
        if [ "$ARM" = 1 ] && [ -n "${ARM_AT:-}" ]; then
            # f3-arm.sh already queued this exact command at the EE flip, so
            # sending it again here would apply it twice.  With a bare CFUN=1
            # that was harmless and even invisible (the modem just echoes the
            # second write and answers OK again), but a WAIT:... sequence would
            # restart in the middle and every timing number would be wrong.
            say "=== [$TAG] AT already sent by f3-arm.sh: ${ARM_AT}"
            $SSH $DEV "cat /tmp/$TAG.at.log 2>/dev/null" 2>&1 | sed 's/^/    /' | tee -a "$OUT"
        else
            say "=== [$TAG] single AT command on /dev/wwan0at0"
            $SCP /home/jin/lmi/scripts/at_one.py "$DEV:/root/at_one.py" >/dev/null 2>&1
            # -u: at_one.py prints with no flush, so when the round is cut short
            # (the modem's assert takes the host down and kills this ssh) the
            # buffered replies are lost -- ud0's whole dual-SIM probe died that
            # way, the log stopped at ".. wait 25.0s" with five queries pending.
            $SSH $DEV "python3 -u /root/at_one.py /dev/wwan0at0 '${AT_CMD:-AT+CFUN=1\r}' 8" 2>&1 \
                | sed 's/^/    /' | tee -a "$OUT"
        fi
        ;;
    poll)
        # at_poll.py brings the modem online and then samples CFUN/CSQ/CREG
        # every couple of seconds, which is the only window in which the
        # registered state is visible before the AMSS drops back to SBL.
        say "=== [$TAG] AT trigger on /dev/wwan0at0 (at_poll.py)"
        $SCP /home/jin/lmi/scripts/at_poll.py "$DEV:/root/at_poll.py" >/dev/null 2>&1
        $SSH $DEV "python3 /root/at_poll.py /dev/wwan0at0 ${POLL_SECS:-60}" 2>&1 \
            | sed 's/^/    /' | tee -a "$OUT"
        ;;
    cfun|cfun1)
        # at_seq.py retries until AMSS's AT parser answers (about 30 s after the
        # EE flip) and then walks the CFUN sequence, so the F3 burst that
        # explains `phone failure` lands inside the capture window.
        say "=== [$TAG] AT trigger on /dev/wwan0at0 (at_seq.py)"
        $SCP /home/jin/lmi/scripts/at_seq.py "$DEV:/root/at_seq.py" >/dev/null 2>&1
        $SSH $DEV 'python3 /root/at_seq.py /dev/wwan0at0 2>&1' 2>&1 \
            | sed 's/^/    /' | tee -a "$OUT"
        ;;
    live)
        # at_seq_live.py never sends CFUN=0, so the F3 mask survives and the DIAG
        # stream runs unbroken into the fatal error instead of going silent 20 s
        # in. It also stays on the line until AMSS stops answering, which dates
        # the death from the modem's own side.
        say "=== [$TAG] AT trigger on /dev/wwan0at0 (at_seq_live.py)"
        $SCP /home/jin/lmi/scripts/at_seq_live.py "$DEV:/root/at_seq_live.py" >/dev/null 2>&1
        $SSH $DEV "python3 /root/at_seq_live.py /dev/wwan0at0 ${LIVE_SECS:-240} 2>&1" 2>&1 \
            | sed 's/^/    /' | tee -a "$OUT"
        ;;
esac

# AT+CFUN=0 tears the log mask down and it does not come back on CFUN=1: in m229
# the stream stopped 1.3 s after CFUN=0 and stayed silent for the remaining 88 s
# of AMSS uptime, so the whole data-path phase was lost.  Re-send the config
# here, before the long sleep, while the capture is still running.
$SSH $DEV 'python3 -c "
open(\"/sys/kernel/debug/mhi_raw/DIAG\",\"wb\").write(bytes.fromhex(\"7d5d0500001f0000002c307e\"))
"' >/dev/null 2>&1

sleep "$SECS"
# the at.log is written by the device-side at_one.py, so the full transcript
# (including the final OK) is only there after the round has played out
[ "$ARM" = 1 ] && [ -n "${ARM_AT:-}" ] && \
    $SSH $DEV "echo '--- AT transcript ---'; cat /tmp/$TAG.at.log 2>/dev/null" 2>&1 \
        | sed 's/^/    /' | tee -a "$OUT"
$SSH $DEV "cat $RD/$TAG.cap.log; ls -l $RD/$TAG.f3.raw" 2>&1 | sed 's/^/    /' | tee -a "$OUT"
# dmesg after the trigger: the QRTR control chatter caused by AT+CFUN=1 lives
# here, not in the pre-trigger dump.
$SSH $DEV "dmesg > /tmp/$TAG.dmesg.post" >/dev/null 2>&1
say "--- qrtr after trigger ---"
$SSH $DEV "dmesg | grep -E 'qrtr' | tail -60" 2>&1 | sed 's/^/    /' | tee -a "$OUT"
if [ -n "${CLAIM:-}" ]; then
    say "--- mhi_raw claims ---"
    $SSH $DEV "dmesg | grep -E 'claimed chan|prepare_for_transfer|queueing .* RX|released chan' | tail -60" 2>&1 \
        | sed 's/^/    /' | tee -a "$OUT"
fi
if [ -n "${QMI:-}" ]; then
    say "--- qmi-qmux log ---"
    $SSH $DEV "cat /var/tmp/$TAG.qmi.log 2>/dev/null" 2>&1 | sed 's/^/    /' | tee -a "$OUT"
    $SCP "$DEV:/var/tmp/$TAG.qmi.log" "$LRD/$TAG.qmi.log" >/dev/null 2>&1
fi
$SCP "$DEV:$RD/$TAG.f3.raw" "$LRD/$TAG.f3.raw" >/dev/null 2>&1
$SCP "$DEV:$RD/$TAG.f3.raw.idx" "$LRD/$TAG.f3.raw.idx" >/dev/null 2>&1
# Extra channels from a comma list: f3-arm.sh writes $TAG.f3.<CHAN>.raw for every
# channel after the first.
for f in $($SSH $DEV "ls $RD/$TAG.f3.*.raw $RD/$TAG.f3.*.raw.idx 2>/dev/null"); do
    $SCP "$DEV:$f" "$LRD/$(basename "$f")" >/dev/null 2>&1 && \
        say "    (copied $(basename "$f"))"
done
if [ -n "${CHANS:-}" ]; then
    case ",$CHANS," in
        *",EFS,"*)
            $SSH $DEV "cat $RD/$TAG.efscap.log 2>/dev/null; ls -l $RD/$TAG.efs.raw 2>/dev/null" 2>&1 \
                | sed 's/^/    EFS: /' | tee -a "$OUT"
            $SCP "$DEV:$RD/$TAG.efs.raw" "$LRD/$TAG.efs.raw" >/dev/null 2>&1
            $SCP "$DEV:$RD/$TAG.efs.raw.idx" "$LRD/$TAG.efs.raw.idx" >/dev/null 2>&1
            ;;
    esac
fi
# The EFS responder both reads and writes, so its log is the only record of
# what the modem's Sahara handshake actually did (M272).
case ",${CHANS:-DIAG}," in
    *",EFS,"*)
        # The responder now runs with --secs 0, so it is still alive here:
        # stop it first, otherwise the log we are about to read keeps growing
        # and the process holds the stream into the next round.
        $SSH $DEV "pkill -f 'efs-respond[.]py' 2>/dev/null; sleep 0.5; pgrep -af 'efs-respond[.]py'" 2>&1 \
            | sed 's/^/    still running: /' | tee -a "$OUT"
        say "--- EFS responder ---"
        $SSH $DEV "cat /tmp/$TAG.EFS.cap.log 2>/dev/null" 2>&1 | sed 's/^/    /' | tee -a "$OUT"
        $SSH $DEV "dmesg | grep -E 'mhi0_EFS: RX|mhi0_EFS: TX' | tail -20" 2>&1 \
            | sed 's/^/    /' | tee -a "$OUT"
        ;;
esac
say "=== [$TAG] final $(fld "$(ee)" cached_ee)/$(fld "$(ee)" cached_state)"
say "=== [$TAG] done $(date +%H:%M:%S) -> $RD/$TAG.f3.raw"
