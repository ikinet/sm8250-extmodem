#!/usr/bin/env python3
"""GNSS 监视界面：极坐标天空图 / 信噪比 / 卫星表 / 定位参数。

数据来自 lmi-gnss 服务的 status socket（NDJSON，1 Hz）。这条通道送的是
`0x25` 的原始卫星列表，所以能区分"有星历没信号"（仰角有、C/N0 为 0）和
"有信号没星历"（C/N0 有、仰角为 0）——NMEA 的 GSV 做不到这一点，它在这台
固件上经常只报一颗星。

运行（桌面用户，Wayland）：

    XDG_RUNTIME_DIR=/run/user/1000 WAYLAND_DISPLAY=wayland-0 \
        python3 gnss-gui.py

加 `--windowed` 不开全屏，方便在桌面上调试。
"""

import json
import math
import os
import socket
import sys
import time

from PySide6.QtCore import (
    QObject, QPointF, QRectF, Qt, QThread, QTimer, Signal,
)
from PySide6.QtGui import (
    QBrush, QColor, QFont, QInputDevice, QPainter, QPen, QPolygonF,
)
from PySide6.QtWidgets import (
    QAbstractItemView, QApplication, QFrame, QGridLayout, QHBoxLayout,
    QHeaderView, QLabel, QScroller, QScrollArea, QSizePolicy, QTableWidget,
    QTableWidgetItem, QVBoxLayout, QWidget,
)
from PySide6.QtDBus import (
    QDBusConnection, QDBusMessage, QDBusPendingCallWatcher, QDBusVariant,
)

STATUS_SOCKET = os.environ.get("GNSS_STATUS_SOCKET", "/run/lmi-gnss/status.sock")

# Compass comes from the sensor stack, not from the modem: the SDX55M has no
# idea which way the phone is pointing, and the sky plot is only useful
# heading-up if something tells it where "forward" is.  iio-sensor-proxy
# exposes the SSC rotation vector as a heading in degrees clockwise from
# north, which is exactly the angle the plot has to be rotated by.
COMPASS_SERVICE = "net.hadess.SensorProxy"
COMPASS_PATH = "/net/hadess/SensorProxy/Compass"
COMPASS_IFACE = "net.hadess.SensorProxy.Compass"
COMPASS_PROPS = "org.freedesktop.DBus.Properties"

BG = "#0e0e12"
CARD = "#191920"

# 底部留给系统手势的空白（逻辑像素）。屏幕 1200 高，40 大概是 3%，
# 手指盲起手也不会打偏。
BOTTOM_GESTURE_STRIP = 40
CARD_EDGE = "#26262f"
TEXT = "#e9e9f0"
DIM = "#7d7d8c"
OK = "#34d17a"
WARN = "#ffb020"
BAD = "#ff5a5f"

SYS_COLORS = {
    "GPS": "#4a9eff",
    "GLO": "#34d17a",
    "GAL": "#ffb020",
    "BDS": "#ff5a5f",
    "QZS": "#b06bff",
    "SBAS": "#22c9c9",
}
SYS_ORDER = ["GPS", "GLO", "GAL", "BDS", "QZS", "SBAS"]


def sys_color(name):
    return QColor(SYS_COLORS.get(name, "#8a8a96"))


def fmt(value, unit="", digits=1, dash="—"):
    """Format an optional number, keeping 'no data' visually quiet."""
    if value is None:
        return dash
    if isinstance(value, bool):
        return "是" if value else "否"
    if isinstance(value, (int, float)):
        return ("%." + str(digits) + "f%s") % (value, unit)
    return str(value)


