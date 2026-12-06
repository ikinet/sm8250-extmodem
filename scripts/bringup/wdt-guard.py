#!/usr/bin/env python3
"""Arm the APSS hardware watchdog as a crash guard.

The daemon pets /dev/watchdog once a second *only while* the control file
exists.  If the kernel wedges (e.g. a stalled AXI access during the IPA
bring-up), petting stops and the APSS watchdog resets the SoC by itself.

Deliberate design choice: any unexpected exit (SIGTERM, SIGINT, crash) leaves
the watchdog ARMED, so the box still reboots instead of sitting there wedged.
Use --disarm for an intentional stop.

Usage:
    wdt-guard.py                 # run (pets while /tmp/wdt-alive exists)
    wdt-guard.py --disarm        # stop the timer (magic close), then exit
    touch /tmp/wdt-alive         # allow petting
    rm /tmp/wdt-alive            # stop petting -> reset after timeout
"""

import argparse
import os
import signal
import sys
import time

WD = "/dev/watchdog"


def disarm():
    try:
        fd = os.open(WD, os.O_WRONLY)
    except OSError as e:
        print("open %s failed: %s" % (WD, e))
        return 1
    try:
        os.write(fd, b"V")          # magic close: stop the timer
    finally:
        os.close(fd)
    print("watchdog disarmed")
    return 0


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--ctl", default="/tmp/wdt-alive")
    ap.add_argument("--timeout", type=int, default=0,
                    help="watchdog timeout in seconds (0 = driver default)")
    ap.add_argument("--ping", type=float, default=1.0)
    ap.add_argument("--disarm", action="store_true",
                    help="disable the watchdog and exit")
    args = ap.parse_args()

    if args.disarm:
        return disarm()

    fd = os.open(WD, os.O_WRONLY)
    if args.timeout:
        import fcntl
        import struct
        WDIOC_SETTIMEOUT = 0xC0045706
        fcntl.ioctl(fd, WDIOC_SETTIMEOUT, struct.pack("i", args.timeout))

    # Do NOT install handlers that disarm: if we are killed we want the
    # watchdog to stay armed and reset the box.
    signal.signal(signal.SIGTERM, signal.SIG_DFL)
    signal.signal(signal.SIGINT, signal.SIG_DFL)

    print("watchdog armed, ctl=%s" % args.ctl, flush=True)
    while True:
        if os.path.exists(args.ctl):
            try:
                os.write(fd, b"\0")
            except OSError as e:
                print("ping failed: %s" % e, flush=True)
                # Leave the timer armed; the box will reset.
                os._exit(1)
        time.sleep(args.ping)


if __name__ == "__main__":
    sys.exit(main())
