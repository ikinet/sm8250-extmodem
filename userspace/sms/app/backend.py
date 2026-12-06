#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""lmi 短信 Kirigami 前端：Python 后端。

和 lmi-sms daemon 的 Unix socket 通信（一行 JSON 一请求一响应）。
所有阻塞 IO 都在 QThread 的 Worker 里跑；send 会让 daemon 独占 60–200 s，
这期间 Backend 停止轮询，否则请求会堆在 daemon 的 backlog 里。

环境变量：
  LMI_SMS_SOCK        socket 路径，默认 /run/lmi-sms.sock
  LMI_MOBILE_DEMO=1   假数据模式：不连 socket、不写状态文件，用于 UI 验证
  LMI_MOBILE_STATE    未读状态文件，默认 /var/home/armada/.local/state/lmi-sms-mobile/read.json
  LMI_MOBILE_OPEN_PEER  启动后自动打开的会话（调试钩子）
"""

from __future__ import annotations

import json
import os
import socket
import time
from datetime import datetime

from PySide2.QtCore import Property, QObject, QThread, QTimer, Signal, Slot

SOCK = os.environ.get("LMI_SMS_SOCK", "/run/lmi-sms.sock")
# daemon 每 30 s 把 AT+CSQ 的 rssi 写在这里（M360）。状态栏那个指示器改不动
# （plasma-mobile 的 QML 是编译进插件的），所以信号改在自己的标题栏里显示。
SIGNAL_FILE = os.environ.get("LMI_SMS_SIGNAL", "/run/lmi-sms.signal")
STATE_PATH = os.environ.get(
    "LMI_MOBILE_STATE",
    os.path.expanduser("~/.local/state/lmi-sms-mobile/read.json"),
)
DEMO = os.environ.get("LMI_MOBILE_DEMO", "") not in ("", "0")

POLL_MS = 5000          # 新短信只能靠轮询发现
POLL_TIMEOUT = 12.0     # daemon 单线程，status/list 正常几十 ms
SEND_TIMEOUT = 280.0    # +CMGS 实测最长 176 s

MODEM_NONE, MODEM_DEAD, MODEM_OK = 0, 1, 2
MODEM_TEXT = {MODEM_NONE: "未枚举", MODEM_DEAD: "无响应", MODEM_OK: "在线"}


def read_signal_icon():
    """把 daemon 写的 AT+CSQ 的 rssi 翻成 Breeze 图标名。读不到就返回空串。"""
    try:
        with open(SIGNAL_FILE, encoding="utf-8") as f:
            rssi = int(f.read().split()[0])
    except (OSError, ValueError, IndexError):
        return ""
    if not 0 <= rssi <= 31:
        return ""
    return "network-mobile-%d" % (rssi * 100 // 31 // 20 * 20)


# ------------------------------------------------------------------ socket IO

def rpc(req, timeout):
    """一次连接一次请求。返回解析后的 dict。"""
    s = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    s.settimeout(timeout)
    try:
        s.connect(SOCK)
        s.sendall((json.dumps(req, ensure_ascii=False) + "\n").encode("utf-8"))
        buf = b""
        while not buf.endswith(b"\n"):
            d = s.recv(65536)
            if not d:
                break
            buf += d
        if not buf:
            raise RuntimeError("daemon 关闭了连接，没有响应")
        return json.loads(buf.decode("utf-8", "replace"))
    finally:
        try:
            s.close()
        except OSError:
            pass


def describe(exc):
    if isinstance(exc, socket.timeout):
        return "daemon 无响应（socket 超时，模组可能已异常）"
    if isinstance(exc, BlockingIOError):
        return "daemon 无响应（连接队列已满，daemon 可能卡在 AT 口）"
    if isinstance(exc, FileNotFoundError):
        return "socket %s 不存在（lmi-sms.service 未运行？）" % SOCK
    if isinstance(exc, ConnectionRefusedError):
        return "连不上 %s（连接被拒绝）" % SOCK
    return "%s: %s" % (type(exc).__name__, exc)


class Worker(QObject):
    """跑在 QThread 里，所有 socket 调用都在这里。"""

    status = Signal(dict)
    messages = Signal(list)
    sendDone = Signal(dict)
    deleteDone = Signal(dict)
    failed = Signal(str, str)          # kind, message

    @Slot()
    def poll(self):
        try:
            st = rpc({"cmd": "status"}, POLL_TIMEOUT)
        except Exception as e:                      # noqa: BLE001
            self.failed.emit("poll", describe(e))
            return
        self.status.emit(st if isinstance(st, dict) else {})
        try:
            res = rpc({"cmd": "list", "n": 500}, POLL_TIMEOUT)
        except Exception as e:                      # noqa: BLE001
            self.failed.emit("poll", describe(e))
            return
        if not res.get("ok"):
            self.failed.emit("poll", res.get("error") or "list 失败")
            return
        self.messages.emit(res.get("messages") or [])

    @Slot(str, str)
    def deleteLocal(self, kind, key):
        """kind == "peer" 删整个会话，kind == "id" 删单条。"""
        req = ({"cmd": "delete", "peer": key} if kind == "peer"
               else {"cmd": "delete", "ids": [key]})
        try:
            res = rpc(req, POLL_TIMEOUT)
        except Exception as e:                      # noqa: BLE001
            res = {"ok": False, "error": describe(e)}
        self.deleteDone.emit(res)

    @Slot(str, str)
    def send(self, to, text):
        t0 = time.time()
        try:
            res = rpc({"cmd": "send", "to": to, "text": text}, SEND_TIMEOUT)
        except Exception as e:                      # noqa: BLE001
            res = {"ok": False, "error": describe(e)}
        res["_elapsed"] = time.time() - t0
        self.sendDone.emit(res)


# ------------------------------------------------------------------ 时间格式

def _parse(ts):
    try:
        return datetime.strptime(ts, "%Y-%m-%d %H:%M:%S")
    except (TypeError, ValueError):
        return None


def _fmt_list(ts):
    """今天 HH:MM，今年 MM-DD，更早 YYYY-MM-DD。"""
    dt = _parse(ts)
    if dt is None:
        return ts[:16]
    now = datetime.now()
    if dt.date() == now.date():
        return dt.strftime("%H:%M")
    if dt.year == now.year:
        return dt.strftime("%m-%d")
    return dt.strftime("%Y-%m-%d")


def _fmt_bubble(ts):
    dt = _parse(ts)
    if dt is None:
        return ts[:16]
    now = datetime.now()
    if dt.date() == now.date():
        return dt.strftime("%H:%M")
    return dt.strftime("%m-%d %H:%M")


def _demo_raw():
    """假数据：1 个主会话（含超长中英混排）+ 1 个次要会话，验证分组/排序/未读。"""
    day = datetime.now().strftime("%Y-%m-%d")
    msgs = [
        {"dir": "out", "peer": "13900139000", "text": "lmi text send 3",
         "ts_local": day + " 00:23:56"},
        {"dir": "in", "peer": "13900139000", "text": "测试123abc",
         "ts_local": day + " 00:07:27"},
        {"dir": "in", "peer": "13900139000", "text": "测试00:04",
         "ts_local": day + " 00:07:30"},
        {"dir": "out", "peer": "13900139000", "text": "gui test 1",
         "ts_local": day + " 00:48:51"},
        {"dir": "in", "peer": "10086",
         "text": "【中国移动】您本月套餐流量已使用 80%，剩余 2.1GB。",
         "ts_local": day + " 00:41:00"},
        {"dir": "in", "peer": "13900139000",
         "text": "这是一条专门用来验证自动折行的长消息：中文没有空格，必须在任意位置断开；"
                 "mixed English and Chinese text should wrap at word boundaries or anywhere "
                 "when the bubble is too narrow，0123456789 ABCDEFGHIJKLMNOPQRSTUVWXYZ，结束。",
         "ts_local": day + " 00:52:00"},
        {"dir": "out", "peer": "10086", "text": "收到，谢谢。",
         "ts_local": day + " 00:53:00"},
    ]
    # LMI_MOBILE_DEMO_EXTRA=N：再补 N 条，把内容撑过一屏，验证进入页面自动滚到底
    try:
        extra = int(os.environ.get("LMI_MOBILE_DEMO_EXTRA", "0") or 0)
    except ValueError:
        extra = 0
    for i in range(extra):
        msgs.append({
            "dir": "out" if i % 2 else "in",
            "peer": "13900139000",
            "text": "填充消息 %02d" % (i + 1),
            "ts_local": day + " 00:%02d:00" % (54 + i // 60),
        })
    for i, m in enumerate(msgs):        # demo 也要有 id，否则删除路径没法验证
        m.setdefault("id", "demo%02d" % i)
    return msgs


# ------------------------------------------------------------------ Backend

class Backend(QObject):
    staticChanged = Signal()
    conversationsChanged = Signal()
    messagesChanged = Signal()
    peerChanged = Signal()
    modemChanged = Signal()
    signalChanged = Signal()
    errorChanged = Signal()
    sendingChanged = Signal()
    sendSucceeded = Signal()
    sendFailed = Signal(str)

    _pollRequested = Signal()
    _sendRequested = Signal(str, str)
    _deleteRequested = Signal(str, str)

    def __init__(self, parent=None):
        super().__init__(parent)
        self._raw = []
        self._conv = []
        self._msgs = []
        self._peer = ""
        self._read = {}
        self._modem = MODEM_NONE
        self._signal = read_signal_icon()
        self._error = ""
        self._error_kind = ""
        self._sending = False
        self._secs = 0
        self._poll_inflight = False
        self._initial_peer = os.environ.get("LMI_MOBILE_OPEN_PEER", "")
        self._pending_delete_peer = ""

        if DEMO:
            self._on_status({"ok": True, "alive": True, "present": True})
            self._raw = _demo_raw()
            self._rebuild()
        else:
            self._load_state()
            self._thread = QThread(self)
            self._worker = Worker()
            self._worker.moveToThread(self._thread)
            self._pollRequested.connect(self._worker.poll)
            self._sendRequested.connect(self._worker.send)
            self._worker.status.connect(self._on_status)
            self._worker.messages.connect(self._on_messages)
            self._worker.sendDone.connect(self._on_send_done)
            self._worker.deleteDone.connect(self._on_delete_done)
            self._deleteRequested.connect(self._worker.deleteLocal)
            self._worker.failed.connect(self._on_failed)
            self._thread.start()

        self._poll_timer = QTimer(self)
        self._poll_timer.setInterval(POLL_MS)
        self._poll_timer.timeout.connect(self._tick_poll)
        self._poll_timer.start()

        self._elapsed_timer = QTimer(self)
        self._elapsed_timer.setInterval(1000)
        self._elapsed_timer.timeout.connect(self._tick_elapsed)

        QTimer.singleShot(0, self.refreshNow)

    # -------------------------------------------------------------- 属性
    @Property("QVariantList", notify=conversationsChanged)
    def conversations(self):
        return self._conv

    @Property("QVariantList", notify=messagesChanged)
    def messages(self):
        return self._msgs

    @Property(str, notify=peerChanged)
    def peer(self):
        return self._peer

    @Property(int, notify=modemChanged)
    def modemState(self):
        return self._modem

    @Property(str, notify=modemChanged)
    def modemText(self):
        return MODEM_TEXT.get(self._modem, "未知")

    @Property(str, notify=signalChanged)
    def signalIcon(self):
        """标题栏的信号图标名；读不到 daemon 写的值时返回空串。"""
        return self._signal

    @Property(str, notify=errorChanged)
    def errorText(self):
        return self._error

    @Property(bool, notify=sendingChanged)
    def sending(self):
        return self._sending

    @Property(int, notify=sendingChanged)
    def sendSeconds(self):
        return self._secs

    @Property(str, notify=staticChanged)
    def initialPeer(self):
        return self._initial_peer

    @Property(str, notify=staticChanged)
    def draft(self):
        """调试用：demo 模式下预填输入框，验证发送成功后清空。"""
        return os.environ.get("LMI_MOBILE_DEMO_SEND", "") if DEMO else ""

    # -------------------------------------------------------------- 槽
    @Slot()
    def refreshNow(self):
        if DEMO:
            self._rebuild()
            return
        if self._sending or self._poll_inflight:
            return
        self._poll_inflight = True
        self._pollRequested.emit()

    @Slot(str)
    def openPeer(self, peer):
        peer = (peer or "").strip()
        if not peer:
            return
        if peer != self._peer:
            self._peer = peer
            self.peerChanged.emit()
        self._rebuild()

    @Slot()
    def leavePeer(self):
        if self._peer:
            self._peer = ""
            self.peerChanged.emit()

    @Slot(str)
    def sendText(self, text):
        if not text or not text.strip() or not self._peer or self._sending:
            return
        self._sending = True
        self._secs = 0
        self._elapsed_timer.start()
        self.sendingChanged.emit()
        if DEMO:
            QTimer.singleShot(6000, lambda: self._demo_finish(text))
        else:
            self._sendRequested.emit(self._peer, text)

    @Slot(str)
    def deleteConversation(self, peer):
        """删掉这个号码的全部本地记录（不碰模组存储）。"""
        peer = (peer or "").strip()
        if not peer:
            return
        if DEMO:
            self._raw = [m for m in self._raw if (m.get("peer") or "").strip() != peer]
            self._read.pop(peer, None)
            self._rebuild()
            return
        self._pending_delete_peer = peer
        self._deleteRequested.emit("peer", peer)

    @Slot(str)
    def deleteMessage(self, mid):
        mid = (mid or "").strip()
        if not mid:
            return
        if DEMO:
            self._raw = [m for m in self._raw if m.get("id") != mid]
            self._rebuild()
            return
        self._pending_delete_peer = ""
        self._deleteRequested.emit("id", mid)

    @Slot()
    def clearError(self):
        self._set_error("")

    # -------------------------------------------------------------- 内部
    def _tick_poll(self):
        if DEMO or self._sending:
            return
        self.refreshNow()

    def _tick_elapsed(self):
        self._secs += 1
        self.sendingChanged.emit()

    def _set_error(self, msg, kind=""):
        if msg != self._error:
            self._error = msg
            self._error_kind = kind
            self.errorChanged.emit()

    def _clear_error(self, kind):
        """只清掉同类错误：轮询成功不该抹掉发送失败的原因。"""
        if self._error and self._error_kind == kind:
            self._error = ""
            self._error_kind = ""
            self.errorChanged.emit()

    def _on_status(self, st):
        present = bool(st.get("present"))
        alive = bool(st.get("alive"))
        if not present:
            m = MODEM_NONE
        elif alive:
            m = MODEM_OK
        else:
            m = MODEM_DEAD
        if m != self._modem:
            self._modem = m
            self.modemChanged.emit()
        # 信号每 30 s 才更新一次，单独发通知，别跟 modem 状态绑在一起
        sig = read_signal_icon() if alive else ""
        if sig != self._signal:
            self._signal = sig
            self.signalChanged.emit()
        self._clear_error("poll")

    def _on_messages(self, msgs):
        self._poll_inflight = False
        self._raw = msgs
        self._clear_error("poll")
        self._rebuild()

    def _on_delete_done(self, res):
        if not res.get("ok"):
            self._set_error(res.get("error") or "删除失败", "delete")
            return
        self._clear_error("delete")
        peer = getattr(self, "_pending_delete_peer", "")
        if peer:
            self._read.pop(peer, None)
            self._pending_delete_peer = ""
            self._save_state()
        self.refreshNow()

    def _on_failed(self, kind, msg):
        self._poll_inflight = False
        self._set_error(msg, "poll")
        if kind == "poll" and self._modem != MODEM_NONE:
            self._modem = MODEM_DEAD
            self.modemChanged.emit()

    def _on_send_done(self, res):
        self._elapsed_timer.stop()
        self._sending = False
        self._secs = 0
        self.sendingChanged.emit()
        if res.get("ok"):
            self._clear_error("send")
            self.sendSucceeded.emit()
            QTimer.singleShot(400, self.refreshNow)
        else:
            err = res.get("error") or "发送失败（daemon 没有给出原因）"
            self._set_error(err, "send")
            self.sendFailed.emit(err)
            QTimer.singleShot(400, self.refreshNow)

    def _demo_finish(self, text):
        if os.environ.get("LMI_MOBILE_DEMO_SEND_FAIL"):
            self._on_send_done({"ok": False,
                                "error": "AT 解析器无响应，模组需要复位",
                                "_elapsed": 6.0})
            return
        ts = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        self._raw.append({"dir": "out", "peer": self._peer, "text": text,
                          "ts_local": ts, "ref": "demo"})
        self._on_send_done({"ok": True, "ref": "demo", "mode": "text",
                            "charset": "GSM", "_elapsed": 6.0})

    # -------------------------------------------------------------- 分组
    def _rebuild(self):
        if self._peer:
            self._mark_read(self._peer, save=True)
        conv = {}
        for m in self._raw:
            peer = (m.get("peer") or "").strip()
            if not peer:
                continue
            # 老记录里长短信的 ts_local 是空的（见 daemon 那边的注释），
            # 用 SCTS 兜底，否则这条会话会排到最后、未读也不计数。
            ts = m.get("ts_local") or m.get("ts") or ""
            c = conv.get(peer)
            if c is None:
                c = {"peer": peer, "last": m, "last_ts": ts, "count": 0, "unread": 0}
                conv[peer] = c
            c["count"] += 1
            if ts >= c["last_ts"]:
                c["last"] = m
                c["last_ts"] = ts
            if m.get("dir") == "in" and ts > self._read.get(peer, ""):
                c["unread"] += 1

        items = []
        for c in conv.values():
            m = c["last"]
            text = (m.get("text") or "").replace("\n", " ").strip()
            if m.get("dir") == "out":
                text = "我: " + text
            items.append({
                "peer": c["peer"],
                "preview": text,
                "time": _fmt_list(c["last_ts"]),
                "unread": c["unread"],
                "count": c["count"],
                "_ts": c["last_ts"],
            })
        items.sort(key=lambda x: x["_ts"], reverse=True)
        for it in items:
            it.pop("_ts", None)
        self._conv = items
        self.conversationsChanged.emit()

        msgs = []
        if self._peer:
            for m in self._raw:
                if (m.get("peer") or "").strip() != self._peer:
                    continue
                msgs.append({
                    "id": m.get("id") or "",
                    "text": m.get("text") or "",
                    "dir": m.get("dir") or "in",
                    "time": _fmt_bubble(m.get("ts_local") or m.get("ts") or ""),
                    "ts": m.get("ts_local") or m.get("ts") or "",
                })
            msgs.sort(key=lambda x: x["ts"])
        self._msgs = msgs
        self.messagesChanged.emit()

    def _mark_read(self, peer, save=True):
        ts = max((m.get("ts_local") or "" for m in self._raw
                  if (m.get("peer") or "").strip() == peer), default="")
        if ts and ts > self._read.get(peer, ""):
            self._read[peer] = ts
            if save:
                self._save_state()

    # -------------------------------------------------------------- 未读状态
    def _load_state(self):
        if DEMO:
            return
        try:
            with open(STATE_PATH, "r", encoding="utf-8") as f:
                data = json.load(f)
            if isinstance(data, dict):
                self._read = {str(k): str(v) for k, v in data.items()}
        except (OSError, ValueError):
            self._read = {}

    def _save_state(self):
        if DEMO:
            return
        try:
            os.makedirs(os.path.dirname(STATE_PATH), exist_ok=True)
            tmp = STATE_PATH + ".tmp"
            with open(tmp, "w", encoding="utf-8") as f:
                json.dump(self._read, f, ensure_ascii=False, indent=1)
            os.replace(tmp, STATE_PATH)
        except OSError as e:
            print("保存未读状态失败: %s" % e, flush=True)
