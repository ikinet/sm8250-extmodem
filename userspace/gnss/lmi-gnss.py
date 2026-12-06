#!/usr/bin/env python3
"""GNSS client for the external SDX55M, over the mhi_raw QMI1 channel.

The GNSS engine lives inside the modem: the AP has no antenna switch, no LNA
enable, no regulator — `vendor/etc/init/*.rc` on the Android side writes no GPIO
at all.  Everything the host can influence goes through QMI LOC, and this file
is that client.  Protocol details and the evidence behind them: docs/GNSS.md.

Why QMI1 and not QRTR
---------------------
IPCR (chan 20/21) answers LOC requests but never delivers a single LOC
indication, so NMEA and position reports never arrive there.  The modem's
host-facing QMI server is QMI1 (ul chan 16 / dl chan 17), which is also what
Android's `qti` holds (pipe_16).

QMUX framing (this is what cost the most time)
----------------------------------------------
    u8  marker    0x01
    u16 length    LE, counts everything AFTER the marker, so len = frame_len-1
    u8  flags     0x00 host->device, 0x80 device->host
    u8  service   0x00 ctl, 0x10 loc
    u8  client    cid, 0 for ctl
    ctl  : u8 qmi_flags, u8  transaction, u16 message, u16 tlv_length
    other: u8 qmi_flags, u16 transaction, u16 message, u16 tlv_length

Frames without the 0x01 marker (or with length = frame_len-3) are dropped by
the modem without any reply.

LOC startup order that works
----------------------------
    ctl sync -> alloc cid(loc) -> set engine lock = 1 -> set operation mode
    -> set nmea types -> register events -> inject time/position -> inject XTRA
    -> start

Two rules that are easy to get wrong:

* ENGINE_LOCK must be 1.  With 0 the modem answers 0x30 and then rejects
  LOC_START with 0x2e, which reads like "the engine cannot start" but is
  really "the engine was never unlocked".  Lock 3 (MT) is worse: START is
  always rejected with 0x2e.
* Assistance data has to be in place *before* LOC_START.  The engine picks its
  Doppler search window from the ephemeris it already holds; with none it
  searches blind and tracks nothing, which shows up as `sv info: sets=0` and an
  empty GSV forever.

Operation mode: MSB (2) with a SUPL server set via 0x42 tracks several times
more satellites than standalone (4) — 25 vs 1~2 in the same spot.  MSB without
a SUPL endpoint is worse than standalone (no NMEA at all), so the two settings
go together.  The SUPL host has to be reachable from the *modem's* data path,
not from the AP.
"""

import json
import os
import select
import socket
import struct
import sys
import time
import urllib.request

MARKER = 0x01
CTL = 0x00
LOC = 0x10

MSG_SYNC = 0x0027
MSG_ALLOC_CID = 0x0022

LOC_REGISTER_EVENTS = 0x21
LOC_START = 0x22
LOC_SET_ENGINE_LOCK = 0x3a
LOC_SET_NMEA_TYPES = 0x3e
LOC_SET_OPERATION_MODE = 0x4a
LOC_INJECT_UTC_TIME = 0x38
LOC_INJECT_POSITION = 0x39
LOC_INJECT_XTRA = 0x00A7

# milliseconds between the GPS epoch (1980-01-06) and the Unix epoch
GPS_EPOCH_OFFSET_MS = 315964800000

EV_POSITION = 1 << 0
EV_SV = 1 << 1
EV_NMEA = 1 << 2

NMEA_TYPES = 0x0f  # gga | rmc | gsa | gsv

# Horizontal uncertainty claimed for the injected position, in metres.  This
# is not cosmetic: the engine sizes its Doppler search window from it, and the
# 5000 m used here for months is why hunc sat at ~4 km and weak signals were
# never acquired.  A site survey is good to a few tens of metres.
HUNC = float(os.environ.get("GNSS_HUNC") or 100.0)

IND_POSITION = 0x24
IND_SV = 0x25
IND_NMEA = 0x26
IND_ENGINE_STATE = 0x2b
IND_XTRA_REQ = 0x29     # modem asks for predicted orbits mid-session
IND_SAT_MEAS = 0xce   # vendor: per-satellite measurements (real CNO values)


def tlv(t, value):
    return struct.pack("<BH", t, len(value)) + value


def qmux(service, client, txn, msg, tlvs=b""):
    if service == CTL:
        hdr = struct.pack("<BBHH", 0x00, txn & 0xFF, msg, len(tlvs))
    else:
        hdr = struct.pack("<BHHH", 0x00, txn & 0xFFFF, msg, len(tlvs))
    body = struct.pack("<BBB", 0x00, service, client) + hdr + tlvs
    return bytes([MARKER]) + struct.pack("<H", len(body) + 2) + body


