#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""enuma 短信 Kirigami (QML) 前端入口。

从 lmi 的 lmi-sms 移植：lmi 用 Qt 6 / PySide6，enuma 的 Armbian (Ubuntu
noble) 源里只有 Qt 5.15 + PySide2 + Kirigami2，所以这里全部改成 Qt5。
QML 侧同步改了 import 版本号和箭头函数（见 ui/*.qml）。
"""

import os
import sys

# 必须在 QGuiApplication 之前设置：QQmlEngine 构造时读 QML2_IMPORT_PATH。
# QT_QUICK_CONTROLS_MOBILE 让 Kirigami 走移动端布局。
QML_IMPORT = os.environ.get("QML2_IMPORT_PATH", "/usr/lib/aarch64-linux-gnu/qt5/qml")
os.environ.setdefault("QML2_IMPORT_PATH", QML_IMPORT)
os.environ.setdefault("QT_QUICK_CONTROLS_MOBILE", "true")
# Qt5 上没有 org.kde.breeze 风格包，用 Fusion 兜底；配色仍由 Kirigami 提供。
os.environ.setdefault("QT_QUICK_CONTROLS_STYLE", "Fusion")

HERE = os.path.dirname(os.path.abspath(__file__))
if HERE not in sys.path:
    sys.path.insert(0, HERE)

from PySide2.QtCore import QUrl, QTimer, qInstallMessageHandler
from PySide2.QtGui import QGuiApplication
from PySide2.QtQml import QQmlApplicationEngine

from backend import Backend


def main():
    qInstallMessageHandler(lambda mode, ctx, msg: print("QT: %s" % msg, flush=True))
    app = QGuiApplication(sys.argv)
    app.setApplicationName("enuma-sms-mobile")
    app.setApplicationDisplayName("短信")
    app.setOrganizationName("enuma")
    app.setDesktopFileName("enuma-sms")

    engine = QQmlApplicationEngine()
    engine.addImportPath(QML_IMPORT)
    engine.addImportPath(os.path.join(HERE, "ui"))

    def on_warnings(warnings):
        for w in warnings:
            print("QML: %s" % w.toString(), file=sys.stderr, flush=True)

    engine.warnings.connect(on_warnings)

    backend = Backend()
    engine.rootContext().setContextProperty("backend", backend)

    qml = os.path.join(HERE, "ui", "main.qml")
    engine.load(QUrl.fromLocalFile(qml))
    if not engine.rootObjects():
        print("QML 加载失败: %s" % qml, file=sys.stderr, flush=True)
        return 2

    demo_send = os.environ.get("ENUMA_SMS_DEMO_SEND", "")
    if demo_send:
        QTimer.singleShot(1500, lambda: backend.sendText(demo_send))

    # 发送可能还阻塞在 socket 上（最长 280 s），退出时不要等 QThread 收尾
    app.aboutToQuit.connect(lambda: os._exit(0))
    return app.exec_()


if __name__ == "__main__":
    sys.exit(main())
