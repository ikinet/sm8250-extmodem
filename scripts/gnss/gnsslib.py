#!/usr/bin/env python3
"""Locate and load the GNSS service module (lmi-gnss.py) as a library.

Every tool under scripts/gnss needs the QMUX codec and a live LOC session, and
duplicating that is how the two copies drift apart.  This module imports the
installed service (which is also the file in userspace/gnss) and hands back the
module plus a ready session.

Search order for lmi-gnss.py:

    $GNSS_LIB
    /usr/local/lib/lmi-modem/lmi-gnss.py        (installed on the device)
    <repo>/userspace/gnss/lmi-gnss.py           (checked out next to the tools)

Usage:

    import gnsslib
    g = gnsslib.load()
    ch, sess = gnsslib.session(g, log=print)
"""

import os
import struct
import sys
import time
from importlib import util

HERE = os.path.dirname(os.path.abspath(__file__))
CANDIDATES = [
    os.environ.get("GNSS_LIB"),
    "/usr/local/lib/lmi-modem/lmi-gnss.py",
    os.path.join(HERE, "..", "..", "userspace", "gnss", "lmi-gnss.py"),
    os.path.join(HERE, "lmi-gnss.py"),
]


def load(quiet=True):
    """Import lmi-gnss.py and return the module."""
    for path in CANDIDATES:
        if path and os.path.exists(path):
            spec = util.spec_from_file_location("lmi_gnss", path)
            mod = util.module_from_spec(spec)
            spec.loader.exec_module(mod)
            return mod
    sys.exit("lmi-gnss.py not found; set GNSS_LIB to its path")


def session(g, log=None, setup=True, lock=None):
    """Open QMI1 and (optionally) run the full startup sequence.

    Returns (channel, session).  With setup=False only a client id is
    allocated, which is what the probe tools want: they drive the engine
    themselves and a full setup would open a session they cannot close.
    """
    ch = g.Chan(os.environ.get("GNSS_CHAN", "QMI1"))
    sess = g.Session(ch, log or (lambda line: None))
    if not setup:
        sess.req("ctl sync", g.CTL, g.MSG_SYNC)
        txn = sess.txn
        sess.txn += 1
        ch.send(g.qmux(g.CTL, 0, txn, g.MSG_ALLOC_CID, g.tlv(0x01, bytes([g.LOC]))))
        alloc = (ch.wait(txn) or {}).get("tlvs", {}).get(0x01, b"")
        sess.cid = alloc[1] if len(alloc) >= 2 else 1
        if lock is not None:
            sess.req("engine lock %d" % lock, g.LOC, g.LOC_SET_ENGINE_LOCK,
                     g.tlv(0x01, struct.pack("<I", lock)))
        return ch, sess
    if not sess.setup():
        sys.exit("setup failed")
    return ch, sess


def result(msg):
    """(ok, error_code) from a QMI response frame."""
    v = (msg or {}).get("tlvs", {}).get(0x02, b"")
    if len(v) >= 4:
        r, e = struct.unpack("<HH", v[:4])
        return (r == 0), e
    return False, -1


def drain(ch, g, seconds=1.0, skip=(0x24, 0x25, 0x26)):
    """Collect indications for a while and return [(msg_id, tlvs), ...]."""
    out = []
    end = time.time() + seconds
    while time.time() < end:
        frame = ch.recv(0.3)
        if not frame:
            continue
        msg = g.parse(frame)
        if not msg or msg["msg"] in skip:
            continue
        out.append((msg["msg"], msg["tlvs"]))
    return out