def parse(frame):
    if len(frame) < 6 or frame[0] != MARKER:
        return None
    if struct.unpack("<H", frame[1:3])[0] != len(frame) - 1:
        return None
    flags, service, client = frame[3], frame[4], frame[5]
    off = 6
    if service == CTL:
        qflags, txn, msg, tlv_len = struct.unpack("<BBHH", frame[off:off + 6])
        off += 6
    else:
        qflags, txn, msg, tlv_len = struct.unpack("<BHHH", frame[off:off + 7])
        off += 7
    tlvs = {}
    end = min(off + tlv_len, len(frame))
    while off + 3 <= end:
        t, l = struct.unpack("<BH", frame[off:off + 3])
        off += 3
        tlvs[t] = frame[off:off + l]
        off += l
    return dict(service=service, client=client, qflags=qflags, txn=txn,
                msg=msg, tlvs=tlvs)


class Chan:
    def __init__(self, name):
        self.dev = "/sys/kernel/debug/mhi_raw/" + name
        self.rfd = os.open(self.dev + "_stream", os.O_RDONLY | os.O_NONBLOCK)

    def send(self, frame):
        fd = os.open(self.dev, os.O_WRONLY)
        try:
            os.write(fd, frame)
        finally:
            os.close(fd)

    def recv(self, timeout):
        r, _, _ = select.select([self.rfd], [], [], timeout)
        if not r:
            return None
        try:
            data = os.read(self.rfd, 8192)
        except BlockingIOError:
            return None
        except OSError:
            # channel torn down (modem reset / mhi_raw unbound): let systemd restart us
            raise SystemExit(1)
        return data or None

    def wait(self, txn, timeout=4.0):
        end = time.time() + timeout
        while time.time() < end:
            frame = self.recv(0.2)
            if frame is None:
                continue
            msg = parse(frame)
            if msg and msg["txn"] == txn and msg["qflags"] != 0x04:
                return msg
        return None


def result_of(msg):
    v = (msg or {}).get("tlvs", {}).get(0x02, b"")
    if len(v) >= 4:
        r, e = struct.unpack("<HH", v[:4])
        return (r == 0), e
    return False, -1


def f32(b):
    return struct.unpack("<f", b[:4])[0] if len(b) >= 4 else None


def f64(b):
    return struct.unpack("<d", b[:8])[0] if len(b) >= 8 else None


def u32(b):
    return struct.unpack("<I", b[:4])[0] if len(b) >= 4 else 0


CONSTELLATIONS = {1: "GPS", 2: "SBAS", 3: "GAL", 4: "QZS", 5: "GLO", 6: "BDS"}


def sv_rows(tlvs):
    """Decode the satellite list in an SV-info indication.

    Each entry is 28 bytes: u32 tag, u32 constellation, u32 svId, u32 status,
    f32 elevation, f32 azimuth, f32 C/N0.  A C/N0 of 0 means the engine knows
    the satellite's position (it has ephemeris) but is not receiving it, while
    an elevation of 0 means the opposite: signal without ephemeris.  Only
    entries with both can take part in a solution.
    """
    rows = []
    for key in sorted(tlvs):
        if key < 0x10:
            continue
        block = tlvs[key]
        if len(block) < 2:
            continue
        count = block[0]
        if not 1 <= count <= 64:
            continue
        size = (len(block) - 1) // count
        if not 26 <= size <= 32:
            continue
        for i in range(count):
            off = 1 + i * size
            if off + 28 > len(block):
                break
            cons = u32(block[off + 4:off + 8])
            svid = u32(block[off + 8:off + 12])
            if cons not in CONSTELLATIONS or svid == 0:
                continue
            rows.append((CONSTELLATIONS[cons], svid & 0xFFFF,
                         f32(block[off + 16:off + 20]) or 0.0,
                         f32(block[off + 20:off + 24]) or 0.0,
                         f32(block[off + 24:off + 28]) or 0.0))
    # Several TLV slots carry overlapping copies of the same list; keep the
    # first occurrence of each satellite.
    seen = set()
    unique = []
    for row in rows:
        key = (row[0], row[1])
        if key in seen:
            continue
        seen.add(key)
        unique.append(row)
    return unique


