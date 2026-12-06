#!/usr/bin/env python3
"""Turn off the root port's PCIe error reporting for the modem's link.

The modem writes to 0x64100000 (this bus's ECAM window) during the Sahara push.
The SMMU has no mapping for it, so the write never completes, and the root port
raises a Completion Timeout. The AER driver then runs its recovery path - slot
reset, re-probe, endpoint unreachable - and that loop is what takes the host
down (M198: every round ended in "D3cold to D0 device inaccessible" followed by
a host reboot).

`mhi_pci_aer_off` in pci_generic.c clears CERE/NFERE/FERE/URRE in the
*endpoint's* Device Control, which does not help: the CmpltTO is reported by the
root port (0002:00:00.0), so its reporting stays on and the recovery still runs.

Clearing the same four bits on the root port fixed it: r14131 pushed the full
12-image chain (94.2 MB) and the host stayed up, which no round had managed
before.

The root port keeps its config space across the modem's remove/rescan, but a
host reboot restores the bits, so this has to run once per boot - run_reset.sh
calls it before every push.

Usage: rp-aer-off.py [bdf]        (default 0002:00:00.0)
"""
import sys

DEFAULT_BDF = "0002:00:00.0"
# PCIe capability is at 0x70 on this root port (0x40 is the PM capability), so
# Device Control - the capability's offset 0x08 - sits at 0x78. Verified by
# reading the capability ID (0x10) at 0x70 before writing.
DEVCTL_OFF = 0x78
REPORTING_BITS = 0x000F  # CERE | NFERE | FERE | URRE


def main():
    bdf = sys.argv[1] if len(sys.argv) > 1 else DEFAULT_BDF
    path = f"/sys/bus/pci/devices/{bdf}/config"
    try:
        f = open(path, "r+b", 0)
    except OSError as exc:
        print(f"{bdf}: cannot open config space: {exc}")
        return 1

    f.seek(0x70)
    cap = f.read(2)
    if len(cap) < 2 or cap[0] != 0x10:
        print(f"{bdf}: no PCIe capability at 0x70 (id=0x{cap[0]:02x}), refusing to write")
        return 1

    f.seek(DEVCTL_OFF)
    old = int.from_bytes(f.read(2), "little")
    new = old & ~REPORTING_BITS
    if new == old:
        print(f"{bdf}: error reporting already off (devctl 0x{old:04x})")
        return 0
    f.seek(DEVCTL_OFF)
    f.write(new.to_bytes(2, "little"))
    f.flush()

    f.seek(DEVCTL_OFF)
    back = int.from_bytes(f.read(2), "little")
    print(f"{bdf}: devctl 0x{old:04x} -> 0x{back:04x} (error reporting off)")
    return 0 if back == new else 1


if __name__ == "__main__":
    raise SystemExit(main())
