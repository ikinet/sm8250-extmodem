import os, select, sys, time

# Bring the modem online and then keep talking to it until it stops answering,
# so the last successful AT reply is a modem-side timestamp for the fatal error.
#
# Why this shape (M233): every previous run either sent AT+CFUN=0 on the way to
# CFUN=1 - which tears the F3 log mask down and does not restore it, so the
# capture went silent ~20 s in and stopped on its idle timer long before the
# death at ~100 s - or it sampled CFUN too sparsely to say when the modem died.
# Here CFUN=1 is the only state change, so the DIAG stream runs continuously
# from the trigger to the fatal, and the AT polling gives the death instant
# independently of the F3 capture.

dev = sys.argv[1] if len(sys.argv) > 1 else "/dev/wwan0at0"
budget = float(sys.argv[2]) if len(sys.argv) > 2 else 260.0
t0 = time.time()


def drain(fd, t):
    out = b""
    end = time.time() + t
    while time.time() < end:
        r, _, _ = select.select([fd], [], [], 0.1)
        if not r:
            continue
        try:
            d = os.read(fd, 4096)
        except OSError as e:
            return out + ("<<%s>>" % e).encode()
        if not d:
            break
        out += d
    return out


# The node appears the instant the EE flips, but AMSS's AT/DUN parser answers
# only later. Reopen + retry until it does, otherwise every command returns b''.
fd = None
for n in range(180):
    if fd is None:
        try:
            fd = os.open(dev, os.O_RDWR | os.O_NONBLOCK)
            time.sleep(0.1)
            drain(fd, 0.1)
        except OSError:
            fd = None
            time.sleep(1)
            continue
    try:
        os.write(fd, b"AT\r")
    except OSError:
        try:
            os.close(fd)
        except OSError:
            pass
        fd = None
        time.sleep(1)
        continue
    d = drain(fd, 0.8)
    if b"OK" in d:
        print("t=%5.1f AT ready after %ds" % (time.time() - t0, n + 1))
        break
    time.sleep(0.2)
else:
    print("AT never answered")
    sys.exit(1)


def at(cmd, wait=1.2):
    try:
        os.write(fd, cmd.encode())
    except OSError as e:
        print("t=%5.1f %-16s write failed: %s" % (time.time() - t0, cmd.strip(), e))
        return b""
    time.sleep(0.15)
    d = drain(fd, wait)
    print("t=%5.1f %-16s %r" % (time.time() - t0, cmd.strip(), d[:220]))
    return d


for cmd, w in [("AT+CGMI\r", 1.2), ("AT+CGMM\r", 1.2), ("AT+CGMR\r", 1.2),
               ("AT+CGSN\r", 1.2), ("AT+CFUN?\r", 1.2), ("AT+CEER\r", 1.2)]:
    at(cmd, w)

at("AT+CFUN=1\r", 8)
at("AT+CFUN?\r", 1.2)

# Now stay on the line. AT+CSQ is the cheapest command that only AMSS can answer,
# so it is the liveness probe; CEREG is sampled less often because it walks the
# NAS state machine.
alive_since = None
misses = 0
last_ok = time.time() - t0
n = 0
while time.time() - t0 < budget:
    n += 1
    d = at("AT+CSQ\r", 1.0)
    if b"OK" in d:
        misses = 0
        last_ok = time.time() - t0
    else:
        misses += 1
        print("t=%5.1f MISS %d/3 (last OK at %.1f s)"
              % (time.time() - t0, misses, last_ok))
        if misses >= 3:
            print("=== modem stopped answering at t=%.1f s, last OK %.1f s"
                  % (time.time() - t0, last_ok))
            break
    if n % 5 == 0:
        at("AT+CEREG?\r", 1.2)
    time.sleep(1.0)

try:
    os.close(fd)
except OSError:
    pass