def update_nmea_state(sentence, nmea):
    """Fold the GGA/GSA/RMC fields a display wants into `nmea`.

    Only the fields that do not already come from a QMI indication are worth
    taking here: GGA carries the fix quality and the satellite count the engine
    actually used, GSA the DOP triplet, RMC the speed and course.  Everything
    else (per-satellite elevation/C/N0) is better served by `0x25`.
    """
    body = sentence.split("*", 1)[0]
    f = body.split(",")
    if len(f) < 3:
        return
    tag = f[0][-3:]
    try:
        if tag == "GGA" and len(f) >= 10:
            nmea["quality"] = int(f[6] or 0)
            nmea["used"] = int(f[7] or 0)
            nmea["hdop"] = float(f[8]) if f[8] else None
            nmea["alt"] = float(f[9]) if f[9] else None
            nmea["utc"] = f[1]
        elif tag == "GSA" and len(f) >= 18:
            nmea["fix_type"] = int(f[2] or 0)
            nmea["pdop"] = float(f[15]) if f[15] else None
            nmea["hdop"] = float(f[16]) if f[16] else None
            nmea["vdop"] = float(f[17]) if f[17] else None
        elif tag == "RMC" and len(f) >= 8:
            nmea["speed_kn"] = float(f[7]) if f[7] else None
            if len(f) > 8 and f[8]:
                nmea["course"] = float(f[8])
            nmea["date"] = f[9] if len(f) > 9 else None
    except ValueError:
        # A field the engine left as garbage is not worth a crash; the next
        # sentence one second later carries the same numbers again.
        pass


def note_xtra(status, parts, bad, why):
    """Record the last XTRA injection so the display can show its age."""
    status["xtra"] = {"parts": parts, "bad": bad, "why": why,
                      "at": round(time.time(), 1)}


def fetch_xtra(log):
    """Return an XTRA blob, from the on-disk cache when it is still fresh.

    The modem's engine only narrows its Doppler search for constellations it
    has ephemeris for, and that is worth roughly 10 dB of sensitivity.  Android
    downloads this file every cold start; without it a session starts from a
    blind search and never converges in a poor sky view.
    """
    name = os.environ.get("GNSS_XTRA_NAME", "xtra2.bin")
    path = "/var/cache/lmi-gnss/" + name
    url = os.environ.get("GNSS_XTRA_URL", "http://path3.xtracloud.net/" + name)
    try:
        age = time.time() - os.stat(path).st_mtime
        if age < 12 * 3600:
            with open(path, "rb") as f:
                return f.read()
    except OSError:
        pass
    try:
        with urllib.request.urlopen(url, timeout=10) as r:
            blob = r.read()
        if len(blob) < 1000:
            log("xtra download        short (%d bytes)" % len(blob))
            return None
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "wb") as f:
            f.write(blob)
        log("xtra download        %d bytes" % len(blob))
        return blob
    except Exception as exc:
        log("xtra download        failed: %s" % exc)
        return None


def inject_xtra(sess, blob):
    """Feed the blob through LOC_INJECT_XTRA_DATA (0x00A7) in 1000-byte parts."""
    total = len(blob)
    part = 1000
    parts = (total + part - 1) // part
    bad = 0
    for n in range(parts):
        chunk = blob[n * part:(n + 1) * part]
        ok = sess.req("", LOC, LOC_INJECT_XTRA,
                      tlv(0x01, struct.pack("<I", total)) +
                      tlv(0x02, struct.pack("<H", parts)) +
                      tlv(0x03, struct.pack("<H", n + 1)) +
                      tlv(0x04, struct.pack("<H", len(chunk)) + chunk))
        if not ok:
            bad += 1
    return parts, bad


def refresh_assist(sess, log, with_position=True):
    """Re-inject UTC time, and the coarse position while there is no fix.

    The modem ages both out within minutes, and with a stale position the engine
    has to search a much wider Doppler window, which costs ~10 dB of sensitivity.

    The position half must be skipped once the engine has a satellite fix.  A
    100 m coarse position overwrites the engine's own solution: measured on
    2026-12-03, every `refresh position ok` was immediately followed by
    `fix state -> lost`, and the fix never survived a full minute because of it.
    Time injection is harmless in either state.
    """
    gps_ms = int(time.time() * 1000) - GPS_EPOCH_OFFSET_MS
    sess.req("refresh time", LOC, LOC_INJECT_UTC_TIME,
             tlv(0x01, struct.pack("<Q", gps_ms)) +
             tlv(0x02, struct.pack("<I", 50)) +
             tlv(0x10, struct.pack("<i", 1)))
    lat_s, lon_s = os.environ.get("GNSS_LAT"), os.environ.get("GNSS_LON")
    if with_position and lat_s and lon_s:
        sess.req("refresh position", LOC, LOC_INJECT_POSITION,
                 tlv(0x10, struct.pack("<d", float(lat_s))) +
                 tlv(0x11, struct.pack("<d", float(lon_s))) +
                 tlv(0x12, struct.pack("<f", HUNC)) +
                 tlv(0x13, bytes([90])) +
                 tlv(0x14, struct.pack("<I", 3)) +
                 tlv(0x1d, struct.pack("<I", 3)))


