import os, select, sys, time

dev = sys.argv[1] if len(sys.argv) > 1 else "/dev/wwan0at0"
t0 = time.time()

def drain(fd, t):
    out = b""
    end = time.time() + t
    while time.time() < end:
        r, _, _ = select.select([fd], [], [], 0.1)
        if not r: continue
        try: d = os.read(fd, 4096)
        except OSError as e: return out + ("<<%s>>" % e).encode()
        if not d: break
        out += d
    return out

# The node appears the instant the EE flips, but AMSS's AT/DUN parser answers
# only later. Reopen + retry until it does, otherwise every command returns b''.
fd = None
for n in range(120):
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
        try: os.close(fd)
        except OSError: pass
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
    try: os.write(fd, cmd.encode())
    except OSError as e:
        print("t=%5.1f %-16s write failed: %s" % (time.time() - t0, cmd.strip(), e)); return b""
    time.sleep(0.15)
    d = drain(fd, wait)
    print("t=%5.1f %-16s %r" % (time.time() - t0, cmd.strip(), d[:260]))
    return d

for cmd, w in [("AT+CGMI\r", 1.2), ("AT+CGMM\r", 1.2), ("AT+CGMR\r", 1.2),
               ("AT+CGSN\r", 1.2), ("AT+GOOGVER\r", 1.5),
               ("AT+CFUN?\r", 1.2), ("AT+CEER\r", 1.2), ("AT+CSQ\r", 1.2),
               ("AT+COPS?\r", 1.2), ("AT+CEREG?\r", 1.2),
               ("AT+CFUN=0\r", 4), ("AT+CFUN?\r", 1.2), ("AT+CEER\r", 1.2),
               ("AT+CFUN=1\r", 6), ("AT+CFUN?\r", 1.2), ("AT+CEER\r", 1.2),
               ("AT+CSQ\r", 1.2)]:
    at(cmd, w)
try: os.close(fd)
except OSError: pass