class StatusClient(QThread):
    """Read NDJSON snapshots off the service's unix socket, forever.

    The service recreates the socket on restart, so the loop reconnects
    instead of dying: a display left open across a service restart should
    come back on its own.
    """

    snapshot = Signal(dict)
    link = Signal(bool)

    def __init__(self, path):
        super().__init__()
        self.path = path
        self._running = True

    def stop(self):
        self._running = False

    def run(self):
        while self._running:
            sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
            try:
                sock.settimeout(4.0)
                sock.connect(self.path)
                sock.settimeout(6.0)
                self.link.emit(True)
                buf = b""
                while self._running:
                    chunk = sock.recv(65536)
                    if not chunk:
                        break
                    buf += chunk
                    while b"\n" in buf:
                        line, buf = buf.split(b"\n", 1)
                        if not line.strip():
                            continue
                        try:
                            self.snapshot.emit(json.loads(line))
                        except ValueError:
                            continue
            except OSError:
                pass
            finally:
                try:
                    sock.close()
                except OSError:
                    pass
                self.link.emit(False)
            # 1 s is short enough that a service restart is invisible in
            # practice and long enough not to spin when it is down.
            for _ in range(10):
                if not self._running:
                    break
                time.sleep(0.1)


class CompassClient(QObject):
    """Heading of the phone itself, in degrees clockwise from north.

    iio-sensor-proxy only keeps the compass running while a client has
    claimed it, so we claim on start and release on stop.  A claim is lost
    whenever the proxy restarts, which it does on every upgrade and every
    manual restart of the sensor stack, so the claim is refreshed on a timer.

    Refreshing has to be unconditional: after a proxy restart a read still
    succeeds -- it just returns 0 forever because nothing is polling -- so
    "re-claim when the read fails" silently leaves the compass dead.  The
    proxy treats a repeat claim from the same sender as a no-op.

    Everything here is asynchronous: a synchronous D-Bus call on the GUI
    thread stalls the whole display for its timeout when the proxy is wedged,
    and this runs next to a 1 Hz snapshot feed that must never stutter.
    """

    heading = Signal(float)
    available = Signal(bool)

    def __init__(self, parent=None):
        super().__init__(parent)
        self._bus = QDBusConnection.systemBus()
        self._ok = False
        self._busy = False
        self._claimed_at = 0.0
        self._claim()

        self._timer = QTimer(self)
        # 4 Hz is plenty: the rotation vector itself arrives at about 1 Hz and
        # the view eases between values anyway.
        self._timer.setInterval(250)
        self._timer.timeout.connect(self._poll)
        self._timer.start()

    def _claim(self):
        # ClaimCompass is what makes the proxy set_polling(TRUE) on the SSC
        # rotation vector; without it the property exists but never changes.
        msg = QDBusMessage.createMethodCall(COMPASS_SERVICE, COMPASS_PATH,
                                            COMPASS_IFACE, "ClaimCompass")
        self._bus.asyncCall(msg)
        self._claimed_at = time.time()

    def _poll(self):
        if self._busy:
            return
        if time.time() - self._claimed_at > 5.0:
            self._claim()
        msg = QDBusMessage.createMethodCall(COMPASS_SERVICE, COMPASS_PATH,
                                            COMPASS_PROPS, "Get")
        msg.setArguments([COMPASS_IFACE, "CompassHeading"])
        self._busy = True
        watcher = QDBusPendingCallWatcher(self._bus.asyncCall(msg, 2000), self)
        watcher.finished.connect(self._on_reply)

    def _on_reply(self, watcher):
        watcher.deleteLater()
        self._busy = False

        reply = watcher.reply()
        if reply.type() == QDBusMessage.ErrorMessage:
            # Proxy not up (yet).  The timer re-claims once it is.
            self._set_available(False)
            return

        args = reply.arguments()
        if not args:
            self._set_available(False)
            return
        value = args[0]
        if isinstance(value, QDBusVariant):
            value = value.variant()
        if isinstance(value, (int, float)):
            self._set_available(True)
            self.heading.emit(float(value))

    def _set_available(self, ok):
        if ok != self._ok:
            self._ok = ok
            self.available.emit(ok)

    def stop(self):
        self._timer.stop()
        msg = QDBusMessage.createMethodCall(COMPASS_SERVICE, COMPASS_PATH,
                                            COMPASS_IFACE, "ReleaseCompass")
        self._bus.asyncCall(msg)


