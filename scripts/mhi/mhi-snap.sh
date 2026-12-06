#!/system/bin/sh
# mhi-snap.sh -- one MHI-side snapshot. Deliberately plain POSIX sh with no
# external tools beyond cat/ls/find, so the *same* file runs on ArmadaOS
# (/bin/sh) and on crDroid (/system/bin/sh via su). That is the whole point:
# M258 compared card/registration/data, never the MHI layer itself, so the two
# sides have to be sampled by identical code or the diff is meaningless.
#
# usage: mhi-snap.sh <label>
#   env: REG=1   also dump regdump (32 lines, cheap, but noisy for diffing)

L="${1:-snap}"

echo "=== SNAP $L"
echo "--- uptime"
cat /proc/uptime 2>/dev/null
echo "--- uname"
uname -a 2>/dev/null

echo "--- mhi-devices"
for d in /sys/bus/mhi/devices/*; do
    [ -d "$d" ] || continue
    echo "$d"
    # `driver` is a symlink; it is the only way to tell a bound channel from an
    # unbound one on Android, where CONFIG_DEBUG_FS is off and the mhi debugfs
    # channels file does not exist at all.
    [ -L "$d/driver" ] && echo "    driver=$(basename "$(readlink "$d/driver")")"
    for f in "$d"/*; do
        [ -f "$f" ] || continue
        case "$f" in
            # Constant per device and 200 chars wide -- they only make the
            # diff unreadable. soc_reset/trigger_edl are write-only anyway.
            */uevent|*/modalias|*/subsystem|*/power/*) continue ;;
            */oem_pk_hash|*/serial_number|*/soc_reset|*/trigger_edl) continue ;;
            */oempkhash_info|*/serial_info|*/esoc_link_info) continue ;;
        esac
        v=$(cat "$f" 2>/dev/null | head -c 200 | tr '\n' ' ')
        echo "    $(basename "$f")=$v"
    done
done

echo "--- esoc"
for d in /sys/bus/esoc/devices/*; do
    [ -d "$d" ] || continue
    echo "$d"
    for f in "$d"/*; do
        [ -f "$f" ] || continue
        case "$f" in */uevent|*/modalias|*/subsystem|*/power/*|*/esoc_link_info|*/esoc-dev) continue ;; esac
        echo "    $(basename "$f")=$(cat "$f" 2>/dev/null | head -c 200 | tr '\n' ' ')"
    done
done

for m in mhi0 mhi1; do
    for f in states channels events; do
        p="/sys/kernel/debug/mhi/$m/$f"
        [ -r "$p" ] || continue
        echo "--- $m-$f"
        cat "$p" 2>/dev/null
    done
    for f in timeout_ms device_wake; do
        p="/sys/kernel/debug/mhi/$m/$f"
        [ -r "$p" ] && echo "--- $m-$f=$(cat "$p" 2>/dev/null)"
    done
    if [ "${REG:-0}" = "1" ] && [ -r "/sys/kernel/debug/mhi/$m/regdump" ]; then
        echo "--- $m-regdump"
        cat "/sys/kernel/debug/mhi/$m/regdump" 2>/dev/null
    fi
done

# Which channels mhi_raw still owns.  A channel disappearing here while the
# modem is still in mission mode is the interesting case.
if [ -d /sys/kernel/debug/mhi_raw ]; then
    echo "--- mhi_raw"
    ls /sys/kernel/debug/mhi_raw 2>/dev/null | tr '\n' ' '
    echo
fi

echo "--- interrupts"
grep -iE 'msi|mhi' /proc/interrupts 2>/dev/null

echo "--- pci"
for p in /sys/bus/pci/devices/0002:01:00.0 /sys/bus/pci/devices/*17cb*; do
    [ -d "$p" ] || continue
    echo "$p"
    for f in vendor device power_state current_link_speed current_link_width \
             enable d3cold_allowed msi_bus; do
        [ -r "$p/$f" ] && echo "    $f=$(cat "$p/$f" 2>/dev/null)"
    done
done

echo "--- end $L"
