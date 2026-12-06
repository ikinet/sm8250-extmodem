#!/usr/bin/env python3
"""lmi SDX55M Sahara server (diagnostic, read-only image source).

Why this exists: on lmi the SDX55M MHI event MSI never fires, so device->host
packets are only visible after the SAHARA channel is closed and reopened. This
server therefore runs one open/read/close cycle per packet instead of keeping a
long-lived fd, which is what made earlier loaders stall after one transfer.

Sources: /usr/lib/firmware/qcom/sdx55m/*.mbn (signed, ignored by git).
No EDL/firehose, no NV writes, no image upload other than what SBL requests.
"""
import argparse
import os
import select
import struct
import sys
import time

CMD_HELLO, CMD_HELLO_RESP = 1, 2
CMD_READ_DATA, CMD_END_OF_IMAGE = 3, 4
CMD_DONE, CMD_DONE_RESP = 5, 6
CMD_RESET, CMD_READY, CMD_SWITCH_MODE = 7, 0x0B, 0x0C
CMD_EXEC, CMD_EXEC_RESP, CMD_EXEC_DATA = 0x0D, 0x0E, 0x0F
SAHARA_HELLO_LEN = 48

IMAGE_FILES = {
    6: "apps.mbn",
    8: "qdsp6sw.mbn",
    21: "sbl1.mbn",
    23: "aop.mbn",
    25: "tz.mbn",
    29: "acdb.mbn",
    33: "hyp.mbn",
    34: "mdmddr.mbn",
    36: "multi_image_qti.mbn",
    37: "multi_image.mbn",
    38: "xbl_cfg.elf",
    40: "apdp.mbn",
    41: "devcfg.mbn",
    42: "sec.elf",
}


def log(tag, msg=""):
    print(f"[{time.strftime('%H:%M:%S')}] [{tag}] {msg}", flush=True)


def words_of(data):
    n = len(data) // 4
    return struct.unpack_from(f"<{n}I", data) if n else ()