class SkyView(QWidget):
    """Polar sky plot: zenith in the middle, horizon on the rim.

    North-up by default; when a compass is available the whole plot turns so
    that the direction the phone is pointing sits at the top — that is the
    orientation you actually want while holding it out to find a satellite.
    Tap the plot to switch between the two.

    Only satellites that have an elevation can be placed here — a satellite
    with signal but no ephemeris has no known position in the sky, so it shows
    up in the list and the SNR bars instead.
    """

    def __init__(self):
        super().__init__()
        self.sats = []
        self.follow = True          # heading-up when a compass is present
        self._target = None         # latest heading from the compass
        self._shown = None          # eased value actually drawn
        self._has_compass = False
        self.setMinimumSize(280, 280)
        self.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Expanding)

        # The heading arrives at roughly 1 Hz.  Snapping the plot on every
        # step looks like the map is being slapped around, so ease towards
        # the new value instead — 30 Hz is smooth and cheap for one circle.
        self._anim = QTimer(self)
        self._anim.setInterval(33)
        self._anim.timeout.connect(self._tick)

    def set_sats(self, sats):
        self.sats = sats
        self.update()

    def set_compass_available(self, ok):
        if ok == self._has_compass:
            return
        self._has_compass = ok
        if not ok:
            self._target = self._shown = None
        self.update()

    def set_heading(self, value):
        self._target = value % 360.0
        if self._shown is None:
            self._shown = self._target
            self.update()
        elif not self._anim.isActive():
            self._anim.start()

    def _rotation(self):
        """Degrees to subtract from every azimuth before drawing."""
        if self.follow and self._shown is not None:
            return self._shown
        return 0.0

    def _tick(self):
        if self._target is None:
            self._anim.stop()
            return
        delta = (self._target - self._shown + 180.0) % 360.0 - 180.0
        if abs(delta) < 0.4:
            self._shown = self._target
            self._anim.stop()
        else:
            self._shown += delta * 0.25
        self.update()

    def mousePressEvent(self, _event):
        # No compass, no rotation to switch to; keep the tap harmless.
        if self._shown is not None:
            self.follow = not self.follow
            self.update()

    def paintEvent(self, _event):
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)

        w, h = self.width(), self.height()
        size = min(w, h)
        pad = 30
        radius = size / 2 - pad
        cx, cy = w / 2.0, h / 2.0
        rot = self._rotation()

        # Backdrop and elevation rings.
        p.setPen(Qt.NoPen)
        p.setBrush(QColor("#131319"))
        p.drawEllipse(QPointF(cx, cy), radius, radius)

        ring_pen = QPen(QColor("#2b2b36"), 1)
        p.setPen(ring_pen)
        p.setBrush(Qt.NoBrush)
        for el in (0, 30, 60):
            r = radius * (90 - el) / 90.0
            p.drawEllipse(QPointF(cx, cy), r, r)

        # Cardinal spokes.  Azimuth is measured clockwise from north; when the
        # plot follows the compass everything is drawn at az-rot, so the label
        # that ends up on top is the direction the phone is pointing.
        for az, label in ((0, "N"), (90, "E"), (180, "S"), (270, "W")):
            rad = (az - rot) * math.pi / 180.0
            x = cx + radius * math.sin(rad)
            y = cy - radius * math.cos(rad)
            # North is the only spoke worth highlighting once the plot turns:
            # it is the reference the azimuths in the table are measured from.
            p.setPen(QPen(QColor("#3c3c4a" if label == "N" else "#2b2b36"), 1))
            p.drawLine(QPointF(cx, cy), QPointF(x, y))

            p.setPen(QColor(TEXT if label == "N" else DIM))
            p.setFont(QFont(self.font().family(), 9,
                            QFont.Bold if label == "N" else QFont.Normal))
            ox = 14 * math.sin(rad)
            oy = -14 * math.cos(rad)
            p.drawText(QRectF(x + ox - 12, y + oy - 12, 24, 24),
                       Qt.AlignCenter, label)

        # Elevation labels along the north spoke.
        p.setPen(QColor(DIM))
        p.setFont(QFont(self.font().family(), 7))
        for el in (30, 60):
            r = radius * (90 - el) / 90.0
            p.drawText(QRectF(cx - 14, cy - r - 7, 28, 14),
                       Qt.AlignCenter, "%d°" % el)

        # Fixed marker at the top: this is the direction the phone is facing.
        # It sits just inside the rim so it never covers the cardinal label
        # that lands on top — with a compass that label is a real letter.
        tip = QPolygonF([
            QPointF(cx, cy - radius + 3),
            QPointF(cx - 7, cy - radius + 14),
            QPointF(cx + 7, cy - radius + 14),
        ])
        p.setPen(Qt.NoPen)
        p.setBrush(QColor(OK if rot else "#4a4a58"))
        p.drawPolygon(tip)

        # Mode hint in the corner: the value doubles as the rotation angle.
        if self._shown is not None:
            mode = ("朝向 %d°" % round(self._shown)) if self.follow else "北向"
        else:
            mode = "无罗盘"
        p.setPen(QColor(DIM if self._shown is None else "#8f8f9e"))
        p.setFont(QFont(self.font().family(), 8))
        p.drawText(QRectF(8, 4, 120, 16), Qt.AlignLeft | Qt.AlignVCenter, mode)

        if not self.sats:
            p.setPen(QColor(DIM))
            p.setFont(QFont(self.font().family(), 10))
            p.drawText(QRectF(0, cy - 12, w, 24), Qt.AlignCenter, "无卫星数据")
            return

        for sat in self.sats:
            el = sat.get("el") or 0.0
            az = sat.get("az") or 0.0
            if el <= 0:
                continue
            r = radius * (90.0 - min(el, 90.0)) / 90.0
            rad = (az - rot) * math.pi / 180.0
            x = cx + r * math.sin(rad)
            y = cy - r * math.cos(rad)

            color = sys_color(sat.get("sys", ""))
            used = bool(sat.get("used"))
            dot = 14 if used else 11

            if used:
                p.setPen(QPen(QColor("#f2f2f8"), 2))
                p.setBrush(QBrush(color))
            else:
                # Tracked but not contributing: outline only, so the eye can
                # tell the solution's own satellites apart at a glance.
                p.setPen(QPen(color, 2))
                p.setBrush(QBrush(QColor(color.red(), color.green(),
                                         color.blue(), 60)))
            p.drawEllipse(QPointF(x, y), dot, dot)

            # 北斗的 PRN 是三位数（201 起），字号跟着缩一号才塞得进圆圈
            label = str(sat.get("id", ""))
            p.setPen(QColor("#ffffff" if used else DIM))
            p.setFont(QFont(self.font().family(), 8 if len(label) <= 2 else 7,
                            QFont.Bold if used else QFont.Normal))
            p.drawText(QRectF(x - 16, y - 9, 32, 18), Qt.AlignCenter, label)


