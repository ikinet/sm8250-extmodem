#!/bin/bash
# Keep the MHI mission-mode deadline above the time the modem really needs.
#
# Two separate waits use this value (mhi_sync_power_up and mhi_rddm_prepare in
# pm.c): both block until the EE becomes MISSION MODE and, on timeout, power the
# controller down. This modem is served its images by the host over Sahara and
# only leaves SECONDARY BOOTLOADER for AMSS after the whole ~94 MB chain has gone
# up, which takes ~90 s. So a 8 s or 20 s deadline always expires mid-push and
# the teardown is what kills the round (r13001: SBL transition at 117.7 s,
# "failed to power up MHI controller" at 138.2 s, exactly timeout_ms later).
#
# modem_qcom_sdx55_config sets only timeout_ms = 8000 and no ready_timeout_ms;
# mhi is built in, so the debugfs copy is the only writable one at runtime and it
# is recreated with the default on every probe. Hence the pin.
#
# Do not push this to 240 s as a workaround: every probe that does not reach
# MISSION MODE then blocks for the full deadline, so one reset took 260 s
# (r13104) and the loader got ENODEV as soon as it opened the node. The real fix
# is the fbc_download check in mhi_pci_reset_done()/mhi_pci_recovery_work(),
# which queues the power up instead of waiting for MISSION MODE at all.

TARGET=${TARGET:-20000}
F=/sys/kernel/debug/mhi/mhi0/timeout_ms

while :; do
    if [ -r "$F" ]; then
        v=$(tr -dc '0-9' <"$F" 2>/dev/null)
        if [ -n "$v" ] && [ "$v" != "$TARGET" ]; then
            if printf '%s\n' "$TARGET" >"$F" 2>/dev/null; then
                printf '%s pin timeout_ms %s -> %s\n' \
                    "$(date +%H:%M:%S.%3N)" "$v" "$TARGET" >>/var/tmp/mhi-timeout.log
            fi
        fi
    fi
    sleep 0.02
done
