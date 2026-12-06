#!/usr/bin/env python3
"""往 AT 口写一次 AT，然后长时间监听，看有没有积压的响应被吐出来。

用法: at-listen.py [监听秒数] [要发的命令]
"""
import os
import select
import sys
import time

DEV = os.environ.get("LMI_SMS_AT", "/dev/wwan0at0")
secs = float(sys.argv[1]) if len(sys.argv) > 1 else 45.0
cmd = sys.argv[2] if len(sys.argv) > 2 else "AT"

fd = os.open(DEV, os.O_RDWR | os.O_NONBLOCK)
time.sleep(0.1)
while True:
    r, _, _ = select.select([fd], [], [], 0.1)
    if not r:
        break
    os.read(fd, 4096)

t0 = time.time()
os.write(fd, (cmd + "\r").encode())
print("t=%5.1f > %s" % (0.0, cmd), flush=True)

while time.time() - t0 < secs:
    r, _, _ = select.select([fd], [], [], 0.2)
    if not r:
        continue
    d = os.read(fd, 4096)
    if d:
        print("t=%5.1f < %r" % (time.time() - t0, d), flush=True)
os.close(fd)
print("t=%5.1f 结束，什么都没收到" % (time.time() - t0), flush=True)