class SnrView(QWidget):
    """C/N0 bars, one per satellite that has a signal, grouped by system."""

    def __init__(self):
        super().__init__()
        self.sats = []
        self.setMinimumHeight(120)
        self.setMaximumHeight(190)
        self.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Fixed)

    def set_sats(self, sats):
        # Grouped by system, PRN order inside a group: the bar chart is read
        # as "which constellation has what", and a pure C/N0 sort reshuffles
        # every second as the signals fade in and out.
        self.sats = sorted(sats, key=lambda s: (SYS_ORDER.index(s["sys"])
                                                if s.get("sys") in SYS_ORDER
                                                else 99,
                                                s.get("id", 0)))
        self.update()

    def paintEvent(self, _event):
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        w, h = self.width(), self.height()

        p.setPen(Qt.NoPen)
        p.setBrush(QColor("#131319"))
        p.drawRoundedRect(QRectF(0, 0, w, h), 10, 10)

        top, bottom = 18, 26
        plot_h = h - top - bottom

        # 20/40 dBHz reference lines; below 20 dBHz nothing is usable.
        p.setPen(QPen(QColor("#2b2b36"), 1, Qt.DashLine))
        for ref in (20, 40):
            y = top + plot_h * (1 - ref / 50.0)
            p.drawLine(QPointF(6, y), QPointF(w - 6, y))
            p.setPen(QColor(DIM))
            p.setFont(QFont(self.font().family(), 7))
            p.drawText(QRectF(6, y - 12, 26, 12), Qt.AlignLeft, str(ref))
            p.setPen(QPen(QColor("#2b2b36"), 1, Qt.DashLine))

        shown = [s for s in self.sats if (s.get("cno") or 0) > 0]
        if not shown:
            p.setPen(QColor(DIM))
            p.setFont(QFont(self.font().family(), 10))
            p.drawText(QRectF(0, h / 2 - 10, w, 20), Qt.AlignCenter,
                       "未接收到信号")
            return

        col = (w - 12) / float(len(shown))
        bar_w = min(col * 0.62, 44.0)
        for i, sat in enumerate(shown):
            cno = min(sat.get("cno") or 0.0, 50.0)
            x = 6 + col * i + (col - bar_w) / 2.0
            bar_h = max(plot_h * cno / 50.0, 1.0)
            y = top + plot_h - bar_h

            color = sys_color(sat.get("sys", ""))
            if not sat.get("used"):
                color = QColor(color.red(), color.green(), color.blue(), 110)
            p.setPen(Qt.NoPen)
            p.setBrush(QBrush(color))
            p.drawRoundedRect(QRectF(x, y, bar_w, bar_h), 3, 3)

            p.setPen(QColor(DIM if not sat.get("used") else TEXT))
            p.setFont(QFont(self.font().family(), 7))
            p.drawText(QRectF(x - 6, top + plot_h + 2, bar_w + 12, 12),
                       Qt.AlignCenter, str(sat.get("id", "")))
            p.drawText(QRectF(x - 6, y - 13, bar_w + 12, 12),
                       Qt.AlignCenter, "%d" % round(cno))


