#!/usr/bin/env python3
"""Sample the SDX55M MHI BAR0 registers from userspace.

Why this exists: at 23:45:51 the modem raised MDM2AP_ERRFATAL, and three
seconds later it dropped to MHI SYS ERROR and the PCIe link went away.  Every
post-mortem read we did (M220, M226) sampled *after* that, when the modem was
already back in SBL, so BHI_ERRCODE read 0 and the "no assert" conclusion in
M225 was wrong.  The fatal error code is only visible inside that 3 s window,
so sample it while it is still there.

resource0 is mmap-only: read() returns EIO on a MEM BAR, so this maps it.

Registers (offsets from drivers/bus/mhi/common.h):
    MHIVER      regs+0x08      MHICFG   regs+0x10
    BHIOFF      regs+0x28      MHICTRL  regs+0x38
    MHISTATUS   regs+0x48
    BHI block at regs+BHIOFF:
      BHI_INTVEC  +0x20  BHI_EXECENV +0x28  BHI_STATUS +0x2c
      BHI_ERRCODE +0x30  BHI_ERRDBG1 +0x34  BHI_ERRDBG2 +0x38  BHI_ERRDBG3 +0x3c

usage: bar0-poll.py <seconds> <outfile> [hz]

One invocation is short-lived by design.  The device gets removed and rescanned
at the start of every run, which invalidates the mapping and delivers SIGBUS to
the next access - Python cannot resume from that, so the caller is expected to
restart this in a loop (m228.sh does).  Hence: absolute timestamps, append mode.
"""
import ctypes
import os
import signal
import sys
import time

PCI = "/sys/bus/pci/devices/0002:01:00.0/resource0"

EE_NAMES = {0: "PBL", 1: "SBL", 2: "AMSS", 3: "RDDM", 4: "WFW", 5: "PTHRU", 6: "EDL"}
STATE_NAMES = {0: "RESET", 1: "M0", 2: "M1", 3: "M2", 4: "M3", 5: "SYSERR",
               6: "SOT", 7: "PBL"}

PROT_READ, MAP_SHARED = 1, 1
libc = ctypes.CDLL("libc.so.6", use_errno=True)
libc.mmap.restype = ctypes.c_void_p
libc.mmap.argtypes = [ctypes.c_void_p, ctypes.c_size_t, ctypes.c_int,
                      ctypes.c_int, ctypes.c_int, ctypes.c_long]


def bar_size():
    """BAR0 length from sysfs `resource` (line 0: start end flags).

    pci_mmap_fits() with PCI_MMAP_SYSFS rejects any mapping shorter than the
    whole resource, so the length has to be exact, not "big enough".
    """
    with open(PCI.rsplit("/", 1)[0] + "/resource") as f:
        start, end, _ = f.readline().split()
    return int(end, 16) - int(start, 16) + 1


def map_bar(fd, length=None):
    """mmap a sysfs resource file.

    mmap.mmap() refuses: sysfs reports st_size 0 for resource0, so its length
    check ("mmap length is greater than file size") rejects every mapping.  The
    kernel side is fine, so call libc directly.
    """
    if length is None:
        length = bar_size()
    addr = libc.mmap(None, length, PROT_READ, MAP_SHARED, fd, 0)
    if addr in (None, ctypes.c_void_p(-1).value):
        raise OSError(ctypes.get_errno(), "mmap failed (len 0x%x)" % length)
    return addr


def u32(base, off):
    return ctypes.c_uint32.from_address(base + off).value


def main():
    secs = float(sys.argv[1]) if len(sys.argv) > 1 else 200
    out = sys.argv[2] if len(sys.argv) > 2 else "/var/tmp/bar0.log"
    hz = float(sys.argv[3]) if len(sys.argv) > 3 else 20.0

    # Open the output before touching the BAR.  When the modem resets, mmap()
    # fails (or the next access SIGBUSes) and the loop restarts the process; if
    # the file were opened after map_bar() a failed map would leave no trace at
    # all and the log would just silently stop, which is what m230 did.
    fh = open(out, "a")

    def flush(*_):
        fh.flush()
        os._exit(0)

    for sig in (signal.SIGTERM, signal.SIGINT):
        signal.signal(sig, flush)

    try:
        fd = os.open(PCI, os.O_RDWR | os.O_SYNC)
        mm = map_bar(fd)
    except OSError as exc:
        fh.write("# %s map failed: %s\n" % (time.strftime("%H:%M:%S"), exc))
        fh.flush()
        sys.exit(1)

    bhioff = u32(mm, 0x28)
    fh.write("# ---- sample start %s MHIVER=0x%08x MHICFG=0x%08x BHIOFF=0x%x\n"
             % (time.strftime("%H:%M:%S"), u32(mm, 0x08), u32(mm, 0x10), bhioff))
    fh.write("# %-14s %-6s %-7s %10s %10s %10s %10s %10s %10s\n"
             % ("epoch", "EE", "STATE", "EXECENV", "BHISTAT", "ERRCODE",
                "ERRDBG1", "ERRDBG2", "ERRDBG3"))
    fh.flush()

    t0 = time.time()
    n = 0
    while time.time() - t0 < secs:
        st = u32(mm, 0x48) & 0xFF
        ee = u32(mm, bhioff + 0x28)
        bstat = u32(mm, bhioff + 0x2c)
        err = u32(mm, bhioff + 0x30)
        d1 = u32(mm, bhioff + 0x34)
        d2 = u32(mm, bhioff + 0x38)
        d3 = u32(mm, bhioff + 0x3c)
        if ee == 0xFFFFFFFF:
            fh.write("%.3f LINK-DOWN\n" % time.time())
            fh.flush()
            break
        fh.write("%.3f %-6s %-7s 0x%08x 0x%08x 0x%08x 0x%08x 0x%08x 0x%08x\n" % (
            time.time(), EE_NAMES.get(ee, str(ee)), STATE_NAMES.get(st, str(st)),
            ee, bstat, err, d1, d2, d3))
        n += 1
        if n % 20 == 0:
            fh.flush()
        time.sleep(1.0 / hz)

    fh.flush()


main()
