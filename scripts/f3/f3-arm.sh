#!/bin/sh
# Turn on F3 the instant the modem enters mission mode, before anything else.
#
# Why this exists (M242): f3-run.sh used to claim DIAG and write the mask only
# after run_reset.sh had finished its post-processing -- POST_SECS, the bar0 log
# dump, the QRTR probe.  That took ~60 s, and the modem only lives ~100 s after
# MISSION MODE, so the first 60 s of AMSS runtime -- including the entire RF
# bring-up, which is the part that matters -- was never captured.  The F3 stream
# we had only ever covered the last 39 % of the modem's life.
#
# This script is started *before* the chain and polls for mhi0_DIAG, which the
# MHI bus only creates once AMSS is running.  The moment it appears:
#   1. unbind it from mhi_wwan_ctrl (opening /dev/wwan0qcdm0 resets the modem, M215)
#   2. insmod mhi_raw chans=DIAG
#   3. write EXT_MSG_CONFIG (subcmd 5, mask 0x1f) and wait for the 12-byte ack
#   4. start f3cap.py
# That lands within ~1 s of the EE flip.
#
# usage: f3-arm.sh <tag> <capture_secs> [chans]
set -u
TAG=${1:-arm}
SECS=${2:-200}
CHANS=${3:-DIAG}
# CHANS may be a comma list ("DIAG,EFS"); the MHI device node is per channel, so
# everything that talks about "the" channel has to watch the *first* one.  Using
# $CHANS verbatim makes it wait for a node literally called "mhi0_DIAG,EFS",
# which never exists: m282 armed with the comma list and then sat in the
# transient-boot loop for 180 s, losing the whole round.
#
# This has to be defined before the first say() below: with `set -u` a reference
# to an unset $PRIMARY kills the script on line 1 of the log, which is exactly
# how m284 lost its round (0-byte arm log, no capture at all).
PRIMARY=${CHANS%%,*}
KO=/root/mhi_raw.ko
# Default stays /tmp (tmpfs, fast), but the capture must survive the host going
# down: when the modem asserts it can drop the PCIe link and take the host with
# it, which is exactly the moment the capture is worth having.  s61 rebooted at
# the assert and lost 50 MB of F3 because it was in tmpfs.  f3-run.sh passes
# F3_OUTDIR=$RD so the batch can point this at the rootfs.
OUT=${F3_OUTDIR:-/tmp}/$TAG.f3.raw
LOG=/tmp/$TAG.arm.log
MASK=7d5d0500001f0000002c307e
: >"$LOG"

say() { echo "$(date +%H:%M:%S) $*" >>"$LOG"; }

# The mask always goes to the DIAG node, whatever CHANS says: with a comma list
# ("DIAG,EFS") the path below became /sys/kernel/debug/mhi_raw/DIAG,EFS, the open
# failed, and the round captured a silent DIAG stream with no F3 in it.
MASKCHAN=DIAG
mask() {
    # timeout: a poisoned debugfs file blocks inside open(), and without this the
    # retry loop below would hang the whole arming script (s41).
    timeout 2 python3 -c "open('/sys/kernel/debug/mhi_raw/$MASKCHAN','wb').write(bytes.fromhex('$MASK'))" 2>/dev/null
}

say "armed, waiting for mhi0_$PRIMARY (chans=$CHANS)"

# A round can produce a *transient* mhi0_DIAG: the first AMSS instance comes up,
# the modem resets itself ~3 s later, and the real boot creates a second one.
# v21 and c11 both did exactly that -- the sampler logged MISSION MODE, then
# SECONDARY BOOTLOADER, then MISSION MODE again 4 s later -- and both lost their
# whole capture, because f3cap's channel is torn down by the reset and its
# reader exits.  Firing on the first node also makes at_one race the reset,
# which is why its "AT ready" jumped from 1 s to 9 s.  So require the node to
# survive SETTLE seconds before claiming it; a healthy boot just pays the wait.
SETTLE=${F3_SETTLE:-5}
while :; do
    i=0
    while [ $i -lt 1800 ]; do
        [ -e /sys/bus/mhi/devices/mhi0_$PRIMARY ] && break
        i=$((i + 1))
        sleep 0.1
    done
    if [ ! -e /sys/bus/mhi/devices/mhi0_$PRIMARY ]; then
        say "gave up after $((i / 10))s"
        exit 1
    fi
    say "mhi0_$PRIMARY appeared, settling ${SETTLE}s"
    sleep "$SETTLE"
    if [ -e /sys/bus/mhi/devices/mhi0_$PRIMARY ]; then
        say "still there after ${SETTLE}s"
        break
    fi
    say "went away again (transient boot) - waiting for the next one"
done

# One unbind per channel: writing "mhi0_DIAG,EFS" to unbind matches nothing, so
# with a comma list DIAG stayed bound to mhi_wwan_ctrl and mhi_raw never claimed
# it (m283: only EFS appeared under debugfs, and the round lost its F3 half).
OLDIFS=$IFS; IFS=,
for ch in $CHANS; do
    echo "mhi0_$ch" > /sys/bus/mhi/drivers/mhi_wwan_ctrl/unbind 2>/dev/null