class StatCard(QFrame):
    """One labelled value, used in the detail grid."""

    def __init__(self, label, value="—", unit=""):
        super().__init__()
        self.unit = unit
        self.setStyleSheet("background: transparent;")
        lay = QVBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(1)

        self.cap = QLabel(label)
        self.cap.setStyleSheet("color: %s; font-size: 11px;" % DIM)
        self.val = QLabel(value)
        self.val.setStyleSheet("color: %s; font-size: 17px; font-weight: 600;"
                               % TEXT)
        lay.addWidget(self.cap)
        lay.addWidget(self.val)

    def set(self, value, color=None):
        self.val.setText(value)
        self.val.setStyleSheet(
            "color: %s; font-size: 17px; font-weight: 600;"
            % (color or TEXT))


class MainWindow(QWidget):
    def __init__(self, path, fullscreen=True):
        super().__init__()
        self.setWindowTitle("GNSS")
        # A plain QWidget does not paint its own stylesheet background unless
        # this attribute is set; without it the window comes up fully
        # transparent on Wayland and the wallpaper shows through.
        self.setAttribute(Qt.WA_StyledBackground, True)
        self.setStyleSheet("background: %s;" % BG)
        self.snap = {}
        self.link_ok = False
        self.fix_since = None

        root = QVBoxLayout(self)
        # 底部多留一条：KWin 只在触摸**起点**落在屏幕边缘区域内时才认这个
        # 边缘手势（ScreenEdgeGestureRecognizer::touchDown 里 geometry().contains(pos)），
        # 起点差几个像素就归窗口了。表格一直铺到屏幕最下沿，手指自然会从列表里
        # 起手，于是一上滑就变成滚表格、任务切换器不开。留出这条带子让手指有
        # 地方落在系统那一侧。
        root.setContentsMargins(10, 8, 10, BOTTOM_GESTURE_STRIP)
        root.setSpacing(8)

        # ---- status header -------------------------------------------------
        head = QFrame()
        head.setStyleSheet(
            "background: %s; border: 1px solid %s; border-radius: 12px;"
            % (CARD, CARD_EDGE))
        hl = QVBoxLayout(head)
        hl.setContentsMargins(14, 10, 14, 10)
        hl.setSpacing(2)

        row = QHBoxLayout()
        row.setSpacing(10)
        self.fix_label = QLabel("等待服务")
        self.fix_label.setStyleSheet(
            "color: %s; font-size: 26px; font-weight: 700;" % DIM)
        row.addWidget(self.fix_label)
        row.addStretch(1)
        self.count_label = QLabel("0 / 0")
        self.count_label.setStyleSheet(
            "color: %s; font-size: 15px; font-weight: 600;" % TEXT)
        row.addWidget(self.count_label)
        hl.addLayout(row)

        self.pos_label = QLabel("—")
        self.pos_label.setStyleSheet(
            "color: %s; font-size: 15px; font-family: monospace;" % TEXT)
        hl.addWidget(self.pos_label)

        self.meta_label = QLabel("")
        self.meta_label.setStyleSheet("color: %s; font-size: 11px;" % DIM)
        hl.addWidget(self.meta_label)
        root.addWidget(head)

        # ---- sky + snr -----------------------------------------------------
        self.sky = SkyView()
        root.addWidget(self.sky, 1)
        self.snr = SnrView()
        root.addWidget(self.snr)

        # ---- detail grid ---------------------------------------------------
        grid_card = QFrame()
        grid_card.setStyleSheet(
            "background: %s; border: 1px solid %s; border-radius: 12px;"
            % (CARD, CARD_EDGE))
        grid = QGridLayout(grid_card)
        grid.setContentsMargins(14, 10, 14, 10)
        grid.setHorizontalSpacing(12)
        grid.setVerticalSpacing(8)

        self.cards = {}
        fields = [
            ("hdop", "HDOP"), ("pdop", "PDOP"),
            ("alt", "海拔"), ("hunc", "水平精度"),
            ("speed", "速度"), ("conf", "置信度"),
            ("used", "参与解算"), ("xtra", "XTRA"),
        ]
        for i, (key, label) in enumerate(fields):
            card = StatCard(label)
            self.cards[key] = card
            grid.addWidget(card, i // 4, i % 4)
        root.addWidget(grid_card)

        # ---- satellite table ----------------------------------------------
        self.table = QTableWidget(0, 6)
        self.table.setHorizontalHeaderLabels(
            ["系统", "PRN", "仰角", "方位", "C/N0", "状态"])
        self.table.verticalHeader().setVisible(False)
        self.table.setShowGrid(False)
        self.table.setEditTriggers(QAbstractItemView.NoEditTriggers)
        self.table.setSelectionMode(QAbstractItemView.NoSelection)
        self.table.setStyleSheet(
            "QTableWidget { background: %s; border: 1px solid %s;"
            " border-radius: 12px; color: %s; font-size: 13px; }"
            "QHeaderView::section { background: %s; color: %s;"
            " border: none; padding: 4px; font-size: 11px; }"
            "QTableWidget::item { padding: 4px; }"
            % (CARD, CARD_EDGE, TEXT, CARD, DIM))
        hh = self.table.horizontalHeader()
        hh.setSectionResizeMode(QHeaderView.Stretch)
        # 系统名和 PRN 内容很短，给它们固定宽度，把余量留给状态文字，
        # 否则"无星历"会被省略号截成"无星…"。
        hh.setSectionResizeMode(0, QHeaderView.ResizeToContents)
        hh.setSectionResizeMode(1, QHeaderView.ResizeToContents)
        hh.setSectionResizeMode(5, QHeaderView.Stretch)
        self.table.verticalHeader().setDefaultSectionSize(34)
        self.table.setMinimumHeight(120)
        # 手机上没有滚轮，Qt Widgets 的视图默认只认滚轮和滚动条，手指拖动
        # 什么都发生不了——这就是"列表滑不动"。QScroller 把拖动翻译成滚动，
        # ScrollPerPixel 让惯性滚动跟手（按行滚会一跳一跳的）。
        #
        # 一个 target 只能绑一种手势：grab 两次后绑的会顶掉先绑的，所以这里
        # 按有没有触摸屏二选一，不能两个都 grab。
        self.table.setVerticalScrollMode(QAbstractItemView.ScrollPerPixel)
        self.table.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        has_touch = any(d.type() == QInputDevice.DeviceType.TouchScreen
                        for d in QInputDevice.devices())
        QScroller.grabGesture(
            self.table.viewport(),
            QScroller.TouchGesture if has_touch
            else QScroller.LeftMouseButtonGesture)
        root.addWidget(self.table, 1)

        self.client = StatusClient(path)
        self.client.snapshot.connect(self.on_snapshot)
        self.client.link.connect(self.on_link)
        self.client.start()

        # The compass is the phone's own heading, so it is independent of the
        # modem link: it keeps working while the GNSS service is down, which
        # is also when you most want to know which way you are pointing.
        self.heading = None
        self.compass = CompassClient(self)
        self.compass.heading.connect(self.on_heading)
        self.compass.available.connect(self.on_compass_available)

        # A snapshot arrives at 1 Hz, but a stalled service must not leave the
        # screen looking alive.  Grey out after three missed updates.
        self.watchdog = QTimer(self)
        self.watchdog.timeout.connect(self.check_stale)
        self.watchdog.start(1000)
        self.last_rx = 0.0

        if fullscreen:
            # 不要 showFullScreen()。Plasma Mobile 把底部上滑交给多任务，但一旦
            # 有窗口处于**全屏**状态，这个手势就不响应了（实测：关掉本程序、
            # 停在桌面时手势正常；本程序全屏时失效）。无边框最大化照样铺满
            # 屏幕，但 KWin 眼里它是个普通窗口，不会顶掉 shell 的手势。
            self.setWindowFlag(Qt.FramelessWindowHint, True)
            self.showMaximized()
        else:
            self.resize(540, 1100)
            self.show()

    # -- slots --------------------------------------------------------------

    def on_link(self, ok):
        self.link_ok = ok
        if not ok:
            self.fix_label.setText("服务未连接")
            self.fix_label.setStyleSheet(
                "color: %s; font-size: 26px; font-weight: 700;" % BAD)

    def on_heading(self, value):
        self.heading = value
        self.sky.set_heading(value)

    def on_compass_available(self, ok):
        self.sky.set_compass_available(ok)
        if not ok:
            self.heading = None

    def check_stale(self):
        if self.last_rx and time.time() - self.last_rx > 4.0:
            self.fix_label.setText("数据中断")
            self.fix_label.setStyleSheet(
                "color: %s; font-size: 26px; font-weight: 700;" % WARN)
            self.pos_label.setText("—")
            self.sky.set_sats([])
            self.snr.set_sats([])

    def on_snapshot(self, snap):
        self.last_rx = time.time()
        self.snap = snap
        fix = snap.get("fix") or {}
        nmea = snap.get("nmea") or {}
        sats = snap.get("sv") or []

        used = [s for s in sats if s.get("used")]
        self.sky.set_sats(sats)
        self.snr.set_sats(sats)
        self.count_label.setText("%d / %d" % (len(used), len(sats)))

        # Fix state: trust the service's own verdict, but name it the way the
        # engine does — GSA's fix type separates 2D from 3D.
        if fix.get("ok"):
            kind = "3D FIX" if nmea.get("fix_type") == 3 else "2D FIX"
            color = OK
            if self.fix_since is None:
                self.fix_since = fix.get("at") or time.time()
        else:
            kind, color = "NO FIX", BAD
            self.fix_since = None
        self.fix_label.setText(kind)
        self.fix_label.setStyleSheet(
            "color: %s; font-size: 26px; font-weight: 700;" % color)

        lat, lon = fix.get("lat"), fix.get("lon")
        if lat is not None and lon is not None:
            self.pos_label.setText("%.7f, %.7f" % (lat, lon))
        else:
            self.pos_label.setText("—")

        bits = []
        if self.heading is not None:
            bits.append("罗盘 %d°" % round(self.heading))
        if fix.get("tech") is not None:
            bits.append("tech=0x%x" % fix["tech"])
        if nmea.get("utc"):
            bits.append("UTC %s" % nmea["utc"])
        if nmea.get("quality") is not None:
            bits.append("质量 %d" % nmea["quality"])
        if self.fix_since:
            bits.append("已定位 %ds" % int(time.time() - self.fix_since))
        # 按星座列出跟踪数，比一个总数更能说明"为什么定不上"
        counts = {}
        for sat in sats:
            name = sat.get("sys", "?")
            counts[name] = counts.get(name, 0) + 1
        if counts:
            bits.append("  ".join("%s%d" % (name, counts[name])
                                  for name in SYS_ORDER if name in counts))
        self.meta_label.setText("   ".join(bits))

        self.cards["hdop"].set(fmt(nmea.get("hdop"), digits=1))
        self.cards["pdop"].set(fmt(nmea.get("pdop"), digits=1))
        self.cards["alt"].set(fmt(fix.get("alt"), " m", 1))
        hunc = fix.get("hunc")
        self.cards["hunc"].set(
            fmt(hunc, " m", 0),
            OK if hunc is not None and hunc < 30 else
            (WARN if hunc is not None and hunc < 200 else BAD))
        spd = nmea.get("speed_kn")
        self.cards["speed"].set(
            fmt(spd * 1.852 if spd is not None else None, " km/h", 1))
        self.cards["conf"].set(
            ("%d%%" % fix["conf"]) if fix.get("conf") is not None else "—")
        self.cards["used"].set("%d 颗" % len(used))

        xtra = snap.get("xtra") or {}
        if xtra.get("at"):
            age = int(time.time() - xtra["at"])
            self.cards["xtra"].set(
                "%d 片 %ds前" % (xtra.get("parts", 0), age),
                OK if age < 900 else WARN)
        else:
            self.cards["xtra"].set("—")

        self.fill_table(sats)

    def fill_table(self, sats):
        # Used satellites first, then by system and PRN, so the ones that
        # matter never scroll out of view.
        order = {name: i for i, name in enumerate(SYS_ORDER)}
        rows = sorted(sats, key=lambda s: (not s.get("used"),
                                           order.get(s.get("sys"), 99),
                                           s.get("id", 0)))
        self.table.setRowCount(len(rows))
        for r, sat in enumerate(rows):
            el = sat.get("el") or 0.0
            cno = sat.get("cno") or 0.0
            if sat.get("used"):
                state, state_color = "解算中", OK
            elif cno > 0 and el <= 0:
                state, state_color = "无星历", WARN
            elif el > 0 and cno <= 0:
                state, state_color = "无信号", DIM
            else:
                state, state_color = "跟踪", DIM

            cells = [
                sat.get("sys", "?"),
                str(sat.get("id", "")),
                "%.0f°" % el if el > 0 else "—",
                "%.0f°" % (sat.get("az") or 0) if el > 0 else "—",
                "%.1f" % cno if cno > 0 else "—",
                state,
            ]
            for c, text in enumerate(cells):
                item = QTableWidgetItem(text)
                item.setTextAlignment(Qt.AlignCenter)
                if c == 0:
                    item.setForeground(QBrush(sys_color(text)))
                elif c == 5:
                    item.setForeground(QBrush(QColor(state_color)))
                else:
                    item.setForeground(QBrush(QColor(TEXT)))
                self.table.setItem(r, c, item)

    def closeEvent(self, event):
        self.client.stop()
        self.compass.stop()
        self.client.wait(1500)
        super().closeEvent(event)


def main():
    path = STATUS_SOCKET
    fullscreen = "--windowed" not in sys.argv
    for arg in sys.argv[1:]:
        if arg.startswith("--socket="):
            path = arg.split("=", 1)[1]

    app = QApplication(sys.argv)
    app.setApplicationName("lmi-gnss-gui")
    win = MainWindow(path, fullscreen)
    return app.exec()


if __name__ == "__main__":
    sys.exit(main())
