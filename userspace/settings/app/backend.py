#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""lmi-modem-settings backend.

Talks to lmi-modemd over its Unix socket (one JSON line per request) and
exposes the modem state plus the editable configuration to QML.
"""

from __future__ import annotations

import json
import os
import socket

from PySide6.QtCore import Property, QObject, QTimer, Signal, Slot

SOCK = os.environ.get("LMI_MODEM_SOCK", "/run/lmi-modem/control.sock")
POLL_MS = 2000

FIELDS = ("apn", "profile", "mux", "metric", "mtu", "dns")


def call(cmd, timeout=5.0):
    s = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    s.settimeout(timeout)
    try:
        s.connect(SOCK)
        s.sendall((cmd + "\n").encode())
        data = b""
        while True:
            chunk = s.recv(4096)
            if not chunk:
                break
            data += chunk
        return json.loads(data.decode())
    finally:
        s.close()


class Backend(QObject):
    statusChanged = Signal()
    configChanged = Signal()
    messageChanged = Signal()
    busyChanged = Signal()

    def __init__(self, parent=None):
        super().__init__(parent)
        self._status = {}
        self._config = {}
        self._message = ""
        self._busy = False
        self._timer = QTimer(self)
        self._timer.setInterval(POLL_MS)
        self._timer.timeout.connect(self.refresh)
        self._timer.start()
        self.refresh()

    # ---- properties ----

    @Property("QVariantMap", notify=statusChanged)
    def status(self):
        return self._status

    @Property("QVariantMap", notify=configChanged)
    def config(self):
        return self._config

    @Property(str, notify=messageChanged)
    def message(self):
        return self._message

    @Property(bool, notify=busyChanged)
    def busy(self):
        return self._busy

    @Property(bool, notify=statusChanged)
    def online(self):
        return self._status.get("state") == "up"

    # ---- helpers ----

    def _set_message(self, text):
        if text != self._message:
            self._message = text
            self.messageChanged.emit()

    def _set_busy(self, value):
        if value != self._busy:
            self._busy = value
            self.busyChanged.emit()

    def _apply_reply(self, reply):
        if isinstance(reply, dict) and "status" in reply:
            self._status = reply.get("status") or {}
            self._config = reply.get("config") or self._config
            self.statusChanged.emit()
            self.configChanged.emit()
        elif isinstance(reply, dict):
            self._status = reply
            self.statusChanged.emit()

    # ---- slots ----

    @Slot()
    def refresh(self):
        try:
            self._apply_reply(call("config"))
            self._set_message("")
        except OSError:
            self._status = {"state": "unknown"}
            self.statusChanged.emit()
            self._set_message("守护进程未运行（lmi-modemd）")
        except ValueError:
            self._set_message("守护进程返回了无效数据")

    @Slot()
    def toggle(self):
        self._set_busy(True)
        try:
            self._apply_reply(call("toggle"))
            self._set_message("已切换，正在重连…")
        except OSError as e:
            self._set_message("操作失败: %s" % e)
        finally:
            self._set_busy(False)

    @Slot()
    def reconnect(self):
        self._set_busy(True)
        try:
            self._apply_reply(call("reconnect"))
            self._set_message("正在重连…")
        except OSError as e:
            self._set_message("操作失败: %s" % e)
        finally:
            self._set_busy(False)

    @Slot(str, str)
    def applyBands(self, lte, nr):
        """LTE + NR5G band lock.  "auto" or a comma separated list, e.g.
        "1,3,41" / "41,78,79".

        The daemon applies it through QMI NAS and does not rebuild the call,
        so this is separate from apply()."""
        parts = []
        for key, value, high in (("bands", lte, 64), ("nrbands", nr, 512)):
            v = (value or "").strip().replace(" ", "")
            if not v:
                self._set_message("请至少选择一个频段，或选择自动")
                return
            if v != "auto":
                for tok in v.split(","):
                    if not tok.isdigit() or not 1 <= int(tok) <= high:
                        self._set_message("%s 频段号不合法: %s" % (key, tok))
                        return
            parts.append("%s=%s" % (key, v))
        self._set_busy(True)
        try:
            self._apply_reply(call("set " + " ".join(parts)))
            self._set_message("频段已应用")
        except OSError as e:
            self._set_message("设置失败: %s" % e)
        finally:
            self._set_busy(False)

    @Slot(str, str, str, str, str, str)
    def apply(self, apn, profile, mux, metric, mtu, dns):
        values = {
            "apn": apn.strip(),
            "profile": profile.strip(),
            "mux": mux.strip(),
            "metric": metric.strip(),
            "mtu": mtu.strip(),
            "dns": dns.replace(",", " ").strip(),
        }
        for key in ("profile", "mux", "metric", "mtu"):
            try:
                int(values[key])
            except ValueError:
                self._set_message("%s 必须是整数" % key)
                return
        if not values["apn"]:
            self._set_message("APN 不能为空")
            return
        # The socket protocol is one command per line, so the DNS list travels
        # comma separated and the daemon turns it back into spaces.
        values["dns"] = values["dns"].replace(" ", ",")
        cmd = "set " + " ".join("%s=%s" % (k, values[k]) for k in FIELDS)
        self._set_busy(True)
        try:
            self._apply_reply(call(cmd))
            self._set_message("已保存，正在按新参数重连…")
        except OSError as e:
            self._set_message("保存失败: %s" % e)
        finally:
            self._set_busy(False)