class NmeaServer:
    """Publish NMEA sentences on a unix socket for geoclue to consume.

    This geoclue build (ArmadaOS, 2.7) has two ways to reach a GPS: it browses
    avahi for `_nmea-0183._tcp` services and connects over TCP, or it takes a
    `nmea-socket=` path straight from geoclue.conf.  The socket route needs
    neither avahi-daemon (masked on this image) nor avahi-publish-service (not
    packaged), so it is the only one that works without adding software.

    Sentences are published only while the engine holds a satellite fix.  The
    engine also reports a position that is just the coarse position we injected
    (tech bit5) and geoclue would believe it, so publishing unconditionally
    would hand every consumer a fake location.
    """

    def __init__(self, path, log):
        self.path = path
        self.log = log
        self.clients = []
        self.dirty = 0
        self.last_accept = 0.0
        try:
            os.unlink(path)
        except OSError:
            pass
        self.sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        self.sock.bind(path)
        # geoclue runs as its own uid; 0666 is the only way it can connect
        # without a group shared with this root service.
        os.chmod(path, 0o666)
        self.sock.listen(4)
        self.sock.setblocking(False)
        log("nmea socket          %s" % path)

    def accept(self):
        # The main loop runs a few hundred times a second; polling a listener
        # that has nothing queued every time is pure syscall traffic.  A
        # client waits at most 20 ms for the connection to be picked up.
        now = time.time()
        if now - self.last_accept < 0.02:
            return
        self.last_accept = now
        try:
            conn, _ = self.sock.accept()
        except OSError:
            return
        conn.setblocking(False)
        self.clients.append(conn)
        self.log("nmea client          connected (%d)" % len(self.clients))

    def publish(self, sentence):
        if not self.clients:
            return
        data = (sentence + "\r\n").encode("ascii", "replace")
        for conn in list(self.clients):
            try:
                conn.send(data)
            except OSError:
                # EAGAIN means the reader is behind; leaving the sentence out
                # costs one update and is better than blocking the QMI loop.
                continue
            except Exception:
                self.clients.remove(conn)
                self.log("nmea client          dropped (%d)" % len(self.clients))
        # geoclue drops the connection when it stops caring, and a half-closed
        # socket stays writable forever; probe the read side now and then.
        self.dirty += 1
        if self.dirty % 60:
            return
        self.dirty = 0
        for conn in list(self.clients):
            try:
                if conn.recv(64, socket.MSG_DONTWAIT) == b"":
                    conn.close()
                    self.clients.remove(conn)
                    self.log("nmea client          closed (%d)" % len(self.clients))
            except BlockingIOError:
                pass
            except OSError:
                conn.close()
                self.clients.remove(conn)
                self.log("nmea client          closed (%d)" % len(self.clients))


class StatusServer:
    """Publish engine state as newline-delimited JSON on a unix socket.

    NMEA cannot feed a sky view: `GSV` only lists what the engine decides to
    report and, on this firmware, often carries a single satellite while `0x25`
    knows about a dozen.  `0x25` also keeps satellites that have signal but no
    ephemeris (elevation 0) and ones that have ephemeris but no signal (C/N0 0)
    apart, which is exactly the distinction a tracking display needs.

    One JSON object per line, pushed about once a second, so a reader can block
    on a line at a time without framing anything.
    """

    def __init__(self, path, log):
        self.path = path
        self.log = log
        self.clients = []
        self.last_accept = 0.0
        try:
            os.unlink(path)
        except OSError:
            pass
        self.sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        self.sock.bind(path)
        # Same reason as the NMEA socket: the display runs as the desktop user.
        os.chmod(path, 0o666)
        self.sock.listen(4)
        self.sock.setblocking(False)
        log("status socket        %s" % path)

    def accept(self):
        now = time.time()
        if now - self.last_accept < 0.02:
            return
        self.last_accept = now
        try:
            conn, _ = self.sock.accept()
        except OSError:
            return
        conn.setblocking(False)
        self.clients.append(conn)
        self.log("status client        connected (%d)" % len(self.clients))

    def publish(self, snapshot):
        if not self.clients:
            return
        data = (json.dumps(snapshot, separators=(",", ":")) + "\n").encode()
        for conn in list(self.clients):
            try:
                conn.send(data)
            except OSError:
                # EAGAIN: the reader is behind.  Dropping one snapshot is
                # better than stalling the QMI loop.
                continue
            except Exception:
                conn.close()
                self.clients.remove(conn)
                self.log("status client        dropped (%d)" % len(self.clients))

    def probe(self):
        """Drop clients that hung up; a half-closed socket stays writable."""
        for conn in list(self.clients):
            try:
                if conn.recv(64, socket.MSG_DONTWAIT) == b"":
                    conn.close()
                    self.clients.remove(conn)
                    self.log("status client        closed (%d)"
                             % len(self.clients))
            except BlockingIOError:
                pass
            except OSError:
                conn.close()
                self.clients.remove(conn)
                self.log("status client        closed (%d)"
                         % len(self.clients))


