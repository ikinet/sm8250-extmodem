#!/usr/bin/env python3
"""Print NMEA sentences straight off the LOC channel.

Two modes:

    gnss-nmea.py                 # full setup, then print every sentence
    gnss-nmea.py --attach        # do not touch the engine, just listen
                                 # (only useful right after another client
                                 #  started a session; LOC sessions survive
                                 #  the client, indications do not)

    gnss-nmea.py --summary       # instead of the raw stream, print how many
                                 # satellites each constellation reports and
                                 # the newest GGA, once every 15 s

--attach is the safe way to look while lmi-gnss is running *if* the channel
allows a second reader; in practice it does not — the debugfs stream has one
reader and the service will eat the frames — so stop the service first.
"""

import argparse
import collections
import sys
import time

import gnsslib


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--seconds", type=int, default=0, help="0 = forever")
    ap.add_argument("--attach", action="store_true", help="do not run setup")
    ap.add_argument("--summary", action="store_true")
    args = ap.parse_args()

    g = gnsslib.load()
    ch, sess = gnsslib.session(g, log=lambda line: print(line, flush=True),
                               setup=not args.attach)
    if args.attach:
        # The engine only sends indications to a client that registered, and
        # registration is per-client, so re-register even when we did not start
        # the session ourselves.
        sess.req("register events", g.LOC, g.LOC_REGISTER_EVENTS,
                 g.tlv(0x01, b"\xff" * 8))

    talkers = collections.Counter()
    sats = {}
    last = 0.0
    end = time.time() + args.seconds if args.seconds else None

    while end is None or time.time() < end:
        frame = ch.recv(1.0)
        if not frame:
            continue
        msg = g.parse(frame)
        if not msg or msg["msg"] != g.IND_NMEA:
            continue
        v = msg["tlvs"].get(0x01, b"")
        line = v[1:1 + v[0]].decode("ascii", "replace").strip() if v else ""
        if not line:
            continue
        if not args.summary:
            print(line, flush=True)
            continue
        body = line.lstrip("$")
        talker = body[:2]
        kind = body[2:5]
        if kind == "GSV":
            fields = body.split(",")
            talkers[talker] += 1
            try:
                sats[talker] = max(sats.get(talker, 0), int(fields[3]))
            except (IndexError, ValueError):
                pass
        if time.time() - last >= 15.0:
            last = time.time()
            print("%s  sats=%s  talkers=%s"
                  % (line if kind in ("GGA", "RMC") else "-",
                     dict(sats), dict(talkers)), flush=True)


if __name__ == "__main__":
    sys.exit(main())