done
IFS=$OLDIFS
rmmod mhi_raw 2>/dev/null
CAP=1
if ! insmod "$KO" chans="$CHANS" 2>>"$LOG"; then
    # "Device or resource busy" means the module from an earlier round is still
    # loaded and its rmmod is parked in remove_one (M219).  The old debugfs node
    # is then *poisonous*: s41 trusted it, and the very first lookup inside
    # /sys/kernel/debug/mhi_raw/ blocked forever, so the mask was never written
    # and f3cap was never started -- while the round still looked like a masked
    # one in every log.  It was in fact a NOMASK round.  So do not fall back to
    # the stale node: give up on F3 loudly and let the round run without it.
    say "insmod failed (module busy from an earlier round) - NO F3 this round"
    say "  to capture again, reboot the device before the round"
    CAP=0
fi

# The debugfs node shows up from probe().  Every access under
# /sys/kernel/debug/mhi_raw/ goes through the module, so a stale one can block
# inside lookup -- hence the timeout on the probe as well.
if [ "$CAP" = 1 ]; then
    # Any claimed channel is enough to capture; a channel whose node is missing
    # (e.g. still bound to mhi_wwan_ctrl, so mhi_raw never probed it) simply gets
    # no reader.  m283 lost a whole round to checking only the first channel:
    # DIAG was not claimed, so the round reported "no usable debugfs node" and
    # threw away a perfectly good EFS stream that had already been claimed.
    have=""
    OLDIFS=$IFS; IFS=,
    for ch in $CHANS; do
        i=0
        while [ $i -lt 100 ]; do
            timeout 1 test -e /sys/kernel/debug/mhi_raw/$ch && break
            i=$((i + 1))
            sleep 0.05
        done
        if timeout 1 test -e /sys/kernel/debug/mhi_raw/$ch; then
            have="$have $ch"
        else
            say "no debugfs node for $ch (not claimed?)"
        fi
    done
    IFS=$OLDIFS
    if [ -z "$have" ]; then
        # Keep going without F3 rather than without the AT -- the death timing is
        # the measurement, the capture is the explanation.
        say "no usable debugfs node - continuing without F3"
        CAP=0
    else
        say "debugfs nodes:$have"
    fi
fi

if [ "$CAP" = 1 ]; then
# The F3 mask is a DIAG command (EXT_MSG_CONFIG).  Writing it to any other
# channel injects a bogus HDLC frame into that channel's protocol stream, which
# is exactly the traffic we are trying to observe -- so only do it when DIAG is
# in the claimed set.
case ",$CHANS," in *",DIAG,"*)
# The ack is 12 bytes (RX #1) and only proves the mask landed; retry a few times
# because the first write can race with the channel's own setup.
n=0
while [ $n -lt 20 ]; do
    mask
    n=$((n + 1))
    sleep 0.25
    [ "$(dmesg | grep -c "mhi_raw_probe mhi0_DIAG: RX #1 ")" != "0" ] && break
done
say "mask written after $n tries"
;; *)
say "channels $CHANS: no F3 mask (EXT_MSG_CONFIG is DIAG-only)"
;; esac

# F3 is quiet until CFUN=1 lands (M219: 140 s of nothing but 5 frames when no AT
# is sent), so the reader has to survive that gap.  In s1 the mask landed at the
# EE flip but the AT only came ~40 s later, and f3cap's default IDLE=3 gave up
# after 2.4 s of 606-byte trickle -- while the modem went on to send 2101
# packets.  Bridge the gap instead of quitting.
#
# One reader per channel.  A comma list is what makes a round answer "which
# channel carried that packet" in a single run, with one clock for both sides:
# the first channel keeps $OUT ($TAG.f3.raw, the one f3-run.sh always copies),
# the rest go to $TAG.f3.<CHAN>.raw.
#
# EFS is special: the modem's remotefs_sahara sends a 48-byte Sahara HELLO
# there and asserts 10 s later if nobody answers (M272).  efs-respond.py has to
# be the only reader on that stream -- two readers would split the bytes, and
# the hello shows up exactly once -- so it replaces f3cap for that channel and
# dumps the same raw bytes to the same path.
IDLE=${F3_IDLE:-90}
first=1
OLDIFS=$IFS; IFS=,
for ch in $CHANS; do
    case " $have " in *" $ch "*) ;; *) continue ;; esac
    if [ $first = 1 ]; then o=$OUT; first=0; else o="${OUT%.raw}.$ch.raw"; fi
    if [ "$ch" = EFS ] && [ -f /root/efs-respond.py ]; then
        # --secs 0: memory_debug is periodic (mission+90, +180, +270, ...), so
        # the responder has to outlive the capture window.  e11 was killed by
        # its own --secs 140 and the third hello went unanswered (M273).
        nohup python3 /root/efs-respond.py --node EFS --secs 0 \
            --mode "${EFS_MODE:-escape}" --raw "$o" --log "/tmp/$TAG.EFS.cap.log" \
            >/dev/null 2>&1 &
        say "answering Sahara hello on EFS (mode ${EFS_MODE:-escape}, no deadline), raw -> $o"
        continue
    fi
    nohup env F3_IDLE="$IDLE" python3 /root/f3cap.py "$SECS" "$o" "$ch" \
        >"/tmp/$TAG.$ch.cap.log" 2>&1 &
    say "capturing $SECS s (idle $IDLE s) on $ch -> $o"
done
IFS=$OLDIFS
fi

# Optional: fire the AT trigger here instead of waiting for the chain to finish.
# The useful part of the log starts at CFUN=1, so sending it 60 s earlier buys
# 60 s of RF bring-up inside the capture window.
if [ -n "${ARM_AT:-}" ]; then
    nohup python3 /root/at_one.py /dev/wwan0at0 "$ARM_AT" 8 >"/tmp/$TAG.at.log" 2>&1 &
    say "AT trigger queued: $ARM_AT"
fi