class Session:
    def __init__(self, chan, log):
        self.ch = chan
        self.log = log
        self.txn = 1
        self.cid = 0

    def req(self, tag, service, msg, tlvs=b""):
        txn = self.txn
        self.txn += 1
        self.ch.send(qmux(service, self.cid, txn, msg, tlvs))
        ok, err = result_of(self.ch.wait(txn))
        # An empty tag means the caller reports progress itself (the XTRA
        # injection is ~60 parts and would otherwise bury the log).
        if tag:
            self.log("%-20s %s" % (tag, "ok" if ok else "fail err=0x%02x" % err))
        return ok

    def setup(self):
        self.cid = 0
        self.req("ctl sync", CTL, MSG_SYNC)
        txn = self.txn
        self.txn += 1
        self.ch.send(qmux(CTL, 0, txn, MSG_ALLOC_CID, tlv(0x01, bytes([LOC]))))
        msg = self.ch.wait(txn)
        alloc = (msg or {}).get("tlvs", {}).get(0x01, b"")
        self.cid = alloc[1] if len(alloc) >= 2 else 1
        self.log("alloc cid            cid=%d" % self.cid)

        # QmiLocOperationMode: 1 = MSB, 2 = MSB, 3 = MSA, 4 = standalone.
        # Default 4.  Android asks for 2, but MSB defers acquisition to a SUPL
        # server; with no reachable SUPL endpoint the engine produces no NMEA at
        # all, so 2 is only worth setting once a SUPL proxy exists.
        lock = int(os.environ.get("GNSS_LOCK") or 1)
        self.req("engine lock %d" % lock, LOC, LOC_SET_ENGINE_LOCK,
                 tlv(0x01, struct.pack("<I", lock)))
        mode = int(os.environ.get("GNSS_MODE") or 4)
        if not self.req("op mode %d" % mode, LOC, LOC_SET_OPERATION_MODE,
                        tlv(0x01, struct.pack("<I", mode))):
            self.req("op mode assisted", LOC, LOC_SET_OPERATION_MODE,
                     tlv(0x01, struct.pack("<I", 1)))
        self.req("nmea types", LOC, LOC_SET_NMEA_TYPES,
                 tlv(0x01, struct.pack("<I", NMEA_TYPES)))
        self.req("register events", LOC, LOC_REGISTER_EVENTS,
                 tlv(0x01, struct.pack("<Q", 0xffffffffffffffff)))
        # Ask the engine to report every constellation.  0x88 carries two u64
        # masks (TLV 0x10 / 0x11).  Note that this is *not* the gate for
        # multi-constellation: the modem accepts it, reads back 0x3f, and still
        # only searches what it has ephemeris for.  Kept because Android sends
        # it and it costs one message.
        self.req("constell report all", LOC, 0x0088,
                 tlv(0x10, struct.pack("<Q", 0x3f)) +
                 tlv(0x11, struct.pack("<Q", 0)))
        # The modem's own clock is stuck years in the past, and its GNSS engine
        # will not correlate anything until the AP tells it the time.  Android
        # does this from NTP; without it the engine runs but tracks zero
        # satellites.  Message 0x0038, not 0x0028 (that one is "invalid").
        gps_ms = int(time.time() * 1000) - GPS_EPOCH_OFFSET_MS
        injected = False
        for src in (1, 2, 0):
            if self.req("inject utc time %d" % src, LOC, LOC_INJECT_UTC_TIME,
                        tlv(0x01, struct.pack("<Q", gps_ms)) +
                        tlv(0x02, struct.pack("<I", 50)) +
                        tlv(0x10, struct.pack("<i", src))):
                injected = True
                break
        if not injected:
            self.log("inject utc time      all sources rejected")
        # A coarse position lets the engine predict the expected Doppler.  The
        # modem's own placeholder (30.0, 104.0, hunc 1633 km) is useless, so
        # allow an explicit one via GNSS_LAT / GNSS_LON.
        lat_s, lon_s = os.environ.get("GNSS_LAT"), os.environ.get("GNSS_LON")
        if lat_s and lon_s:
            self.req("inject position", LOC, LOC_INJECT_POSITION,
                     tlv(0x10, struct.pack("<d", float(lat_s))) +
                     tlv(0x11, struct.pack("<d", float(lon_s))) +
                     tlv(0x12, struct.pack("<f", HUNC)) +
                     tlv(0x13, bytes([90])) +
                     tlv(0x14, struct.pack("<I", 3)) +
                     tlv(0x1d, struct.pack("<I", 3)))
        # Android's HAL always sets the protocol parameters before starting a
        # session; 0x14 is A_GLONASS_POS_PROTOCOL_SELECT (gps.conf ships 0xf),
        # 0x12/0x13 are the SUPL/LPP versions and 0x18/0x1b the LPPe flags.
        # TLV 0x18 is a single byte in the HAL's request; sending it as u32 is
        # what made this fail with 0x01 (malformed) for so long.  The modem also
        # accepts only one parameter per request — the HAL sends five separate
        # 0x54 messages — so combining them returns 0x5e.
        for tag, tid, val in (("supl version", 0x12, struct.pack("<I", 2)),
                              ("lpp profile", 0x13, struct.pack("<I", 3)),
                              ("a-glonass", 0x14, struct.pack("<I", 0x0f)),
                              ("lppe cp", 0x18, bytes([0])),
                              ("lppe up", 0x1b, struct.pack("<I", 0))):
            self.req("protocol %s" % tag, LOC, 0x0054, tlv(tid, val))
        # MSB (mode 2) hands acquisition to a SUPL server; without one the
        # engine waits forever and emits no NMEA at all.  Same endpoint the
        # Android HAL uses.
        supl = os.environ.get("GNSS_SUPL")
        if supl:
            self.req("supl server", LOC, 0x0042,
                     tlv(0x01, struct.pack("<I", 3)) +
                     tlv(0x12, supl.encode()))
        # Two injections, deliberately: one before START and one after.
        #
        # Injecting before START alone leaves `0x25` reporting "none" for the
        # whole session even though `0x86` shows four satellites being measured
        # with 73~83 degree elevations - the engine measures them but never
        # promotes them to a tracked list.  Injecting 45 s *after* START is the
        # only arrangement that has produced satellites with both a geometry and
        # a C/N0 (three GLONASS, 2026-12-03).  Doing both covers the case where
        # either half is what the engine actually latches onto.
        blobs = []
        if os.environ.get("GNSS_XTRA", "1") != "0":
            for name in filter(None, os.environ.get("GNSS_XTRA_FILES",
                                                   "xtra2.bin").split(",")):
                os.environ["GNSS_XTRA_NAME"] = name
                blob = fetch_xtra(self.log)
                if not blob:
                    continue
                blobs.append((name, blob))
                parts, bad = inject_xtra(self, blob)
                self.log("inject xtra %-16s %d parts, %d rejected (pre-start)"
                         % (name, parts, bad))
        # Android sends a wider set (0x11/0x15/0x16/0x1a), but those are vendor
        # extensions this firmware answers with 0x2e.  These four are the ones it
        # has always accepted.
        started = self.req("start session 0", LOC, LOC_START,
                           tlv(0x01, bytes([0])) +
                           tlv(0x10, struct.pack("<I", 1)) +
                           tlv(0x12, struct.pack("<I", 1)) +
                           tlv(0x13, struct.pack("<I", 1000)))
        if started:
            for name, blob in blobs:
                parts, bad = inject_xtra(self, blob)
                self.log("inject xtra %-16s %d parts, %d rejected (post-start)"
                         % (name, parts, bad))
        return started