class Sahara:
    def __init__(self, dev, fwdir, hold_ctrl, hold_data, idle_timeout):
        self.dev = dev
        self.fwdir = fwdir
        self.hold_ctrl = hold_ctrl
        self.hold_data = hold_data
        self.hello_delay = 0.0
        self.idle_timeout = idle_timeout
        self.bytes_sent = 0
        self.packets = 0
        self.images_done = []

    def cycle(self, timeout=None):
        """Open the channel, read one packet, handle it on the same fd, close.

        Responses must be written on the fd that carried the request: a fresh
        fd discards the UL transfer (observed 2026-11-14).
        """
        timeout = self.idle_timeout if timeout is None else timeout
        fd = os.open(self.dev, os.O_RDWR | os.O_NONBLOCK | os.O_CLOEXEC)
        try:
            end = time.monotonic() + timeout
            data = None
            while True:
                left = end - time.monotonic()
                if left <= 0:
                    break
                r, _, _ = select.select([fd], [], [], left)
                if not r:
                    break
                try:
                    chunk = os.read(fd, 4096)
                except BlockingIOError:
                    continue
                if chunk:
                    data = chunk
                    break
            if data is not None:
                self.fd = fd
                try:
                    self.handle(data)
                finally:
                    self.fd = None
            return data
        finally:
            os.close(fd)

    def send(self, payload, hold):
        fd = getattr(self, "fd", None)
        own = fd is None
        if own:
            fd = os.open(self.dev, os.O_RDWR | os.O_NONBLOCK | os.O_CLOEXEC)
        try:
            written = 0
            while written < len(payload):
                written += os.write(fd, payload[written:])
            if hold:
                time.sleep(hold)
        finally:
            if own:
                os.close(fd)

    def image_path(self, image):
        name = IMAGE_FILES.get(image)
        if not name:
            return None
        path = os.path.join(self.fwdir, name)
        return path if os.path.exists(path) else None

    def serve_read_data(self, image, offset, length):
        path = self.image_path(image)
        if path is None:
            log("read_data", f"image={image} UNMAPPED")
            return False
        with open(path, "rb") as fh:
            fh.seek(offset)
            data = fh.read(length)
        if len(data) != length:
            log("read_data", f"image={image} short {len(data)}/{length}")
            return False
        self.send(data, self.hold_data)
        self.bytes_sent += len(data)
        return True

    def fetch_exec_payload(self, cmd_id, length):
        log("tx", f"CMD_EXEC_DATA id={cmd_id}")
        self.send(struct.pack("<3I", CMD_EXEC_DATA, 12, cmd_id), self.hold_ctrl)
        got = b""
        end = time.monotonic() + 30
        while len(got) < length and time.monotonic() < end:
            chunk = self.cycle(6)
            if chunk:
                got += chunk
        return got

    def handle(self, data):
        w = words_of(data)
        cmd = w[0] if w else 0
        pkt_len = w[1] if len(w) > 1 else len(data)
        self.packets += 1
        log("rx", f"len={len(data)} cmd={cmd} pkt_len={pkt_len} words={w[:8]}")

        if cmd == CMD_HELLO:
            version = w[2] if len(w) > 2 else 2
            compatible = w[3] if len(w) > 3 else 1
            mode = w[5] if len(w) > 5 else 0
            log("hello", f"version={version} compatible={compatible} mode={mode}")
            if self.hello_delay > 0:
                log("hello", f"delay {self.hello_delay}s before HELLO_RESP")
                time.sleep(self.hello_delay)
            self.send(struct.pack("<12I", CMD_HELLO_RESP, SAHARA_HELLO_LEN,
                                  version, compatible, 0, mode, 0, 0, 0, 0, 0, 0),
                      self.hold_ctrl)
            log("tx", f"HELLO_RESP mode={mode}")
            return "continue"

        if cmd == CMD_READ_DATA and len(w) >= 5:
            image, offset, length = w[2], w[3], w[4]
            log("read_data", f"image={image} offset={offset} length={length}")
            if not self.serve_read_data(image, offset, length):
                return "stop"
            return "continue"

        if cmd == CMD_END_OF_IMAGE and len(w) >= 4:
            image, status = w[2], w[3]
            log("end_of_image", f"image={image} status={status}")
            if status == 0:
                self.images_done.append(image)
                self.send(struct.pack("<2I", CMD_DONE, 8), self.hold_ctrl)
                log("tx", "DONE")
            return "continue"

        if cmd == CMD_DONE_RESP:
            pending = w[2] if len(w) > 2 else None
            log("done_resp", f"image_tx_pending={pending}")
            return "continue"

        if cmd == CMD_READY:
            log("ready", "CMD_READY -> CMD_EXEC")
            self.send(struct.pack("<3I", CMD_EXEC, 12, self.cmd_id), self.hold_ctrl)
            log("tx", f"CMD_EXEC id={self.cmd_id}")
            return "continue"

        if cmd == CMD_EXEC_RESP and len(w) >= 4:
            length = w[3]
            log("exec_resp", f"id={w[2]} response_len={length}")
            if length:
                payload = self.fetch_exec_payload(w[2], length)
                text = "".join(chr(c) if 32 <= c < 127 or c in (10, 13, 9) else "."
                               for c in payload)
                log("exec_payload", f"bytes={len(payload)}")
                print(text[:6000], flush=True)
                with open("/tmp/sahara_exec_payload.bin", "wb") as fh:
                    fh.write(payload)
            return "continue"

        if cmd == CMD_SWITCH_MODE:
            log("switch_mode", f"mode={w[2] if len(w) > 2 else None}")
            return "continue"

        if cmd == CMD_RESET:
            log("reset", "device sent RESET")
            return "continue"

        log("unknown", f"cmd={cmd} words={w[:8]}")
        return "continue"

    def run(self):
        self.cmd_id = self.args_cmd_id
        idle = 0
        while True:
            data = self.cycle()
            if data is None:
                idle += 1
                log("idle", f"no packet ({idle})")
                if idle >= self.max_idle:
                    return
                continue
            idle = 0
            if self.handle(data) == "stop":
                return


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--dev", default="/dev/mhi_sahara0")
    ap.add_argument("--firmware-dir", default="/usr/lib/firmware/qcom/sdx55m")
    ap.add_argument("--cmd-exec", type=int, default=9)
    ap.add_argument("--hello-delay", type=float, default=0.0)
    ap.add_argument("--hold-ctrl", type=float, default=0.5)
    ap.add_argument("--hold-data", type=float, default=0.02)
    ap.add_argument("--idle-timeout", type=float, default=20.0)
    ap.add_argument("--max-idle", type=int, default=6)
    a = ap.parse_args()

    srv = Sahara(a.dev, a.firmware_dir, a.hold_ctrl, a.hold_data, a.idle_timeout)
    srv.args_cmd_id = a.cmd_exec
    srv.hello_delay = a.hello_delay
    srv.max_idle = a.max_idle
    log("start", f"dev={a.dev} fw={a.firmware_dir} cmd_exec={a.cmd_exec}")
    try:
        srv.run()
    finally:
        log("summary", f"packets={srv.packets} bytes_sent={srv.bytes_sent} "
                        f"images_done={srv.images_done}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
