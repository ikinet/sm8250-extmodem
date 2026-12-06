#!/usr/bin/env python3
"""Read a position out of geoclue, the way a desktop application does.

This is the end-to-end check for the userspace path: lmi-gnss publishes NMEA on
/run/lmi-gnss/nmea.sock, geoclue's GClueNMEASource connects to it, and this
script asks geoclue for a location.

Must run as the desktop user, not root: geoclue only hands out a location after
an agent for the requesting uid has approved the client, and the only agent on
this image is the per-user demo agent for uid 1000.

    su - armada -c 'DBUS_SESSION_BUS_ADDRESS=unix:path=/run/user/1000/bus \
        python3 gnss-geoclue.py'

Two things that are easy to get wrong and both look like "geoclue is broken":

* RequestedAccuracyLevel defaults to 4 (IP level).  GClueNMEASource has level
  8, and geoclue does not start a source whose level is *higher* than the
  request -- it logs "Not starting GClueNMEASource" and answers with a GeoIP
  position tens of kilometres off.  Level 8 must be requested explicitly.
* SetDesktopId is not a method on this build; DesktopId is a D-Bus property.
"""

import sys
import time

import dbus

GEOCUE_NAME = "org.freedesktop.GeoClue2"
CLIENT_IFACE = "org.freedesktop.GeoClue2.Client"
LOCATION_IFACE = "org.freedesktop.GeoClue2.Location"
MANAGER_PATH = "/org/freedesktop/GeoClue2/Manager"


def main():
    deadline = float(sys.argv[1]) if len(sys.argv) > 1 else 60.0
    desktop = (sys.argv[2] if len(sys.argv) > 2 else "lipstick")

    bus = dbus.SystemBus()
    mgr = dbus.Interface(bus.get_object(GEOCUE_NAME, MANAGER_PATH),
                         GEOCUE_NAME + ".Manager")
    path = mgr.GetClient()
    obj = bus.get_object(GEOCUE_NAME, path)
    client = dbus.Interface(obj, CLIENT_IFACE)
    props = dbus.Interface(obj, "org.freedesktop.DBus.Properties")

    props.Set(CLIENT_IFACE, "DesktopId", desktop)
    props.Set(CLIENT_IFACE, "RequestedAccuracyLevel", dbus.UInt32(8))
    client.Start()
    print("client %s (%s, accuracy 8)" % (path, desktop), flush=True)

    end = time.time() + deadline
    try:
        while time.time() < end:
            time.sleep(2.0)
            # The "no location yet" value is the string "/" — a bare slash is
            # not a usable object path, and startswith("/") alone would accept
            # it and then fail with "Object does not exist at path /".
            loc = str(props.Get(CLIENT_IFACE, "Location"))
            if len(loc) < 2 or not loc.startswith("/"):
                continue
            lp = dbus.Interface(bus.get_object(GEOCUE_NAME, loc),
                                "org.freedesktop.DBus.Properties")
            lat = lp.Get(LOCATION_IFACE, "Latitude")
            lon = lp.Get(LOCATION_IFACE, "Longitude")
            acc = lp.Get(LOCATION_IFACE, "Accuracy")
            print("lat=%.7f lon=%.7f acc=%.0fm" % (lat, lon, acc), flush=True)
            return 0
        print("no location within %.0fs" % deadline, file=sys.stderr)
        return 1
    finally:
        client.Stop()


if __name__ == "__main__":
    sys.exit(main())