def main():
    name = os.environ.get("GNSS_CHAN", "QMI1")
    outfile = os.environ.get("GNSS_NMEA_OUT")
    quiet = os.environ.get("GNSS_QUIET") == "1"

    def log(line):
        if not quiet:
            print(line, flush=True)

    ch = Chan(name)
    sess = Session(ch, log)
    if not sess.setup():
        print("setup failed", file=sys.stderr, flush=True)
        return 1

    nmea_out = open(outfile, "a", buffering=1) if outfile else None
    sock_path = os.environ.get("GNSS_NMEA_SOCKET")
    nmea_srv = NmeaServer(sock_path, log) if sock_path else None
    status_path = os.environ.get("GNSS_STATUS_SOCKET")
    status_srv = StatusServer(status_path, log) if status_path else None
    # Live snapshot handed to StatusServer.  Every branch below writes into it
    # instead of logging, so the display sees one coherent picture rather than
    # a 30 s-old `sv info` line next to a 5 s-old position.
    status = {
        "t": 0.0,
        "started": time.time(),
        "fix": {"ok": False},
        "sv": [],
        "nmea": {},
        "xtra": {"parts": 0, "at": 0.0},
    }
    last_status = 0.0
    have_fix = False
    last_print = 0.0
    last_nofix = 0.0
    last_meas_log = 0.0
    last_sv_log = 0.0
    unknown_seen = {}
    last_refresh = 0.0
    # Injecting XTRA once before LOC_START is not enough: the modem asks for it
    # again while the session runs (IND 0x29, every 8-10 min) and gives up
    # looking for constellations it has no ephemeris for when the request goes
    # unanswered.  Answering it is what finally produced several usable
    # GLONASS satellites (elevation *and* C/N0) instead of the usual 0-1.
    xtra_blob = None
    xtra_tries = 0
    lost_at = 0.0
    # A third injection, 45 s into the session.  The one arrangement that has
    # ever produced satellites with both geometry and C/N0 was a throwaway
    # script that fired XTRA at t+45 s *after* START; injecting right at START
    # or before it both leave `0x25` reporting "none" even while `0x86` shows
    # four satellites under measurement.  Cheap to try, so try it.
    late_inject_at = time.time() + 45.0
    late_done = os.environ.get("GNSS_XTRA", "1") == "0"
    while True:
        if nmea_srv:
            nmea_srv.accept()
        if status_srv:
            status_srv.accept()
            now_s = time.time()
            # 1 Hz is enough for a display and cheap enough to run forever.
            if now_s - last_status >= 1.0:
                last_status = now_s
                status["t"] = now_s
                status["uptime"] = now_s - status["started"]
                status_srv.publish(status)
                status_srv.probe()
        if not late_done and time.time() >= late_inject_at:
            late_done = True
            blob = fetch_xtra(log)
            if blob:
                parts, bad = inject_xtra(sess, blob)
                log("inject xtra          %d parts, %d rejected (t+45s)"
                    % (parts, bad))
                note_xtra(status, parts, bad, "t+45s")
        if time.time() - last_refresh >= 60.0:
            refresh_assist(sess, log, with_position=not have_fix)
            last_refresh = time.time()
        frame = ch.recv(1.0)
        if frame is None:
            # This debugfs file implements no .poll: with an empty ring, poll
            # still reports it readable and read returns 0, so the loop would
            # spin and pin a core (measured: 22 782 failing calls in 6 s).
            # Sleeping here — and only here, never inside Chan.recv — brings
            # the process to ~2% without costing frames: the ring is small and
            # drops new data once full, so a slow reader loses messages.  The
            # setup path goes through Chan.wait() and stays at full speed.
            time.sleep(0.002)
            continue
        msg = parse(frame)
        if msg is None:
            continue
        t = msg["tlvs"]

        if msg["msg"] == IND_NMEA:
            # TLV 0x01 is the bare sentence: it starts with '$' and has no
            # length prefix.  Reading v[0] as a length (0x24 = 36) truncates
            # every sentence to 36 bytes and eats the '$', which silently
            # hides satellites in GSV and the fix quality in GGA.
            v = t.get(0x01, b"")
            text = v.decode("ascii", "replace")
            start = text.find("$")
            sentence = (text[start:] if start >= 0 else text).strip()
            if sentence:
                if nmea_out:
                    nmea_out.write(sentence + "\n")
                else:
                    print(sentence, flush=True)
                # The display wants quality/DOP/speed even before a fix, so
                # this runs regardless of `have_fix`.
                update_nmea_state(sentence, status["nmea"])
                if nmea_srv and have_fix:
                    # GSV/GSA without a fix still describe what the engine sees,
                    # but a consumer that starts reading mid-stream would join
                    # on whichever sentence came next; a fix at least keeps the
                    # reported position honest.
                    nmea_srv.publish(sentence)
            continue

        if msg["msg"] == IND_POSITION:
            lat, lon = f64(t.get(0x10, b"")), f64(t.get(0x11, b""))
            if lat is None or lon is None:
                continue
            alt = f32(t.get(0x1b, b""))
            hunc = f32(t.get(0x12, b""))
            conf = t.get(0x16, b"\x00")[0]
            rel = u32(t.get(0x17, b""))
            tech = u32(t.get(0x23, b""))
            now = time.time()
            # with no sky view the modem still reports a placeholder position
            # (lat 30.0 / lon 104.0) with hunc in the thousands of km, so only
            # trust a position whose horizontal uncertainty is sane
            hunc_val = hunc if hunc is not None else 1e9
            # A position report is not a fix.  The engine happily echoes the
            # injected coarse position back with tech bit5 (injected) + bit2
            # (wifi), lat/lon equal to the injection to the last digit and hunc
            # climbing monotonically.  Only tech bit0 means satellites.
            sat_fix = bool(tech & 0x01)
            fixed = (not (lat == 0.0 and lon == 0.0) and hunc_val < 1000.0
                     and sat_fix)
            status["fix"] = {
                "ok": fixed,
                # Keep the raw numbers even without a fix: a display that
                # shows "no fix, hunc 4200 m, tech 36" tells an operator far
                # more than an empty panel does.
                "lat": lat, "lon": lon, "alt": alt,
                "hunc": hunc, "conf": conf, "rel": rel, "tech": tech,
                "at": now,
            }
            if fixed != have_fix:
                log("fix state -> %s" % ("acquired" if fixed else "lost"))
                have_fix = fixed
                last_print = 0.0
                # Losing a fix twice inside 90 s means the engine is not holding
                # on to the ephemeris it was solving with; re-inject rather than
                # wait for the modem's own 0x29 request.
                if fixed:
                    lost_at = 0.0
                elif lost_at and now - lost_at < 90.0 and xtra_blob:
                    parts, bad = inject_xtra(sess, xtra_blob)
                    log("xtra re-inject after loss  %d parts, %d rejected"
                        % (parts, bad))
                    note_xtra(status, parts, bad, "after loss")
                    lost_at = 0.0
                else:
                    lost_at = now
            if fixed and now - last_print >= 5.0:
                print("fix lat=%.7f lon=%.7f alt=%s hunc=%s conf=%d%% rel=%d tech=%d"
                      % (lat, lon,
                         "%.1fm" % alt if alt is not None else "?",
                         "%.1fm" % hunc if hunc is not None else "?",
                         conf, rel, tech), flush=True)
                last_print = now
            elif not fixed and now - last_nofix >= 30.0:
                log("no fix yet (hunc=%s tech=%d)"
                    % ("%.0fm" % hunc if hunc is not None else "?", tech))
                last_nofix = now
            continue

        if msg["msg"] == IND_SV:
            # TLV 0x10 is the satellite list: u8 count followed by fixed-size
            # entries (28 bytes: u32 tag, u32 constellation, u32 svId,
            # u32 status, f32 elevation, f32 azimuth, f32 C/N0).  Some frames
            # carry a 29th trailing byte; the field offsets are unchanged.
            # A satellite is only usable in a solution when it has both a
            # position (ephemeris) and a signal (C/N0) — the two arrive
            # separately and mixing them up is easy.
            if time.time() - last_sv_log >= 30.0:
                last_sv_log = time.time()
                rows = sv_rows(t)
                if not rows:
                    log("sv info: none")
                else:
                    usable = [r for r in rows if r[4] > 0 and r[2] > 0]
                    log("sv info: %d tracked, %d usable (%s)"
                        % (len(rows), len(usable),
                           " ".join("%s%d el%.0f az%.0f %s"
                                    % (r[0], r[1], r[2], r[3],
                                       "%.1f" % r[4] if r[4] > 0 else "-")
                                    for r in rows)))
            # Refreshed on every frame, not just when the log line is due: the
            # display redraws at 1 Hz and a 30 s-stale sky plot looks broken.
            status["sv"] = [
                {"sys": r[0], "id": r[1],
                 "el": round(r[2], 1), "az": round(r[3], 1),
                 "cno": round(r[4], 1),
                 # `used` is the engine's own notion: it needs both a position
                 # and a signal before it can contribute to the solution.
                 "used": bool(r[2] > 0 and r[4] > 0)}
                for r in sv_rows(t)
            ]
            continue

        if msg["msg"] == IND_ENGINE_STATE:
            print("engine state %s" % {hex(k): v.hex() for k, v in t.items()},
                  flush=True)
            continue

        if msg["msg"] == IND_XTRA_REQ:
            # The modem asks for predicted orbits mid-session and tells us the
            # URL and the size limits in the same frame.  Ignoring this used to
            # cost us the whole session: no constellation without ephemeris is
            # ever searched, so only satellites the engine already had stayed
            # in the list.
            url = b""
            raw = t.get(0x10, b"")
            if raw and len(raw) > 1:
                # u8 length prefix followed by the URL
                n = raw[0]
                url = raw[1:1 + n]
            log("xtra requested by modem%s"
                % (" (%s)" % url.decode("ascii", "replace") if url else ""))
            if xtra_blob is None and xtra_tries < 3:
                xtra_tries += 1
                xtra_blob = fetch_xtra(log)
            if xtra_blob:
                parts, bad = inject_xtra(sess, xtra_blob)
                log("xtra re-inject       %d parts, %d rejected" % (parts, bad))
                note_xtra(status, parts, bad, "modem request")
            continue

        if msg["msg"] == IND_SAT_MEAS:
            # one TLV per satellite: u16 az, u16 el, u8 cno, ...
            cnos = []
            rows = []
            for k in sorted(t):
                v = t[k]
                if k >= 0x10 and len(v) >= 5:
                    az, el, cno = struct.unpack_from("<HHB", v, 0)
                    cnos.append(cno)
                    rows.append("%02x:%d/%d/%d" % (k, az, el, cno))
            if cnos:
                last_meas = time.time()
                if last_meas - last_meas_log >= 30.0:
                    log("sat measurements: %d (cno %d..%d dB-Hz) %s"
                        % (len(cnos), min(cnos), max(cnos), " ".join(rows)))
                    last_meas_log = last_meas
            continue

        # Everything we do not model yet is worth seeing: the modem reports
        # session failures and engine transitions through indications, and a
        # silent drop hides the reason a session refused to start.
        mid = msg["msg"]
        if time.time() - unknown_seen.get(mid, 0.0) >= 60.0:
            unknown_seen[mid] = time.time()
            log("ind 0x%02x %s" % (mid, {hex(k): v.hex()[:40]
                                          for k, v in sorted(t.items())}))


if __name__ == "__main__":
    sys.exit(main())
